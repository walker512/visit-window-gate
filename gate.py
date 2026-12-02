"""Check whether an offline, time-qualified opening schedule fits a planned visit."""
import argparse
from datetime import date, datetime, time, timedelta, timezone
import json
import re
import sys
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

UTC = timezone.utc
WEEK = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", re.ASCII)
CLOCK = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", re.ASCII)
STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T(?:[01][0-9]|2[0-3]):[0-5][0-9](?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])", re.ASCII)
ZONE = re.compile(r"(?:[A-Za-z][A-Za-z0-9_+-]*/)*[A-Za-z][A-Za-z0-9_+-]*", re.ASCII)
LIMIT = 524_288


class Invalid(ValueError):
    """Invalid input syntax or schema."""


def exact(obj, keys):
    if not isinstance(obj, dict) or set(obj) != set(keys.split()):
        raise Invalid("unexpected object fields")


def stamp(raw):
    if not isinstance(raw, str) or not STAMP.fullmatch(raw) or raw.endswith("-00:00"):
        raise Invalid("timestamp needs YYYY-MM-DDTHH:MM and a known UTC offset")
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise Invalid("invalid timestamp") from exc


def day(raw):
    if not isinstance(raw, str) or not DATE.fullmatch(raw):
        raise Invalid("exception date needs YYYY-MM-DD")
    try:
        return date.fromisoformat(raw)
    except ValueError as exc:
        raise Invalid("invalid exception date") from exc


def clock(raw):
    if not isinstance(raw, str) or not CLOCK.fullmatch(raw):
        raise Invalid("opening times need HH:MM between 00:00 and 23:59")
    return time.fromisoformat(raw)


def windows(obj):
    # null means unknown, not closed. An empty list is affirmatively closed.
    if obj is None:
        return None
    if not isinstance(obj, list) or len(obj) > 16:
        raise Invalid("expected null or at most 16 same-day opening windows")
    parsed = []
    for window in obj:
        exact(window, "open last_entry close")
        start, last, end = (clock(window[key]) for key in ("open", "last_entry", "close"))
        if not start <= last < end:
            raise Invalid("require open <= last_entry < close; overnight hours unsupported")
        parsed.append((start, last, end))
    parsed.sort()
    if any(left[2] > right[0] for left, right in zip(parsed, parsed[1:])):
        raise Invalid("overlapping hours are not accepted")
    return parsed


def label(raw):
    if not isinstance(raw, str) or not 1 <= len(raw) <= 160 or not raw.isprintable():
        raise Invalid("source must be a short printable reference")


def parse(document):
    exact(document, "schema timezone verified_at valid_until source weekly exceptions")
    if type(document["schema"]) is not int or document["schema"] != 1:
        raise Invalid("expected schema 1")
    raw = document["timezone"]
    if not isinstance(raw, str) or len(raw) > 80 or not ZONE.fullmatch(raw):
        raise Invalid("invalid IANA timezone ID")
    try:
        tz = ZoneInfo(raw)
    except ZoneInfoNotFoundError as exc:
        raise Invalid("IANA timezone unavailable; install system timezone data") from exc
    label(document["source"])
    verified = stamp(document["verified_at"]).astimezone(UTC)
    expires = stamp(document["valid_until"]).astimezone(UTC)
    if expires <= verified:
        raise Invalid("valid_until must be after verified_at")
    exact(document["weekly"], "mon tue wed thu fri sat sun")
    routine = {weekday: windows(document["weekly"][weekday]) for weekday in WEEK}
    exceptions = document["exceptions"]
    if not isinstance(exceptions, dict) or len(exceptions) > 366:
        raise Invalid("expected at most 366 dated exceptions")
    override = {}
    for key, hours in exceptions.items():
        exact(hours, "windows source")
        label(hours["source"])
        override[day(key)] = (windows(hours["windows"]), hours["source"])
    return tz, verified, expires, routine, override


def resolve(local_day, wall, tz):
    naive = datetime.combine(local_day, wall)
    possible = set()
    for fold in (0, 1):
        instant = naive.replace(tzinfo=tz, fold=fold).astimezone(UTC)
        if instant.astimezone(tz).replace(tzinfo=None) == naive:
            possible.add(instant)
    if len(possible) != 1:
        return None
    return possible.pop()


def check(document, arrival, duration, checked_at):
    """Use ISO timestamps; arrival carries an explicit offset for the venue's wall time."""
    tz, verified, expires, routine, override = parse(document)
    target = stamp(arrival)
    before = stamp(checked_at).astimezone(UTC)
    if type(duration) is not int or not 1 <= duration <= 1440:
        raise Invalid("duration must be a whole number of minutes from 1 to 1440")
    now = target.astimezone(UTC)
    local = now.astimezone(tz)
    if target.replace(tzinfo=None) != local.replace(tzinfo=None) or target.utcoffset() != local.utcoffset():
        return {"status": "unknown", "reason": "arrival_offset_does_not_match_venue_timezone"}
    finish = now + timedelta(minutes=duration)
    result = {"timezone": str(tz), "arrival": local.isoformat(timespec="minutes"),
              "finish": finish.astimezone(tz).isoformat(timespec="minutes")}
    def finish_report(status, reason, **details):
        return {**result, "status": status, "reason": reason, **details}
    if now < before:
        return finish_report("unknown", "arrival_precedes_check")
    if before < verified:
        return finish_report("unknown", "source_verification_is_after_check")
    if before >= expires:
        return finish_report("unknown", "source_is_stale")
    if finish >= expires:
        return finish_report("unknown", "visit_extends_beyond_source_validity")
    local_day = local.date()
    if local_day in override:
        selected, source = override[local_day]
        rule = "exception"
    else:
        selected, source = routine[WEEK[local_day.weekday()]], document["source"]
        rule = "weekly"
    result.update(rule=rule, source=source)
    if selected is None:
        return finish_report("unknown", "hours_unconfirmed")
    if not selected:
        return finish_report("blocked", "closed_for_day")
    resolved = [tuple(resolve(local_day, point, tz) for point in window) for window in selected]
    if any(None in window for window in resolved):
        return finish_report("unknown", "ambiguous_or_nonexistent_schedule_boundary")
    if any(start >= end or not start <= last < end for start, last, end in resolved):
        return finish_report("unknown", "invalid_schedule_after_timezone_resolution")
    reason = "arrival_outside_opening_windows"
    for start, last, end in resolved:
        if not start <= now < end:
            continue
        details = {"opening": start.astimezone(tz).isoformat(timespec="minutes"),
                   "last_entry": last.astimezone(tz).isoformat(timespec="minutes"),
                   "closing": end.astimezone(tz).isoformat(timespec="minutes")}
        if now > last:
            return finish_report("blocked", "after_last_entry", **details)
        if finish > end:
            return finish_report("blocked", "duration_exceeds_window", **details)
        return finish_report("fits", "within_this_snapshot", **details)
    return finish_report("blocked", reason)


def pairs_unique(pairs):
    output = {}
    for key, value in pairs:
        if key in output:
            raise Invalid("duplicate JSON key")
        output[key] = value
    return output


def reject_constant(_):
    raise Invalid("non-finite JSON number")


def load(path):
    with open(path, "rb") as handle:
        data = handle.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise Invalid("input exceeds 512 KiB")
    return json.loads(data.decode("utf-8"), object_pairs_hook=pairs_unique,
                      parse_constant=reject_constant)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file")
    parser.add_argument("--arrival", required=True)
    parser.add_argument("--minutes", required=True, type=int)
    parser.add_argument("--checked-at", required=True)
    args = parser.parse_args(argv)
    try:
        result = check(load(args.file), args.arrival, args.minutes, args.checked_at)
    except (OSError, ValueError, OverflowError, RecursionError) as exc:
        result = {"status": "invalid", "reason": str(exc) if isinstance(exc, Invalid)
                  else "unreadable or invalid UTF-8 JSON or out-of-range data"}
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return {"fits": 0, "blocked": 1, "invalid": 2, "unknown": 3}[result["status"]]


if __name__ == "__main__":
    sys.exit(main())

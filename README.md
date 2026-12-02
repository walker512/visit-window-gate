# Visit Window Gate

Check whether **a whole visit** fits a venue's opening hours, not just whether
its door is open when you arrive. Intended for offline itinerary validators,
tourist information tools, and trip planning spreadsheets. No map, account,
API key, bookings, or network calls. All examples are fictional.

## Quick start

Python 3.9+ with IANA timezone data available to standard-library `zoneinfo`.
Most Linux/macOS setups already have a database. On platforms without one,
install the Python `tzdata` package separately; it is not bundled.

```sh
python gate.py example.json --arrival 2026-12-02T14:00-05:00 --minutes 60 --checked-at 2026-12-02T08:00-05:00
python gate.py example.json --arrival 2026-12-02T14:00-05:00 --minutes 61 --checked-at 2026-12-02T08:00-05:00
python -m unittest -v
```

The first visit fits exactly. The second reaches the door before closing but
does not finish in time. Both use the exception ending at 15:00, rather than
the normal 17:00 closing time. Arriving 14:05 is already past the exception's
last entry and explicitly blocked, even for a five-minute visit.

| Status | Exit | Meaning |
| --- | ---: | --- |
| `fits` | 0 | The visit fits the supplied snapshot, not a real-time guarantee |
| `blocked` | 1 | Known closure, late admission, or too short a window |
| `invalid` | 2 | The file or inputs could not be processed |
| `unknown` | 3 | Source or local-time evidence cannot safely determine admission |

The output includes a stable reason code and applicable source and local
cutoffs when known. As a library, call
`check(document, arrival, duration, checked_at)` in `gate.py`.

## Data contract

Start with `example.json`. Set the venue's IANA timezone, `source` to a short
reference, and `verified_at` and `valid_until` to offset-aware timestamps.
Validity is user-assigned, not automatically authenticated. The visit must
end strictly before expiry; a source from the future, already stale, or lacking
coverage at the proposed visit returns unknown.

`weekly` has seven lowercase three-letter weekday keys; a dated
`exceptions[YYYY-MM-DD]` object supplies `windows` and its own source and
**replaces**, rather than extends, that day's routine schedule.
`windows: []` means documented closed, while `windows: null` means unknown.
Each opening requires a same-day `open`, `last_entry`, and `close` in HH:MM.
Separate non-overlapping morning and afternoon windows are supported. A stay
cannot bridge lunch or a closure. Overnight schedules are rejected.
Arrival exactly at last entry and departure exactly at closing are allowed.

`--arrival` is venue-local `YYYY-MM-DDTHH:MM±HH:MM`, using the real offset for
that instant (or `Z` for a zero offset). The check time can use any known
offset. An incorrect venue offset returns unknown. Explicit offsets distinguish
the two occurrences of a repeated arrival minute, but an ambiguous or
nonexistent schedule boundary returns unknown. Durations are 1–1440 **elapsed**
minutes; spring-forward and fall-back changes are calculated on the UTC
timeline rather than subtracted from the visible clock.

The planner does not verify the publisher, queue lengths, membership, tickets,
accessibility, price, capacity, or the current opening status. Review long-range
plans as updates arrive. Do not enter credentials or sensitive traveler details
as source references. JSON is capped at 512 KiB. Snapshot labels appear in output.
The fixture and tests exercise cutoffs, exceptions, source validity, time-zone
offsets and both seasonal clock changes; no claims about untested live services.

MIT · walker512.

# Spec: history cache

Status: draft 8, 2026-12-29. Matches the code as built through increment 4 (30 s interval, 45-day window, monthly figure from the cache).

## 1. Purpose

The meter keeps 30-minute cumulative energy counters for today and the previous 45 days (the protocol's day offset goes up to 99, see known limits). The device reads one day with two requests: a write of the day offset (`E5`) and a read of that day's 48 counters (`E2`). Counters for a past time never change, but before the cache the app asked for the same day every 60 s. In the 2026-08-15 log it wrote the same offset 488 times in 14.3 hours and received the same answer each time, about 20% of all meter requests.

The history cache keeps each past day on flash, keyed by its date, so that a day is asked for once. It also leaves the half-hourly data on the device for offline analysis.

## 2. Principles

1. **Only past days are cached.** A day is fetched after it has ended, stored once, and never changed or asked for again. Today is not in the cache.
2. **Keys are dates.** The meter is asked for "the day N days ago", and that offset is worked out only at the moment of a request.
3. **Raw counters are stored**, exactly as the meter reported them.
4. **No requests around midnight**, when the device and the meter may disagree about the date.
5. **The cache is optional.** Nothing in normal operation depends on it. When it has no answer, the driver's existing path is used.
6. **Simple code, existing structure.** The cache is one small class in a new module. The driver and the app gain small additions at their existing call sites.

## 3. Data

- **A date** is `(year, month, day)`, the first three fields of a MicroPython time tuple.
- **A day** is 48 counters. Slot `i` is the reading at `i * 30` minutes after 00:00.
- **No data.** The meter marks a slot it has no reading for with `0xFFFFFFFE`. The driver turns that into `None`, and the cache writes `None` back to flash as the same marker.
- **Why raw counters and not kWh.** The device computes with 32-bit floats. A single reading survives that (the logs show `10283.101` for 10,283.1), but a difference between two readings does not (`312.30078` for 312.3), and half-hourly usage is such a difference. Integers subtract exactly. Conversion to kWh stays in the driver, which reads the coefficient (`D3`) and unit (`E1`) from the meter.

The meter properties involved:

| Forward | Reverse | What the meter returns | Used for |
|---|---|---|---|
| `E2` | `E4` | The 48 counters of one day, chosen by the offset written to `E5` | The cache (`E2` only) |
| `EA` | `EB` | The counter at the last half-hour boundary, with the meter's timestamp | The monthly figure today. Provisional values later (section 8) |
| `E0` | `E3` | The counter at this moment, without a timestamp | Not used |

**Gaps are kept as gaps.** If the meter reports "no data" for some slots of a past day, the day is stored as it came and is not asked for again.

- A gap normally means the meter has no reading for that slot, for example after a power cut, and asking again returns the same gap. Without this rule such a day would be requested for as long as the meter keeps it.
- A gap is never filled with an estimate, because an invented value could not be told apart from a real one later.
- The one case where this could lose a real value is yesterday, fetched right after midnight, if the meter had not yet recorded yesterday's last readings in its history. The last reading of a day is the 23:30 one and the earliest fetch is at 00:02, so the meter has had 32 minutes. This is accepted as a low risk, and no retry is built for it.

## 4. Flash layout

`<dir>/<meter id>/YYYY-MM.bin`, with `<dir>` defaulting to `/flash/hist`.

- One file per month with 31 records, one per day of the month. The record for day `d` starts at byte `(d - 1) * 196`.
- A record is 48 counters as unsigned 32-bit big-endian values, followed by a CRC32 of those 192 bytes.
- A new file is filled with `0xFF`.

Why this layout:

- A day's place follows from its date alone, so there is no index file to keep in step with the data.
- The meter ID is the folder name, so a replaced meter starts a new folder with no special handling.
- A torn write fails the CRC at the next start-up, and that day is fetched again if the meter still has it.

Capacity, measured on the device on 2026-12-29: the filesystem has 4,096-byte blocks, 446 in total and 378 free, which is about 1,512 KB free. A month file holds 6,076 bytes and occupies two blocks, so a year of history takes about 96 KB. That is room for roughly 15 years.

Rules:

- A day is written as soon as it has been fetched and has passed validation: 45 writes during the first backfill, then one a day.
- Files are kept indefinitely. Nothing is deleted automatically.
- A new month file is started only if at least `reserve_kb` is free at that moment (default 64 KB). If it is not, or if a write fails, the cache stops fetching until the next restart. Days already stored are still served.

## 5. The cache (`history.py`)

One class, about 200 lines, with no imports from the rest of the project. It reads the time from `utime`, as the driver does.

```python
h = History(fetch, meter_id, dir='/flash/hist', interval=30, guard=120, reserve_kb=64)

h.get(date)     # the 48 counters of a past day, or None if the day is not cached
h.step()        # called once per main loop iteration; makes at most one meter request
h.status()      # {'stored', 'missing', 'full', 'requests', 'failed', 'rejected', 'discarded'}
```

`fetch` is the driver's `history_power(day)`. Passing it in keeps the cache independent of the driver and lets the tests use a fake meter.

### 5.1 What it keeps in memory

| State | Why |
|---|---|
| Which days are on flash | Read once at start-up by checking every record's CRC, then updated as days are written. It answers "is this day stored?" without reading flash |
| The date a caller last asked for and did not get | So that `step()` can fetch it first |
| When the next request may go out | Pacing |
| Whether flash is full | To stop fetching |
| Four counters | For the status |

Nothing about today's date is kept, so there is nothing to do when the date changes. The record of stored days grows by one entry per stored day, roughly 13 KB per year of history. It does not grow with uptime.

### 5.2 `get(date)`

Returns the day from flash if it is stored. Otherwise it returns `None` and remembers the date. It never touches the meter. A stored record that can no longer be read also returns `None`. That day then counts as missing and is fetched in its turn, without being put first.

`date` is a MicroPython time tuple, as `utime.localtime()` returns. Only its year, month and day are used, so `(year, month, day)` on its own is accepted too. MicroPython has no date type of its own: its time functions use this tuple or seconds since the epoch. The `datetime` module is a separate package and is not used, to avoid a dependency.

### 5.3 `step()`

In order:

1. **May a request go out?** Not if flash is full, not within `interval` seconds of the start of the last request (default 30 s), and not within `guard` seconds of midnight (default 120 s each side).
2. **Which day?** The date a caller is waiting for, if the meter still has it and it is not stored. That date is taken once: if its request fails, the caller's next `get()` puts it first again. Otherwise the oldest day in the meter's window (the 45 days before today, `WINDOW_DAYS`) that is not stored, found by walking forward from the oldest day and stopping at the first one missing. The oldest day is the next to leave the window, so it is the one that cannot wait.
3. **Ask the meter**, using the number of days from that date to today. A failure is counted, and the day is tried again after the interval.
4. **Did it run into midnight?** If the date changed during the request, or the time is now inside the guard, the answer is discarded, because there is no telling which day it is for.
5. **Is the answer believable?** See 5.4.
6. **Store it.**

It returns `None` if no request was made, and otherwise `(outcome, date, why)` with outcome `stored`, `failed`, `rejected` or `discarded`.

Consequences:

- A full backfill is 45 requests over about 23 minutes. After that there is one request a day, at about 00:02, for the day that has just ended.
- When nothing is missing, `step()` looks again after one interval, not on every tick.
- A request that starts just before the guard and runs into it is wasted. If it was for the oldest day in the window, that day is lost, because the meter no longer has it after midnight.

### 5.4 Validation

An answer is stored only if:

1. the offset the meter echoes is the one asked for;
2. there are 48 slots, and the counters do not go down within the day;
3. it fits between its neighbours on flash: the last counter of the day before is not above its first, and its last is not above the first counter of the day after.

The third check catches a day returned for the wrong date. Counters only go up, so such a day overlaps the range of the day next to it, unless consumption was zero all day.

On a failure only the new answer is turned away, and it is asked for again after the interval. A stored day is never erased: it passed the same checks when it was filed, and one clash does not show which of the two is wrong.

### 5.5 Dates and time

- `utime.localtime()` is used to read today's date and the time of day.
- Date arithmetic ("the date N days before", "days between two dates") uses `utime.mktime()` with `utime.gmtime()`, which involve no timezone.

## 6. Integration

### 6.1 Driver (`BP35A1.py`)

Done:

- The `E2` reply is parsed into the echoed offset and all 48 raw counters, with `None` for a slot without data. `monthly_power()` takes the first counter and applies the coefficient and unit itself. It raises if the meter's own answer has no first counter.
- New `history_power(day)`, next to `monthly_power()`: writes `E5`, reads `E2`, and returns the echoed offset and the 48 counters.
- `monthly_power()` takes the reading day from the cache (increment 4). The driver has an optional attribute `history`, a function that takes a date and returns that day's 48 counters or `None`. The app sets it to the cache's `get`. The driver does not import `history.py`.

```python
collect = last_collect_day(self.collect_date)      # (year, month, day)
slots = None
if self.history:
    try:
        slots = self.history(collect)
    except Exception as e:
        logger.exception(e)
if not slots or slots[0] is None:
    # write E5, read E2, as before
collected_power = slots[0] * self.power_coefficient * self.power_unit
```

- With the day in the cache the driver makes only the `EA` read. Otherwise it writes `E5` and reads `E2` as before, and the miss puts that day first in the cache's queue.
- `last_collect_day()` returns the reading day as `(year, month, day)`. It is passed to the lookup as it is, and `monthly_power()` formats it into the string it returns to the app, which is unchanged.
- The driver and the cache refer to each other: `step()` calls the driver's `history_power()`, and `monthly_power()` calls the cache's `get()`. This cannot loop, because `get()` only reads flash. It must not be changed to fetch on a miss.

### 6.2 App (`apps/SMM.py`)

Done in increment 3b:

- The cache is built after the meter has been joined, with the meter's manufacturer code and production number as its ID. It uses the constructor defaults. Settings are not read from `SmartMeter.json`: passing a whole config block through to the constructor would let any key in that file reach the cache unchecked.
- `hist.step()` is called once per loop iteration. When it reports that something happened, the event and `hist.status()` are logged, and the status is published if MQTT is connected.
- The module is imported inside the same guarded block that builds the cache, so that even a failure to load it cannot stop the app.

Done in increment 4: after building the cache the app sets `bp35a1.history = hist.get`. The loop's call, `bp35a1.monthly_power()`, is unchanged.

**The cache must never get in the way of normal operation.** The display and the real-time MQTT publishing carry on whatever happens to it:

- Building the cache and `h.step()` are wrapped in the app, and the lookup is wrapped in the driver, so that an error is logged and ignored. If the cache cannot be built, the app runs without it.
- When `get()` has no answer the driver's existing path is used, so the monthly figures do not depend on the cache.
- Inside the module, flash trouble is not raised: a record that cannot be read counts as missing, and a write that fails stops further fetching.
- A history request uses the radio for about 5 seconds, like any other request. During a backfill this makes the loop skip some polling cycles (section 11). In steady state it happens once a day.

When the cache has no baseline:

- **Until the reading day has been fetched.** At a first install that is the first request.
- **For the whole of a meter reading day**, about once a month. The baseline is then today's 00:00 reading, and today is not cached. On that day the device behaves as it did before the cache.

## 7. Status and export

Built:

- **Status.** The app publishes `h.status()`, retained, to `echonet/<device_id>/history/status`. It does so only when the cache has made a request and MQTT is connected at that moment, so after the backfill the topic is refreshed about once a day. The status is logged, not published, at start-up.
- **Files.** The month files can be copied over USB with `mpremote cp`.

Not built yet (increments 6 and 7):

- **`utils/hist2csv.py`** decodes the month files to CSV, with coefficient and unit as options, because the files hold raw counters only.
- **Per-day publish.** When a day is stored, the app publishes it once, not retained, to `echonet/<device_id>/history/day/<YYYY-MM-DD>` with the date, coefficient, unit and the 48 counters. Retained messages are avoided because they would accumulate on the broker without limit.
- **On request (optional).** A date or a range published to `echonet/<device_id>/history/get` is answered on the day topic, one day per loop iteration, with a "missing" reply for a date that is not stored. Without this, a subscriber that was not listening when a day was published can only get it over USB. It needs the subscribe path from `spec-ota-config.md`.

## 8. Provisional values (increment 5, design open)

The meter pushes the forward and reverse half-hourly counters (`EA`, `EB`) every 30 minutes, and the main loop reads `EA` every 60 s. Both carry the meter's own timestamp. The driver discards the pushed ones today.

The intent:

- Keep these values for today in memory only, marked as provisional. They are never written to flash.
- When a day is fetched through the history query, compare the two and count matches and mismatches. That shows whether the pushed values can be trusted.
- A provisional value never replaces or blocks a confirmed one.

How they are held, alongside the confirmed data or in a separate small list, is undecided and is settled when increment 5 starts.

## 9. Increments

Each step is pushed and observed before the next. The monthly figure kept coming from the existing path until increment 4, so the cache ran alongside the earlier behaviour before anything depended on it.

| # | Increment | Touches | Result | State |
|---|---|---|---|---|
| 1 | Test harness (`spec-testing.md`) | `tests/`, `Makefile`, `utils/loganalyze.py` | `make test` against unchanged code | Done |
| 2 | Driver: `E2` returns all counters, `history_power(day)` | `BP35A1.py` | Monthly figure unchanged | Done. On the device since 2026-12-29 |
| 3a | The cache module | `history.py`, `tests/` | `make test` with a fake meter | Done 2026-12-29, 36 tests now |
| 3b | Wire the cache into the app, not yet used | `apps/SMM.py`, `Makefile` | Backfill completes, month files appear, a restart repeats nothing, status is published | Done on the device, 2026-12-29: the backfill completed at 10:35 (`stored: 45, missing: 0`) and no request followed it, failed requests were retried, nothing was rejected, each restart carried on from the next day. Still to see: the status on MQTT, and the daily request after midnight |
| 4 | Monthly figure uses the cached baseline | `BP35A1.py`, `apps/SMM.py` | `E5` and `E2` requests drop to about one a day, figure unchanged | On the device since 2026-12-29 11:46. First three minutes: the 60 s block sent only `EA`, no `E5` or `E2`, and the baseline is the same 9,970.8 kWh as before the change. Still to see: a full day, and the reading day on 5 January |
| 5 | Provisional values | `BP35A1.py`, `history.py`, `apps/SMM.py` | Match and mismatch counts in the status | To do |
| 6 | Export: `hist2csv.py`, per-day publish | `utils/hist2csv.py`, `apps/SMM.py` | A CSV of stored days | To do |
| 7 | Optional: export on request | `apps/SMM.py`, `history.py` | A requested date or range is published | To do |

## 10. Tests

Tests are written before the code they cover and run with `make test`. The harness is described in `spec-testing.md`. The cache is given a fake meter whose counters depend only on the date, and its time comes from the tests' stand-in `utime`.

What `tests/test_history.py` covers:

| Area | Positive | Negative |
|---|---|---|
| Backfill and flash | Fills the window oldest first and stops. Request sequence and record bytes against baselines. A restart asks for nothing already stored. A day with gaps, and days before installation, are stored once. Yesterday is fetched after midnight | A flipped bit, a truncated file, a month file that disappears, no room on flash, a failed request |
| Wanted date | Fetched first, taken once. A full time tuple names its day, for a stored day and for a missing one | Today, and dates the meter does not have, are never fetched |
| Midnight | A request just before the guard is allowed. Backfill across midnight asks for no date twice | Nothing starts in the guard. A request that ends in the guard, or crosses midnight, is discarded |
| Validation | Clean days are accepted | Wrong offset echoed, counters that go down, a day returned for the wrong date, a clash that lasts |
| Dates | Date arithmetic against the calendar across a year end and a leap day, and just after midnight local time | |
| Status | After a backfill, against a baseline. An empty store | |

`monthly_power()` with a lookup is in `tests/test_driver.py`. With the day in the cache only `EA` is requested and the result matches the same baseline file as the three-request form. A counter of zero is used as a value. A miss, a lookup that raises, and a cached day without a 00:00 reading each fall back to the meter with the same result. A failed `EA` read raises. The lookup is asked for the day `last_collect_day()` gives, also from a date in January that reaches back into December. `tests/test_reading_day.py` checks, for every day across a year end and four calendars, that `last_collect_day()` (asked of the cache) and today minus `days_after_collect()` (asked of the meter) are the same day.

To come with their increments: provisional values, `hist2csv.py`, export on request.

On the device, by hand: compare request counts per property for 24 hours before and after increment 4, and the monthly figure across a restart and across a meter reading day. From increment 3b on, the cache also writes `E5`, so the log analyser should count slow cycles by the half-hourly read: `--slow-epc EA`.

## 11. Known limits

- **On a meter reading day the cache does not help** (section 6.2).
- **A request that keeps failing is retried every interval without limit.** At the default of 30 s that is up to 2,880 requests a day, twice what the app sent for the monthly figure before the cache. It is still one short request per 30 s, and far below anything the radio limits.
- **A clash that lasts holds the cache up.** If a stored day is the wrong one, the day next to it is rejected every time. Because the oldest missing day is asked for first, the days behind it are not fetched either. The `rejected` count in the status keeps rising. The remedy is manual: delete the month file and let it be fetched again.
- **A gap in yesterday's data is never retried** (section 3).
- **The driver's existing `E5` and `E2` path remains as the fallback**, with the midnight ambiguity noted in its own TODO.
- **Month files hold raw counters only**, with no coefficient or unit.
- **Counter wrap is not handled.** It would fail the "counters do not go down" check. At about 4,000 kWh a year it is decades away for this meter.
- **The loop glue in `apps/SMM.py` is not covered by automated tests.**
- **The window is 45 days, although the protocol's day offset goes up to 99.** Measured on 2026-12-29 with the window still at 99: the meter answered every request for 46 to 99 days back with "no data" in all 48 slots. Real data began 45 days back, and that day was partial: at 10:07 its slots up to 10:00 were already empty. So the meter keeps a rolling 45 days, and the oldest day loses a half-hour slot every half hour. `WINDOW_DAYS` was set to 45 the same day. The figure is not specific to this meter: the Agency for Natural Resources and Energy's material for the next-generation smart meter study group gives it as the current low-voltage specification. Its slide "（参考）現行の低圧スマートメーターの仕様との比較" lists, for the meter itself, 30分値, 有効電力量, 記録期間 45日間. The same slide proposes that the next-generation meter keep its 30-minute values for "精算に必要な期間" (the period needed for billing), with no number. A replacement meter may therefore keep a different number of days, and the constant has to be checked when the meter is changed. Too large a value costs one wasted request per empty day, once. Too small a value only shortens the first backfill. The empty days filed on the device before the change stay on flash and are harmless.
- **`stored` in the status counts empty days too.** A day filed with no readings at all is still a day that will not be asked for again.
- **The status on MQTT can be a day old,** and is missing after a restart until the cache next makes a request (section 7).
- **A reading day whose 00:00 slot is empty in the cache is asked of the meter every minute,** as before the cache, and that raises if the meter has no reading either.
- **During a backfill the cache makes the app skip polling ticks.** The app's loop runs a block only if it samples the clock on the exact second (`t % 60 == 0`, `t % 10 == 0`). A cache request takes about 5 s and settles into starting just after a 10 s cycle, at about :24 and :54, so it is still running at :30 and :00 and those ticks are lost. On 2026-12-29 the 60 s block ran 3 times in the last 7 minutes of the backfill and 21 times in 26 minutes before that, and about a fifth of the 10 s cycles were skipped. It ran every minute again as soon as the backfill ended. In steady state the cache makes one request a day, so at most one tick is lost. The cause is the loop's exact-second test, which also loses ticks without the cache. Fixing it means changing the loop in `apps/SMM.py`, which has not been decided.

## 12. Deferred

| Item | Note |
|---|---|
| Reverse history (`E4`) | One more read per request and a parallel set of files |
| Uptime and free heap as diagnostic sensors | Would show whether the cache changes memory behaviour over a long uptime |
| Meter clock check | Compare the meter's date and time (`98`, `97`) with the device clock at start-up |
| Deleting old months | Not needed for about 15 years at the measured capacity |
| History by absolute date (`EC`, `ED`) | Removes the offset ambiguity, but returns 12 slots per read, so a day costs four requests where `E2` costs one |
| Reading day logic in its own module | Would let the monthly calculation leave the driver |
| Several properties in one request | Recommended by the operating guideline. Reading current and power together would halve the real-time traffic. It does not help the backfill, where each day needs its own offset write. The driver would have to parse replies with more than one property, and replies in which only some properties were answered |

## 13. Open questions

1. **Backfill pace: settled at 30 s on 2026-12-29.** The interval is our own choice. No rule was found that sets a minimum:
   - The official operating guideline for route B (low-voltage meters, chapter 11 "communication frequency") gives no number. It calls the link best-effort and recommends reducing load by reading several properties in one request. The wording was checked against the current edition on 2026-12-29.
   - The hard limit is the radio's regulatory transmit-time limit, which the BP35A1 module enforces itself: it reports `EVENT 32` when the limit is reached and cancels sends until `EVENT 33`. No log to date contains either event, with the app sending about 15 requests a minute.
   - Before the cache the app sent the same pair of requests every 60 s for months, so 60 s is proven on this meter. A shorter interval is a matter of leaving room for the real-time polling, not of a protocol limit.
2. **How provisional values are held** (section 8).
3. **Ask only as far back as the meter keeps: settled on 2026-12-29.** `WINDOW_DAYS` is 45, a constant and not a setting (see known limits).

## 14. Changes by file

| File | Change |
|---|---|
| `history.py` (new) | The cache |
| `BP35A1.py` | `E2` returns all counters, `history_power(day)`, `history` lookup used by `monthly_power()`. Later: passing on the pushed half-hourly values |
| `apps/SMM.py` | Builds the cache, calls `step()`, gives the driver the lookup, publishes the status. Later: publish stored days |
| `utils/hist2csv.py` (new, later) | Decode month files to CSV |
| `tests/test_history.py` (new), `tests/test_driver.py`, `tests/test_reading_day.py` | Section 10 |
| `Makefile` | `history.py` is pushed to the device with the other modules |
| `README.md` | Later: describe the cache and the export |

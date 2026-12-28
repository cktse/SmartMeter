# Spec: history snapshot cache

Status: draft 5 for review, 2026-12-28. Clarifies what is held in memory, when a day is written, and how today is handled. Adds a request topic as an optional increment.

## 1. Purpose

The meter keeps 30-minute cumulative energy snapshots for today and the previous 99 days. The device reads them with two requests: a write of the day offset (EPC `E5`) and a read of that day's 48 snapshots (EPC `E2`). Snapshots for a past time never change, but the current code asks for the same day every 60 s. In the 2026-08-15 log the device wrote the same offset 488 times in 14.3 hours and received the same payload each time, and that block was about 20% of all meter requests.

This spec defines a cache that holds every snapshot the meter can provide, keyed by calendar date and persisted to flash. Each confirmed snapshot is requested from the meter at most once.

## 2. Design rules

1. **History queries are the authority.** A slot is *confirmed* only when it came from an `E2` history response. Only confirmed slots are persisted.
2. **Observed readings are provisional.** `EA` and `EB` values the device sees anyway are held in the same cache structure, in RAM only, flagged as provisional. They are replaced by confirmed values when the day is fetched through a history query on the following day.
3. **Keys are dates.** Everything stored, queued or requested by callers is identified by calendar date and slot (0 to 47). A day offset exists only inside one meter transaction and is computed immediately before it.
4. **Confirmed slots are immutable.** A confirmed slot is never overwritten and never requested again.
5. **Cache first.** A caller asks the cache. On a miss the cache queues the date for a meter fetch.
6. **No history transaction at midnight.** The mapping from offset to date is ambiguous while the device and meter may disagree on the date.
7. **Only finished days are persisted.** A day is written to flash once, after it has ended. After a restart the cache is rebuilt from flash and only the missing dates are requested.
8. **One copy of each fact.** The store holds raw counters and nothing derived from them.
9. **Keep the existing code structure.** The cache is a new module. The driver and the app gain small additions at their existing call sites, and working code is not moved or rewritten. Anything the feature does not need is listed in section 14 and decided later.

## 3. Scope

In scope: the cache and its flash store, the backfill scheduler, the midnight guard, validation of fetched data, the use of the cache by the monthly energy calculation, provisional slots, and export for offline analysis. These are delivered as separate increments (section 11).

Out of scope: the absolute-timestamp history properties (`EC`/`ED`), see section 13. Deferred items are listed in section 14.2.

## 4. Data model

- **Slot:** the raw 32-bit counter the meter reports for one 30-minute boundary. Slot `i` of a date is the reading at `i * 30` minutes after 00:00.
- **No data:** the meter marks a slot it has no reading for with `0xFFFFFFFE`. The driver turns that into `None`, so no other module sees the marker. The flash store writes `None` back as `0xFFFFFFFE`, which is a detail of its file format.
- **Slot source:** confirmed (from a history response) or provisional (from an observed `EA` or `EB` value).
- **Raw values are stored.** Conversion to kWh stays in the driver, which already reads the coefficient (`D3`) and unit (`E1`) from the meter at every connect. The cache and the app treat counters as opaque integers and never convert them.
- **Why not kWh.** The device computes with 32-bit floats, which hold about seven significant digits. A single reading survives that (the logs show `10283.101` for 10,283.1), but a difference between two readings does not (`312.30078` for 312.3), and half-hourly usage is exactly such a difference. Integer counters subtract exactly, and one multiplication at the end gives a clean figure. Raw counters on flash are also what the meter reported, independent of any conversion.

Meter properties for cumulative energy, and the part each plays here:

| Forward | Reverse | What the meter returns | Role in the cache |
|---|---|---|---|
| `E0` | `E3` | The counter at this moment. No timestamp | None. It is not tied to a half-hour boundary |
| `EA` | `EB` | The counter at the last half-hour boundary, with the meter's date and time for it | Provisional slots (section 5) |
| `E2` | `E4` | The 48 half-hourly counters of one day, chosen by the offset written to `E5` | Confirmed slots. `E4` is deferred (section 14.2) |

**A past day is fetched once.** The meter takes a reading every 30 minutes, at 00:00, 00:30 and so on up to 23:30. Once a day is over, the meter holds every reading it will ever have for that day, and nothing is added later. One fetch after midnight therefore gets everything there is.

**Gaps are kept as gaps.** If the meter reports "no data" for some slots of a past day, the day is stored as it came, gaps included, and is not requested again. There is no retry.

- **Why:** a gap normally means the meter has no reading for that slot, for example because of a power cut, and asking again returns the same gap. Without this rule the device would request such a day on every cycle for as long as it stays in the window. Filling the gap with an estimate is also ruled out, because an invented value could not be told apart from a real one afterwards.
- **The one case where this could lose a real value:** yesterday, fetched right after the day rolls over. If the meter had not yet finished recording yesterday's last readings in its history when the device asks, those slots would come back as "no data", be stored as gaps, and never be asked for again. Older days are not affected, because the meter has had at least a full day to finish with them.
- **Assumption, accepted as low risk:** yesterday's history is complete on the meter when the device asks for it just after midnight. The last reading of a day is the 23:30 one, and the earliest fetch is at 00:02, so the meter has had 32 minutes. No retry logic is built for this case.

**There is no separate status per day.** Whether a day counts as stored is decided by looking for a valid record for that date on flash. No status flag is kept next to the data, so the two cannot disagree.

A date is therefore in one of three states:

| State | Meaning | Requested again |
|---|---|---|
| missing | No valid record on flash | Yes |
| stored | A valid record on flash, with or without gaps | Never |
| today | Held in RAM only | Only when a caller wants a confirmed value from it |

## 5. Provisional slots

- **Sources.** Any `EA` (forward) or `EB` (reverse) value the driver sees, from either of two paths. Both carry the meter's own timestamp for the value.
  - The notification the meter pushes every 30 minutes (ESV `73`). It carries `EA` and `EB` together and arrives without being asked for.
  - The reply to the `EA` read the main loop already makes every 60 s. It carries `EA` only.
- **Coverage.** Forward values come from both paths, so a missed notification is made up by the next read within about a minute. Reverse values come from notifications only, because the app never reads `EB`.
- **Keying.** The slot is derived from the timestamp inside the frame, not from the arrival time. A value is accepted only if its timestamp falls exactly on a half-hour boundary.
- **Lifetime.** Provisional slots are collected for today. At midnight they become yesterday's and are kept only until the history fetch for that day arrives, which is normally about two minutes later. They are then compared with the confirmed values (see the accuracy record below) and removed. If that fetch is delayed, they are pushed out by newer values within about a day.
- **Kept simple.** Provisional values live in one fixed-size list of (date, slot, direction, value) entries, large enough for two days. A new value replaces the oldest entry when the list is full, and a history fetch removes the entries for its date. Nothing special happens at midnight, and the code has no notion of "today" or "yesterday" for these values.
- **Why yesterday's are kept at all.** A full day can only be fetched after it has ended. If the provisional values were dropped at midnight, there would be nothing left to compare the confirmed values against when they arrive. The comparison is their only use after midnight.
- **Never persisted.** The flash writer takes the confirmed slots of a finished day and nothing else. A restart loses provisional slots, and they rebuild as new values are observed.
- **Never authoritative.** A provisional slot never blocks, replaces or invalidates a confirmed one.
- **Accuracy record.** Whenever a history fetch confirms a slot that held a provisional value, the two are compared. Matches and mismatches are counted in the status, and each mismatch is logged with both values. This is the data set for deciding later how far the observed readings can be trusted.

Observing these values costs no meter requests and is not subject to the midnight guard.

## 6. Flash store

Layout: `<dir>/<meter_id>/YYYY-MM.bin`, where `<dir>` defaults to `/flash/hist` and `<meter_id>` is the manufacturer code and production number the driver reads from the meter.

- One file per month, 31 fixed records of 196 bytes, 6,076 bytes per file. The record for day `d` starts at byte `(d - 1) * 196`.
- A record is 48 slots as unsigned 32-bit big-endian values, followed by a CRC32 of those 192 bytes.
- A new file is filled with `0xFF`. A record of all `0xFF`, or one whose CRC does not match, reads as missing.

Reasons for this layout:

- The date is the file name plus the record position, and the meter is the directory name. There is no index or metadata file to keep consistent with the data, and a replaced meter starts a new directory with no special handling.
- Lookup is one seek.
- A torn write fails the CRC and the record reads as missing, which costs one refetch.
- Size is predictable: about 24 KB for the meter's full window and about 73 KB per year.

Rules:

- A record is written once, as soon as a finished day has been fetched and has passed validation. Writing is not batched to the end of the day.
  - During the first backfill that is 99 writes over about 3.3 hours, one after each fetch.
  - In steady state it is one write per day, shortly after the midnight guard ends, when yesterday is fetched.
  - Today is never written while it is still today. A copy fetched early for the billing baseline stays in RAM.
- Files are kept indefinitely. A date that has left the meter's window stays on flash.
- Before creating a month file the store checks free space with `os.statvfs()`. If it is below the reserve (default 64 KB) the store stops writing and reports the condition in the status. It does not delete old months on its own.
- **With persistence off, backfill is suspended.** A fetched day would have nowhere to go and would be requested again. Only a date a caller asks for (the billing baseline) is fetched, and the most recent such record is held in RAM.

## 7. Cache interface

`history.py` is a new module with no imports from the rest of the project:

```python
h = History(fetch, clock, meter_id, dir='/flash/hist', interval=120, guard=120, reserve_kb=64)

h.get(date, slot, provisional=False)      # raw value or None; a miss queues the date
h.get_day(date, provisional=False)        # 48 values with None for gaps; a miss queues the date
h.observe(timestamp, raw, direction)      # an EA or EB value seen by the driver
h.step()                                  # scheduler tick, called from the main loop
h.status()                                # coverage and counters, section 10
```

- `fetch` is the driver's new `history_power(day)` method (section 9.1), `clock` is a function returning local time, and `meter_id` is a string. The app passes all three in.
- Tunables are constructor arguments with defaults. The app passes values from an optional `history` block in `SmartMeter.json`.
- `get()` and `get_day()` return confirmed values only, unless the caller passes `provisional=True`. Neither call blocks or touches the meter. A miss on a confirmed value marks the date as wanted, and the value appears after a later `step()`.
- A date outside the meter's window (older than 99 days, or in the future) that is not on flash returns `None` and is not queued.

What is held in RAM is fixed in size and does not grow with uptime:

| In RAM | Size |
|---|---|
| A table of which dates in the 99-day window are stored on flash | About 100 flags |
| Today's confirmed record, only if it was fetched early for the billing baseline | 48 slots |
| The provisional list (section 5) | Fixed, two days of entries |
| With persistence off only: the most recently wanted day | One record |

- The window's 99 days of slots are not held in memory. Any other day is read from flash when something asks for it, which is one seek and 196 bytes.
- At day rollover the table slides by one day. The date that left the window is dropped from the table, and its record stays on flash.

At boot the cache scans the month files that cover the window, checks each record's CRC, and rebuilds the table. The files are not loaded into memory. No meter request is made for any date already stored, so a restart costs requests only for dates that are missing. What a restart loses is the RAM-only part: provisional slots, and today's record if it had been fetched early.

## 8. Scheduler

`h.step()` runs once per main loop iteration and performs at most one meter transaction per call. A transaction is one call to `fetch`, which is one `E5` write followed by one `E2` read. Whether a transaction is due is decided by elapsed time since the last one.

### 8.1 What to fetch next

1. **Wanted dates**, most recently requested first. This is how the billing baseline (section 9.2) gets priority.
2. **Backfill**, oldest missing date in the window first. The oldest day leaves the meter's window at the next midnight, so it is the only one that can be lost by waiting.

Stored dates are never selected.

Today (offset 0) is not part of backfill and is not fetched routinely. Its confirmed data arrives the next day, when it is fetched as yesterday. It is fetched early only when a caller asks for a confirmed value from it, which in this spec means the billing baseline on a meter reading day: once after the guard window ends, and once more after any restart on that day.

Steady state is therefore one transaction per day, shortly after the guard window ends, plus one on a meter reading day for the baseline.

### 8.2 Pacing

- Minimum interval between history transactions: `interval`, default 120 s. A full 99-day backfill takes about 3.3 hours at that pace and then stops. The current code runs the same pair of requests every 60 s indefinitely.
- After a timeout or an error response the interval doubles, up to 30 minutes, and returns to the default after a success.
- Instantaneous polling (`E7`, `E8`) and the `EA` read keep their existing cadence and are never displaced by backfill.

### 8.3 Midnight guard

The device clock is held by the RTC and re-synced by NTP, so its error is a few seconds at most. The guard only has to cover the meter's clock error and the length of a transaction.

- No history transaction starts within `guard` seconds of midnight, default 120 s each side.
- No transaction starts within 150 s before the window either, so that a transaction with two timeouts still ends before it.
- The offset is computed from the device date immediately before the fetch, as `today - date` in whole days, using epoch-day arithmetic.
- After the response the device date is read again. If it differs from the date at the start, or the time is inside the guard window, the response is discarded and the date stays queued.

### 8.4 Validation of a fetched day

A response is accepted only if all of these hold:

1. The offset echoed in the response equals the offset requested.
2. The transaction started and ended on the same device date, outside the guard window (8.3).
3. Values are non-decreasing across the slots that hold data.
4. Continuity with stored neighbours: the last value of the previous date is not greater than the first value of this date, and the last value of this date is not greater than the first value of the next date.
5. If a confirmed copy of this date is already held (today fetched earlier for the baseline), every slot it holds has the same value in the response.

Checks 4 and 5 are what catch a day stored under the wrong date. A record shifted by one day overlaps its neighbour's range and fails check 4 unless consumption was zero for the whole day.

On a failure of check 4 or 5 the response is discarded, the stored records involved are erased, and their dates are queued again. Nothing is repaired by guessing which side was right. Every validation failure is counted in the status.

A disagreement with a provisional slot is not a validation failure. The confirmed value is kept and the mismatch is recorded as in section 5.

## 9. Integration with the existing code

### 9.1 Driver (`BP35A1.py`)

All additions follow patterns already in the file. `collect_date`, `days_after_collect()`, `last_collect_day()` and the constructor stay as they are.

- **`E2` parsing returns all slots.** The `E2` branch in `wait_for_data()` returns the day and the 48 raw values, with `None` for a slot the meter has no data for. It used to return the day and the first value in kWh. `monthly_power()` takes the first slot and applies the coefficient and unit itself, and raises if that slot is `None`. Before this change the no-data marker would have been used as a number and a nonsense monthly figure published.
- **New method `history_power(day)`**, next to `monthly_power()`: writes `E5` with the given offset, reads `E2`, and returns the echoed day and the 48 raw values.
- **One conversion helper, later.** The expression that turns a counter into kWh now appears in two places in the driver. A single helper is added when a further caller needs it, in increment 4 at the earliest.
- **`monthly_power(baseline=None)`** gains one optional argument (section 9.2).
- **Optional `on_reading` callback**, default `None`. At the two places where notification frames are discarded today (`wait_for_data()` and `drain()`), and where the `EA` response is parsed, the driver passes the timestamp, raw value and direction to the callback if one is set. The notification frame carries two properties, so this needs one small helper that walks the properties in a frame. The existing fixed-offset parsing for responses is not changed.

### 9.2 Monthly energy (`apps/SMM.py`)

The app looks up the baseline and passes it to the driver:

```python
baseline = h.get(reading_date, 0)                 # confirmed 00:00 reading on the last meter reading day, or None
(collect, power_kwh, cumulative_kwh) = bp35a1.monthly_power(baseline)
```

- With a baseline, `monthly_power()` skips the `E5` write and the `E2` read, converts the raw baseline to kWh, reads `EA` as today, and returns the same tuple as today.
- Without one (`None`), it runs the existing `E5` and `E2` path unchanged. This happens until the cache holds the baseline: for the first transaction after a first install, and for a short time after midnight on a meter reading day.
- `reading_date` comes from the driver's existing `last_collect_day()`.
- The `EA` read keeps its 60 s cadence.
- The baseline is not stored separately. It is the date key resolved against the history store.

Other additions to the app: build `History` after `bp35a1.open()`, set `bp35a1.on_reading = h.observe`, call `h.step()` once per loop iteration, and publish the status.

## 10. Status and export

Status, returned by `h.status()` and published retained by the app through the existing client to `echonet/<device_id>/history/status` after each transaction:

```json
{"first": "2026-09-10", "last": "2026-12-17", "stored": 98, "missing": 1,
 "requests": 214, "timeouts": 9, "rejected": 0,
 "provisional": {"held": 21, "matched": 412, "mismatched": 0},
 "persist": "ok", "flash_free_kb": 1480}
```

Export for offline analysis:

- The month files can be copied over USB with `mpremote cp`. A new `utils/hist2csv.py` decodes them to CSV off device. Coefficient and unit are command line options with defaults, because the files hold raw counters only.
- When a day is stored, the app publishes it once, not retained, to `echonet/<device_id>/history/day/<YYYY-MM-DD>` as JSON with the date, the coefficient and unit read from the meter, and the 48 raw values.

Days are not published as retained messages, because that would leave an unbounded number of retained topics on the broker. The consequence is that a subscriber that was not listening when a day was published cannot get it over MQTT, and the first backfill publishes 99 days in a few hours.

Export on request (optional, increment 7) closes that gap:

- **Request:** a date (`2026-12-15`) or a range (`2026-12-01/2026-12-15`) published to `echonet/<device_id>/history/get`.
- **Reply:** each requested day on the day topic above, not retained, one day per loop iteration so that polling is not held up.
- **A date that is not on flash** gets a reply on the same topic that carries the date and marks it as missing, so the requester is not left waiting.
- A new request replaces one still being answered.
- It uses the subscribe path defined in `spec-ota-config.md`, so it is built after that spec's increment 4.

## 11. Increments

Each step is pushed and observed before the next one starts. The monthly figure keeps coming from the existing path until increment 4, so the cache runs alongside the current behaviour before anything depends on it.

| # | Increment | Touches | Observable result |
|---|---|---|---|
| 1 | Test harness and baselines for current behaviour (`spec-testing.md`, T1 to T3) | `tests/`, `Makefile`, `utils/loganalyze.py` | `make test` passes against unchanged code |
| 2 | Driver: `E2` returns all slots, new `history_power(day)` | `BP35A1.py` | Monthly figure unchanged in the device log. `history_power()` is first used on the device in increment 3. Code and tests done 2026-12-28 (49 tests), device run still to do |
| 3 | Cache: store, scheduler, guard, validation, status. Not yet used by anything | `history.py`, `apps/SMM.py` | Backfill completes, month files appear, a restart makes no repeat requests, status shows coverage |
| 4 | Monthly energy uses the cached baseline | `BP35A1.py`, `apps/SMM.py` | `E5` and `E2` requests in the log drop to about one a day. Monthly figure identical to before |
| 5 | Provisional slots and the accuracy record | `BP35A1.py`, `history.py`, `apps/SMM.py` | Match and mismatch counts in the status |
| 6 | Export: `hist2csv.py`, per-day publish | `utils/hist2csv.py`, `apps/SMM.py` | A CSV of stored days off device |
| 7 | Optional: export on request. Needs the subscribe path from `spec-ota-config.md` | `apps/SMM.py`, `history.py` | A requested date or range is published |

Increment 1 is shared with `spec-ota-config.md`.

## 12. Tests

Tests are written before the code they cover. They run under CPython with the standard `unittest` module through `make test`, with no added test dependency. The harness, stand-ins and baseline workflow are defined in `spec-testing.md`.

`history.py` needs no stand-in modules, because the fetch function and clock are passed in. The driver is tested as it is, with a few lines of stand-in for `machine.UART` that replays recorded lines, so the real `wait_for_data()` and `drain()` paths are exercised.

| Subject | Curated inputs | Positive cases | Negative cases |
|---|---|---|---|
| `BP35A1.py` parsing | The `E2` frame in `E2.20260814`, notification and `EA` frames from `smm.log.20260815`, with addresses replaced | Baseline of decoded values for each frame. A notification arriving between request and response reaches `on_reading` and the response is still returned | Wrong EPC, error ESV, truncated frame, timeout |
| `monthly_power()` | Recorded frames | Same result with a baseline as through the existing path | No baseline falls back to the existing path |
| `history.py` store | A scripted meter holding 100 days of counters | Baseline month file bytes. A restart makes zero requests for stored dates. A day with gaps is stored once and not requested again | Corrupted CRC, torn record. Free space below the reserve: writing stops, backfill is suspended, and a wanted date is still fetched and held in RAM |
| `history.py` scheduler | The same scripted meter and a scripted clock | Baseline request sequence for a full backfill: wanted date first, then oldest first, at the configured interval | Start inside the guard, start within 150 s before it, date change during a transaction, timeout backoff |
| `history.py` validation | Day sets with one defect each | A clean set is accepted | Echoed offset differs, decreasing values, a day shifted by one, conflict with a held confirmed copy |
| Provisional slots | Recorded notifications for two days | Returned only when asked for, replaced on confirmation with the match counted | Timestamp off the half hour ignored, never present in a written record, a mismatch does not reject the fetch, dropped after yesterday |
| `utils/hist2csv.py` | The baseline month file | Baseline CSV | Truncated file, bad CRC |
| Export on request (increment 7) | A populated store | A date and a range are published one day per step | A date not on flash is answered as missing, a malformed request is ignored, a new request replaces one in progress |

On device, by hand: record request counts per EPC for 24 hours before and after increment 4, and compare the monthly energy figure across a restart and across a meter reading day.

## 13. Alternative considered: history 2 (`EC`/`ED`)

The meter's property map lists `ED` and `EC`, which address history by absolute date and time and return the timestamp in the response. That removes the offset ambiguity at the protocol level. It returns at most 12 slots per read, so a day costs four transactions where `E2` costs one. This spec uses `E2` with the guard and validation in section 8.

## 14. Technical debt and deferred items

### 14.1 Debt introduced or left in place by this spec

- **The existing `E5` and `E2` path stays as the fallback** when the cache has no baseline. That path has the midnight ambiguity noted in the code's own TODO, and on a meter reading day it can run inside the guard window until the cache has fetched today.
- **A failed radio send used to cost a 60 s wait.** The radio module reports a send that was not delivered (`EVENT 21` with status `01`), and `wait_for_data()` ignored it. In the 2026-12-22 log all 106 timeouts followed such an event, which blocked the loop for 106 of 261 minutes. Fixed on 2026-12-22: `wait_for_data()` now raises when it reads that event, after reading the command's closing `OK` (added on 2026-12-28, see `spec-testing.md`, section 8.1). Confirmed on the device on 2026-12-23: no timeouts in 139 minutes of monitoring. A request that is delivered and never answered still waits the full 60 s, which the logs show to be rare.
- **The reset threshold is reached sooner in a radio outage.** `max_retries = 30` in `apps/SMM.py` counts consecutive failures. With failures now taking about a second each, 30 in a row take about 5 minutes where they used to take about 30.
- **The reading day logic stays in the radio driver**, and the driver now also calls an app-supplied callback. Both are kept on purpose under rule 9.
- **Two parsing styles in the driver.** Responses keep their fixed-offset parsing, and notifications use the new helper that walks properties.
- **A gap in yesterday's data is never retried.** This rests on the assumption in section 4 that the meter's history for a day is complete by the time the device asks for it just after midnight. If that proved wrong for this meter, the remedy would be one further fetch of a day that came back with gaps.
- **Month files are not self-describing.** They hold raw counters with no coefficient or unit, by rule 8.
- **Counter wrap is not handled.** A wrap at the meter's effective digit count (EPC `D7`) would fail the non-decreasing check. At roughly 4,000 kWh a year this is decades away for this meter.
- **The loop glue in `apps/SMM.py` is not covered by automated tests.**

### 14.2 Deferred, to decide later

| Item | Note |
|---|---|
| Fixed-size memory as a tested rule | The design holds only fixed-size state (two day records per direction, a 100-entry table, bounded queues). Making that an explicit, tested rule is deferred |
| Uptime and free heap as diagnostic sensors | Would show whether the cache changes memory behaviour over a long uptime. Listed in `spec-ota-config.md` as well |
| Meter clock check | Read the meter's date and time (EPC `98`, `97`) at boot and suspend history fetches if they disagree with the device clock by more than a minute |
| Confirmed reverse history (`E4`) | `EB` observations are held as provisional only. Confirmed reverse data needs one more read per transaction and a parallel set of files |
| Eviction | When flash runs short the store stops writing. It does not delete old months on its own |
| Loop scheduling | The existing blocks use `t % N == 0`, which skips a cycle when a blocking read spans the matching second (488 monthly cycles ran where 858 were scheduled) |
| Reading day logic in its own module | Would let the monthly calculation leave the driver |

## 15. Open questions

1. **Free flash and filesystem type.** `os.statvfs('/flash')` on the device decides whether the 64 KB reserve and unlimited retention are reasonable.
2. **Backfill pace.** 120 s is half the current request rate for this block. It can be slower if the meter is known to throttle.
3. **How provisional values are held.** The spec keeps them in a separate fixed-size list (section 5). Whether that is cleaner than holding them alongside the confirmed slots is undecided, and is to be revisited when increment 5 starts.

## 16. Changes by file

| File | Change |
|---|---|
| `history.py` (new) | Store, cache, provisional slots, scheduler, guard, validation, status. No project imports. |
| `BP35A1.py` | `E2` branch returns all slots. New `history_power(day)`. Optional `baseline` argument on `monthly_power()`. Optional `on_reading` callback at the existing discard points and the `EA` branch, with one helper for the notification frame. |
| `apps/SMM.py` | Build `History`, set the callback, call `h.step()`, pass the baseline to `monthly_power()`, publish status and stored days. |
| `utils/hist2csv.py` (new) | Decode month files to CSV. |
| `tests/` | Section 12. |
| `README.md` | Describe the cache, the store and the export. |
| `mqtt.py`, `charge.py`, `chargedb.py` | No change. |

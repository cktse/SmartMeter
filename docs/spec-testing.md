# Spec: test harness

Status: draft 2, 2026-12-22

## 1. Purpose

The project has no automated tests. Every change so far has been checked by running on the device and reading the log. This spec defines a small harness that runs the existing device code on a development machine, records its current behaviour as baselines, and gives a repeatable way to compare device runs before and after a change.

It is built before any change to device code, so that the first change (failing fast on an undelivered send) starts from a known baseline.

## 2. Principles

- **No change to device code.** The harness makes the existing files runnable as they are. It was confirmed on 2026-12-22 that the unchanged `BP35A1.py` and `chargedb.py` run under desktop Python with about 25 lines of stand-in code.
- **No new dependency.** Standard `unittest`, standard library only, run by `make test`. Needs Python 3.10 or later on the development machine.
- **Baselines from curated inputs.** Each test feeds curated, representative inputs through the code and compares the result with a reviewed, committed baseline. Positive and negative cases are both recorded.
- **Record current behaviour first, including known defects.** A defect is captured as it behaves today. The change that fixes it then alters exactly that baseline, and the diff shows the effect.
- **Small.** A harness, not a simulator. Section 9 lists what is deliberately not built.

## 3. Scope

| Covered | How |
|---|---|
| `BP35A1.py`: frame parsing, request and reply sequencing, the join sequence, the reading day functions | Stand-in UART replaying recorded lines |
| `chargedb.py`, `charge.py`: charge calculation | Direct calls with curated data files |
| `utils/loganalyze.py` (new, section 7) | A curated log excerpt |
| New modules from the other specs (`history.py`, `configsync.py`) and changed scrapers | Added with those increments, using the same harness |

Functions defined at module level in `apps/SMM.py` can be tested: the app's start-up code sits under `if __name__ == '__main__'`, so the tests can import the module without running it. `load_collect_date()` is tested this way.

Not covered: the main loop in `apps/SMM.py`, its display, Wi-Fi and MQTT glue, `mqtt.py`, `ntptime.py`, and anything that needs the real radio or meter. There is no automated test for these. They are checked by hand:

1. Run the change on the device and capture the console log, as today.
2. Run the log analyser (section 7) on that log and on the log from before the change.
3. Compare the two reports.

The analyser only turns a log into numbers. It has no pass or fail, and it sees only what the app logs: how often each loop block ran, what was published, and which errors and warnings occurred. It cannot see the display, whether Home Assistant received a message, or anything the app does not log.

## 4. Layout

```
tests/
  run.py              runner: python3 tests/run.py [--update]
  baseline.py         compare a result with tests/baseline/<name>.json, or rewrite it in update mode
  shim/               stand-ins for device-only modules
    utime.py
    machine.py
    ujson.py
    M5.py
    network.py
  data/               curated inputs
  baseline/           expected outputs, one JSON file per test subject
  test_charge.py
  test_reading_day.py
  test_driver.py
  test_loganalyze.py
```

- `make test` runs `python3 -B tests/run.py`. `make baseline` runs it with `--update`, and the resulting change to `tests/baseline/` is reviewed as a normal diff before it is committed.
- Baselines are JSON, indented with sorted keys, so that diffs are readable.
- The runner adds the repository root and `tests/shim/` to the **end** of the import path. The root contains a MicroPython-only `logging.py`, and placing the root last makes the tests use the standard `logging` module, which offers the same calls the code uses.

## 5. Stand-ins

### 5.1 `utime`

A clock the test controls. `time()` and `localtime()` return a value the test sets. `sleep()` and `sleep_ms()` advance that value and return immediately. A test that involves a 60 s timeout therefore runs in milliseconds.

### 5.2 `machine.UART`

A scripted exchange. The test supplies a list of steps, and each step names what the driver is expected to write and the lines the radio module returns in response.

- Lines are released into the receive buffer only when the matching write happens. The driver empties the buffer (`drain()`) before each request, so lines queued in advance would be thrown away.
- A write that does not match the next step fails the test. This checks the bytes the driver sends as well as how it handles what comes back.
- When the buffer is empty, each `any()` call advances the clock by one second. That is how a timeout elapses.
- Lines are returned as a `bytes` subclass whose `startswith()` accepts a `str`. The driver relies on this MicroPython behaviour, and desktop Python rejects it.

`machine.reset()` raises an exception the test can catch.

### 5.3 `ujson`

Re-exports the standard `json` module.

### 5.4 `M5` and `network`

Empty modules. They exist only so that `apps/SMM.py` can be imported. The app's display and Wi-Fi code is not exercised.

## 6. Curated inputs and first test set

### 6.1 Inputs

| File | Content | Source |
|---|---|---|
| `tests/data/frames.json` | 23 recorded reply frames: one per meter property, and one reply to a read of two properties (`E7E8`) | Extracted once from the `xl` table in `utils/protocol_spec.py`. The tests read only this file and have no dependency on the script |
| `tests/data/exchanges.json` | Recorded reply lines the frame table lacks (`E1`, the `E5` write, a history reply and a half-hourly reading that belong together, a notification), and the whole join conversation from `SKRESET` to the fourth property read | Clean lines from `smm.log.20261222` |
| `tests/data/*.json` | Frozen copies of the tariff and adjustment files for every plan in `charge.py` | `utils/*.json` as of 2026-12-15 |
| `tests/data/log_excerpt.txt` | 412 log lines for the analyser test: boot and join, the first polling cycles, a failed send with its timeout, notifications, capture damage, a failed NTP re-sync, and the end of the log | `smm.log.20261222`, sanitised |

Rules for curating:

- **Device logs are never committed.** They contain the Route B ID and password at start-up. `smm.log*` and `__pycache__/` are added to `.gitignore`.
- **Start-up lines enter a curated file only in sanitised form.** The log excerpt keeps them so that the analyser's boot and join detection is tested, with the ID, password, MQTT user and client ID replaced. The excerpt was checked to contain neither credential.
- **Sanitise the join conversation.** The commands that carry the Route B ID and password are cut to their prefix, the `PairID` line (derived from the ID) is zeroed, and the authentication payloads are zeroed. The driver reads none of these. The extract was checked to contain neither credential.
- **Take frames from clean lines only.** The console capture damages some lines. The analyser finds 23 damaged reply lines and 38 unrecognisable lines in the 2026-12-22 log, and they are not limited to the long history replies.
- **The tariff copies are frozen on purpose.** They are test inputs, not live data, so a refresh of `utils/` does not move the baselines.

### 6.2 Charge calculation (`test_charge.py`)

| Case | Kind | Expected today |
|---|---|---|
| Grid of plan, amperage (30, 40, 60), usage (0, 120, 121, 300, 301, 633 kWh) and month (2026-01, 2026-05, 2026-12) | Positive | Baseline table of charges |
| 315.5 kWh at 60 A in 2026-12 on `tepco` | Positive | 12,974, the figure the device published on 2026-12-22 |
| Month missing its fuel adjustment (2027-02) | Negative | Charge computed with an adjustment of 0, no error. Known defect |
| Month absent from the adjustments file (2030-01) | Negative | Charge computed with no fuel adjustment and no renewable levy, no error. Known defect |
| Usage inside each price band (0, 100, 120, 200, 300 and 400 kWh at 60 A) | Positive | Each band priced at its own rate. Until 2026-12-22 `calc_charge()` under-stated every usage below the top band's threshold (333 yen at 0 kWh, below the 2,352 yen base rate). The first baseline exposed it, and it was fixed in `chargedb.py` the same day |
| Clock moves from December to January between two calls with no `month` argument | Negative | Second call still uses December rates. Known defect |
| Amperage not in the plan | Negative | `KeyError` |
| Data file missing | Negative | `OSError` |
| Usage passed as a list | Negative | `TypeError`. Known defect: `sum(list)` in `calc_charge()` |

The `charge.py` wrappers open their files by bare name, so these tests run with `tests/data/` as the working directory.

### 6.3 Reading day functions (`test_reading_day.py`)

| Case | Kind | Expected today |
|---|---|---|
| `days_after_collect()` and `last_collect_day()` for every day from 2026-11-25 to 2027-02-10, with the current 13-element list | Positive | Baseline table. It includes 2026-12-22, where the device gave 19 days and 2026-12-03 |
| A January date before the reading day | Positive | Previous December, previous year |
| Scalar reading day expanded to 13 entries | Positive | Baseline table |

### 6.4 Driver (`test_driver.py`)

Each test builds a fresh driver, so the first request carries the transaction ID the recorded frames use.

| Case | Kind | Expected today |
|---|---|---|
| One recorded reply for each property the driver parses (`D3`, `E1`, `E2`, `E5`, `E7`, `E8`, `EA`, `8A`, `8D`) | Positive | Baseline of returned values |
| `monthly_power()`: `E5` write, `E2` read, `EA` read | Positive | Baseline tuple, and the three requests written in order |
| Join sequence replayed from the log, including the `EVENT 21 … 02` that follows `SKJOIN` | Positive | `open()` returns the channel, PAN ID, address and signal quality |
| Notification arrives before the reply | Positive | Notification discarded, reply returned |
| Frame for a different property arrives before the reply | Positive | Discarded with a warning, reply returned |
| Property the driver does not parse (`E0`, `D7`, `97`, `98`) | Negative | Warning, raw frame returned |
| Error response from the meter (service code `52`) | Negative | Exception naming the service code and property |
| Frame from the node profile, not the meter object (`D5`) | Negative | Ignored |
| Send reported as failed (`EVENT 21 … 01`), for a read and for a write | Negative | Exception naming the failed send, raised at once. Until 2026-12-22 the driver waited the full 60 s here, and this row was the baseline the fix altered |
| Failed send followed by a notification | Negative | Same exception. The notification does not rescue the request |
| Notification between the failed-send event and the command's closing `OK` | Negative | Same exception, and nothing is left in the receive buffer |
| Failed send with no closing `OK` | Negative | Falls back to the 60 s timeout. Not seen in 575 failed sends across four logs |
| Join succeeds, then the first property read is not delivered (as on 2026-12-23) | Negative | `open()` retries with a valid `SKLL64` and `SKJOIN` and completes without a timeout |
| `EVENT 21 … 02` after a request | Positive | Not treated as a failure. Only status `01` is |
| No reply at all | Negative | Exception after 60 simulated seconds |
| Notification carrying `EA` arrives during an `EA` read | Positive | Not taken for the reply |
| Reply carries a different transaction ID | Negative | Warning, value still returned. Current behaviour, and the reason an immediate retry is not safe yet |
| Request after a failed send, and after a timeout | Positive | Succeeds. Lines left unread by the failure are drained first |

## 7. Log analyser

`utils/loganalyze.py` turns a device log into a report, so that two runs can be compared with numbers. It replaces the ad hoc analysis done on the 2026-08-15 and 2026-12-22 logs.

```
python3 utils/loganalyze.py LOG [--fast 10] [--slow 60] [--timeout 60] [--fast-epc E8] [--slow-epc E5] [--json]
```

Report contents:

- Time span of the run and the number of connect sequences.
- Requests by property: count, sends reported as delivered and as failed, replies, timeouts, and "unclear" (neither a clean reply nor a timeout in the log, usually because the capture damaged the reply line).
- `EVENT 21` status counts, separated into those inside a join and those for requests.
- A table of event sequences per request (for example "sent, reply received" or "send failed, timeout").
- Polling cycles run against cycles scheduled, for the fast and slow blocks, computed from the span and the `--fast` and `--slow` intervals. A cycle is counted by the request that starts its block, set by `--fast-epc` and `--slow-epc`.
- Time spent waiting in timeouts, as minutes and as a share of the run.
- Notifications seen, and distinct history payloads.
- App activity as logged: publishes per entity, Wi-Fi status changes, MQTT reconnects, NTP re-sync failures.
- Errors and warnings, grouped.
- Lines it could not parse, counted and not guessed at.

How it relates to `utils/protocol_spec.py`: that script decodes the fields of one frame. The analyser summarises a whole run and reads only the property code, service code and send status from each frame. It does not decode values, so the overlap is limited to splitting an `ERXUDP` line.

Use:

- The report on `smm.log.20261222` is the "before" for the fail-fast change. The same report on the next device run is the "after". These reports are evidence attached to a change, not committed baselines, because the logs they come from are not committed.
- `test_loganalyze.py` runs the analyser on `tests/data/log_excerpt.txt` and compares the report with a baseline. Negative cases: an empty log, text that is not a device log, and a missing file.

Baseline figures for the fail-fast change, from `smm.log.20261222` (261 minutes): 106 timeouts, all after a failed send, 106 minutes waited (40% of the run), 907 fast cycles of 1,570 scheduled, 149 slow cycles of 262 scheduled.

## 8. Increments

| # | Increment | Touches | Done when |
|---|---|---|---|
| T1 | Runner, baseline helper, stand-ins, charge and reading day tests | `tests/`, `Makefile`, `.gitignore` | `make test` passes against unchanged code. Done 2026-12-22: 15 tests, 5 baselines |
| T2 | Driver tests | `tests/` | The failed-send baseline shows the 60 s wait. Done 2026-12-22: 13 driver tests, 4 baselines, 28 tests in total |
| T3 | Log analyser and its test | `utils/loganalyze.py`, `tests/` | The report on `smm.log.20261222` reproduces the figures found by hand: 106 timeouts, all after a failed send, 149 slow cycles. Done 2026-12-22: 8 analyser tests, 1 baseline, 36 tests in total |

T1 to T3 are increment 1 of both `spec-ota-config.md` and `spec-history-cache.md`. The first change to device code follows T3.

### 8.1 First device change: fail fast on a failed send

Done in `BP35A1.py` on 2026-12-22, tests first: three tests were changed to expect the new behaviour, failed against the old driver, and pass with the fix (40 tests in total). No baseline file changed.

Result on the device (`smm.log.20261223`, 139 minutes): no timeouts during monitoring, 91 failed sends (4.5% of requests), 818 fast cycles of 840 scheduled and 139 slow cycles of 140.

The same log showed a side effect at start-up. The fix raised as soon as it read the failed-send event and left the command's closing `OK` unread. During monitoring the next request drains it. Inside `open()` the retry does not drain, so `skLL64()` took `OK` for the meter's address, the driver sent `SKJOIN OK`, the module answered `FAIL ER06`, and the join waited 60 s before the next retry succeeded. Corrected on 2026-12-28: the driver reads the closing `OK` before raising. The start-up sequence from that log is now a test, which failed against the first version of the fix (43 tests in total).

What the events mean, from the ROHM command reference (version 1.3.0, pages 20 and 58 to 59): `OK` is the reply to the `SKSENDTO` command and says nothing about delivery. `EVENT 21` reports the transmission: `00` sent and acknowledged, `01` failed (channel busy, transmit-time limit, or no acknowledgement), `02` address resolution performed first and the data resent automatically.

Figures expected before the device run, for reference:

| Measure | Before (2026-12-22) | Expected after |
|---|---|---|
| Timeouts | 106 in 261 min | Close to none |
| "send failed" errors | 0, hidden behind the timeouts | About 4.7% of requests |
| Time spent waiting | 40% of the run | Close to none |
| Fast cycles run | 907 of 1,570 scheduled | Close to all |
| Slow cycles run | 149 of 262 scheduled | Close to all |

A failed send is not always an undelivered request. Status `01` also covers a missing acknowledgement, and in that case the meter did receive the request and answers it. Seen on 2026-12-29: 4 of the 536 failed sends in that day's logs were followed by the meter's reply to the abandoned request (for example an `EA` read at 12:29). The driver had already raised, and the late reply was removed by `drain()` before the next request, so nothing was misread. The cost is one skipped cycle in a case where waiting would have produced a value. At under 1% of failed sends this is accepted.

### 8.2 Display mode written only when needed

The driver's `skInit()` used to send `WOPT 01` at every start, although the module already reported the right mode. The module's manual (section 4.34, page 48) says each `WOPT` is written to its internal flash, which is limited to 10,000 writes, and asks for it to be done once at set-up. Every device start used one, including the intentional restart after a failed ping.

Changed on 2026-12-29, tests first: `skInit()` reads the mode with `ROPT` and sends `WOPT 01` only if the answer is not `OK 01`. The idea comes from `BP35A1-newer.py`. Four tests cover a module already in the right mode, one in binary mode, and failures of either command. The join replay no longer contains the write.

Confirmed on the device on 2026-12-29 (`smm.log.20261229-04`): the start-up shows `> ROPT`, `< OK 01`, then `skInit: Succeed` with no `WOPT`.

### 8.3 Power and currents in one request

Added on 2026-12-29, tests first. The app's 10 s block calls `instantaneous()`, one request where it made two. Confirmed on the device the same day (`smm.log.20261229-07`): the meter answers the two-property read with service `72` and both properties in request order, for example `...7202E70400000D44E80400B40078`, which the driver returned as 3,396 W, 18.0 A and 12.0 A.

- `read_property()` takes one or more property codes and sends them in a single read. A call with one code sends the same bytes as before.
- `instantaneous()` reads `E7` and `E8` together and returns `(time, power, R current, T current)`.
- The reply is read property by property, using the count and each property's own length. The same code serves a reply with `E7` alone, `E8` alone, or both, so the sign handling exists once.

The idea comes from `BP35A1-newer.py`, which recognises the reply by its total length and reads the values at fixed positions from the end. What is handled here and not there:

| Case | Behaviour |
|---|---|
| The meter answers only one of the two (service `52`) | The existing check raises at once. The good value in that reply is not used |
| A successful reply with one property only | `instantaneous()` raises `Meter answered only part of E7+E8.` |
| A truncated reply, or a property that was not asked for | Raises with the frame content |
| Reverse power, negative current, a phase without a value (`7FFE`) | Signed values, and 0 for the phase without a value |
| A stale single reply ahead of the combined one, a failed send | Skipped, and fail fast, as for any other read |

The tests use the meter's reply as recorded on 2026-12-29 (`E7E8` in `tests/data/frames.json`: 3,396 W, 18.0 A, 12.0 A). The cases the recording does not cover are derived from it by replacing a property or the service code. The first version of these tests used a reply put together from the recorded `E7` and `E8` replies.

`utils/loganalyze.py` recognises a request line with two property codes (`read_property: ('E7', 'E8')`) and counts it under the first. Logs from this version on need `--fast-epc E7 --slow-epc EA`, because the fast block now starts with `E7` and the slow block with `EA`. The defaults (`E8`, `E5`) still describe the logs from before these changes.

The single-property methods `instantaneous_amperage()` and `instantaneous_power()` are still in the driver.

`utils/protocol_spec.py` was changed the same day to decode every property in a frame, where it decoded only the first. It holds the same recorded reply under the key `E7E8`, and it now also decodes the half-hourly notification, which carries `EA` and `EB`. Its output for the 22 single-property frames is byte for byte what it was before. It has no automated tests.

## 9. Not built

- **A simulator of the radio module's command set.** Scripted exchanges from real logs cover the driver paths with far less code.
- **A simulator for the app loop** (`M5`, Wi-Fi, MQTT, display).
- **A fake meter.** The history cache needs one: a small class with the driver's history method and a counter that advances with the test clock, to cover a 99-day backfill, midnight, and a reading day rollover. It is built with that increment, not now.

## 10. Limits, technical debt and deferred items

### 10.1 Limits of what a passing test means

- **Float width.** The device computes with 32-bit floats and the desktop with 64-bit. Charges are integers and the one figure compared so far matches, but a baseline could differ from the device by a yen at a rounding edge. On-device confirmation stays part of each increment.
- **The stand-ins imitate MicroPython's leniency.** Code that only works on desktop Python would still pass.
- **The app loop is untested.** A change to `apps/SMM.py` is checked on the device with the log analyser.

### 10.2 Debt and deferred items

| Item | Note |
|---|---|
| The hourly ping has one attempt | `skPing()` sends one `SKPING` and waits 60 s for `EPONG`. No answer raises, and the app resets the device to force a rejoin, which is intended. On 2026-12-29 two of nine pings (22:00 and 00:00) got no answer although a read had succeeded two seconds earlier, so a lost ping or pong is the likely cause. Each cost about two minutes without readings. A third ping, at 01:00 on 2026-12-30, failed for a real reason: 19 sends in a row had failed since 00:57, and after the restart it took five scans to find the meter again, with readings back at 01:04. Over the 22-hour run 23 of 26 pings were answered. A second attempt before giving up would tell a lost packet from a lost session |
| Reset threshold after the fail-fast change | `max_retries = 30` in `apps/SMM.py` counts consecutive failures. A failed send now takes about a second, so 30 in a row take about 5 minutes in a radio outage, where they used to take about 30 |
| `skLL64()` accepts any line as the address | It takes the first non-empty line it reads, which is how a stray `OK` became the meter's address on 2026-12-23. The cause is removed at the source, so the function is left as it is |
| `utils/protocol_spec.py` history branch | Decodes from the whole frame where it should use the property data, so the day offset and the 48 values it prints are wrong |
| `utils/protocol_spec.py` other defects | Running it with no argument raises `IndexError`. Fixed on 2026-12-29, when the script was changed to decode every property in a frame: the `pdc == 0` test compared a string with a number and never fired |
| `utils/protocol_spec.py` as a module | It runs at import time, so nothing can import it. Making it importable would let the analyser and tests share its decoding |
| Two copies of the recorded frames | `tests/data/frames.json` is a one-time extract of the table in `utils/protocol_spec.py`. The two are not kept in step, by choice: a hidden dependency from the tests on that script was judged worse than a small frozen copy |
| Frame decoding in three places | The driver, `protocol_spec.py`, and (minimally) the analyser each split an `ERXUDP` line |
| Running the tests under MicroPython on the development machine | Would catch MicroPython-only differences. Needs a tool installed |
| Running `make test` on each push | No continuous integration is set up |
| Timestamps on log lines | The device log has none, so the analyser can only time requests whose replies carry one |
| `logging.py`, `boot.py`, `main.py` | Present in the working directory and untracked in git, although the README lists `logging.py` as part of the repository |
| `BP35A1-ckpwd.py` | An untracked copy of the driver containing credentials. Not covered by the proposed `.gitignore` entries |

## 11. Changes by file

| File | Change |
|---|---|
| `tests/` (new) | Section 4. |
| `utils/loganalyze.py` (new) | Section 7. |
| `Makefile` | `test` and `baseline` targets. |
| `.gitignore` | `smm.log*`, `__pycache__/`. |
| Device code and `utils/protocol_spec.py` | No change. |

## 12. Decisions

1. **Test inputs are frozen copies under `tests/data/`.** This applies to the tariff files and to the recorded frames. Tests depend on nothing outside `tests/` except the code under test, so a data refresh or an edit to a utility script cannot move a baseline.
2. **The recorded frames are extracted once** from `utils/protocol_spec.py` into `tests/data/frames.json`. Reading them from the script at test time was considered and rejected as a non-obvious dependency.

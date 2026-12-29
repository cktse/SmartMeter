# Spec: OTA config push over MQTT

Status: draft 5 for review, 2026-12-29. Revised after the history cache work. The apply logic is simpler (verify before replacing, one function, no queue), accepted files are named exactly, the status is reduced, the billing month is specified, and the parts already built are marked done.

## 1. Purpose

Tariff and calendar data go stale on a known schedule: the fuel cost adjustment monthly, the renewable levy every May, the meter reading day calendar every fiscal year. Today a refresh needs a USB cable and `make push`. This spec defines how the Home Assistant Green refreshes the data files and pushes them to the device over the existing MQTT broker, and how the device applies them without a reboot.

## 2. Constraints

- The device has no internet dependency. It only talks to hosts on the LAN.
- Scraping runs on the Home Assistant Green, which has internet access. The device never fetches from the utility web sites.
- No new runtime dependencies on the device. `umqtt.simple` is already bundled with the firmware.
- A broker or Wi-Fi outage must leave the device working as a local display with the data it already has.
- Applying config must not require a reboot.
- **The config path must never get in the way of normal operation.** An error while receiving or applying a file is logged and ignored. The display and the real-time publishing carry on.
- **Keep the existing code structure.** New behaviour is added at the existing call sites or in a new module. Working code is not moved or rewritten for tidiness. Refactors and hardening ideas that the feature does not need are listed in section 13 and decided later.
- **Simple code, little state.** One function applies one file. Nothing is queued.
- **Deliver in small increments** (section 11), each of which can be pushed to the device and observed on its own.

## 3. Scope

In scope:

- Delivery of JSON data files (tariff plan, adjustments, calendar) from Home Assistant to the device.
- Checked replacement of a file on the running device, and pick-up of the new data.
- Month and year rollover on a long-running device, which is the same problem seen from the device side.
- A status topic showing what the device holds.
- The refresh and publish step on the Home Assistant Green.

Out of scope:

- OTA of Python code. See section 14.
- `SmartMeter.json`. It holds the Route B credential and the broker password and must never be published to a topic.
- Changes to how the scrapers extract data.
- A warning when the data on the device does not cover the month in use. See section 13.2.

## 4. Architecture

```
Home Assistant Green (has internet, hosts the broker)                     device
automation -> shell_command -> scrapers -> /config/smartmeter/<name>
           -> mqtt.publish, retained    -> <config_prefix>/<name>   --subscribe-->  verify -> replace on flash -> reload
                                           echonet/<device_id>/config/status   <--publish, retained--
```

The scrapers run on the Home Assistant Green as ordinary Python scripts, started by the built-in `shell_command` integration. Home Assistant's own `mqtt.publish` action does the publish, so there is no MQTT client and no broker credential outside Home Assistant.

The files on flash are what the device uses at boot. A device that never reaches a broker behaves exactly as it does today.

**The broker wins.** Once a file has been published, the device takes whatever the broker retains for it, on every connect. A newer file put on the device over USB is replaced by the broker's copy at the next connect. After this feature is in use, data files are changed by publishing them, not by `make push`.

## 5. Topics and payload

| Topic | Direction | Retained | Payload |
|---|---|---|---|
| `<config_prefix>/<name>` | Home Assistant to device | yes | The file contents, JSON, UTF-8, unmodified |
| `echonet/<device_id>/config/status` | device to Home Assistant | yes | Status JSON, section 9 |

- `<config_prefix>` defaults to `echonet/config` and is set by an optional `mqtt.config_prefix` key in `SmartMeter.json`.
- `<name>` is the file name, the same one the scraper writes and the device stores.
- The config topic is shared, not scoped to a device ID. The device ID is derived from the meter serial, and the automation should not need to know it in order to publish.
- The payload is the raw file with no envelope and no version field. The retained message is the current version by definition.

Delivery relies on retention. The broker replays the retained message for each file on every subscribe, so the device converges on the latest published version after any boot, reconnect or outage, and the device does not need to be online when the automation publishes. QoS 0 is sufficient on the device side for this reason.

## 6. Device behaviour

### 6.1 Accepted files

The device accepts an update only for a file it is using: the files the charge calculator has loaded, and the calendar file. For the TEPCO plan that is `nencho_saiene.json`, `tepco_b.json` and `calendar.json`. A message for any other name is ignored and logged at DEBUG.

- The names are compared exactly. `SmartMeter.json` is never among them, so there is no exclusion rule to get wrong. Draft 4 accepted any `.json` already on flash except `SmartMeter.json`, which a differently cased name could have passed on a filesystem that ignores case.
- The charge files come from the calculator itself (`charge._db.json_files`), which holds them after its first use. The app makes one charge call before the loop starts, so the names are known before the first subscribe. That call also shows at start-up whether the tariff files on flash are usable.
- The automation can publish every plan it scrapes. A device stores only the ones it uses.
- A file for a plan the device does not use yet is installed once over USB, together with the change of `charge_func` in `SmartMeter.json`.

### 6.2 Receive path

All of this is added to the existing MQTT handling in `apps/SMM.py`:

1. `set_callback()` is installed when the client is created.
2. After every successful `connect()` in `publish_MQTT()`, the device subscribes to `<config_prefix>/+`, then runs discovery as today.
3. The main loop calls `check_msg()` once per iteration while connected, under the same `OSError` handling that flags the connection as down.
4. The callback handles one message: it takes the name from the topic, ignores it if it is not accepted, calls `apply()` (section 6.3), reloads if a file was replaced (section 7), and records the result for the status. Its whole body is guarded, so an error is logged and goes no further.
5. After `check_msg()` returns, the loop publishes the status if the callback handled an accepted file (section 9).

The callback does not publish and does not read from the socket. `umqtt.simple` delivers retained messages from inside `subscribe()`, while it waits for the acknowledgement, so the callback can run in the middle of that exchange. Writing a file is safe there. The status is published from the loop for that reason.

One payload is held in memory at a time. Meter reads can block the loop for several seconds. Inbound messages wait in the socket buffer during that time, which is acceptable for data that changes monthly.

### 6.3 Apply (`configsync.py`)

A new module with one function and no imports from the rest of the project:

```python
result = apply(name, payload, verify, dir='/flash', limit=8192)
# 'unchanged', 'ok', or 'rejected: <why>'
```

`verify(name, path)` is given by the app. It raises if the file at `path` cannot be used (section 7). In order:

1. Reject if the payload is empty or larger than `limit`. An empty payload is what a broker sends when a retained message is cleared, so deleting a file by MQTT is not supported.
2. Compare the payload with the bytes on flash. If they are identical, return `unchanged`. This is what prevents a flash write on every reconnect.
3. Parse as JSON. Reject if it does not parse to an object.
4. Write the payload to `<name>.new`.
5. Call `verify(name, '<name>.new')`.
6. Rename `<name>.new` to `<name>` and return `ok`.

If the write, the check or the rename fails, `<name>.new` is removed and the result is `rejected` with the reason. The file in use is untouched in every such case.

The candidate is checked before it replaces anything, so there is no backup copy, no rollback and nothing to repair at boot. Draft 4 replaced the file first and restored a `.bak` copy if the consumer could not use it.

This depends on the firmware renaming over an existing file in one step (open question 2). If it cannot, the rename fails, the file in use stays, and the status shows the error, so the first apply on the device answers the question without risk. A `<name>.new` left behind by a power loss is harmless: the next apply overwrites it.

### 6.4 Failure modes

| Event | Result |
|---|---|
| Broker or Wi-Fi down | Device keeps the files on flash. Retained messages are replayed on reconnect |
| Device offline when the automation publishes | Same as above |
| Malformed or truncated JSON | Rejected at step 3, the file on flash is untouched |
| Valid JSON the consumer cannot use | Rejected at step 5, the file on flash is untouched |
| Power loss during apply | The file on flash is either the old one or the new one. A leftover `.new` is overwritten later |
| File the device does not use | Ignored |
| Error anywhere in the callback | Logged, monitoring carries on |
| Oversized message | See section 13.1 |

## 7. Picking up new data on the running device

The code loads tariff data once and never again. A device that stays up across a month boundary keeps using the rates it resolved at its first charge calculation, even when the right data is already on flash. The changes below fix that with the existing interfaces.

### 7.1 Tariff data

- `charge.py` functions already accept a `month` argument, and `CalcCharge.load_charge_db()` already reloads when that argument changes. The app always passes nothing, so the month is resolved once. **Change:** `apps/SMM.py` passes the month whose rates apply on every call. No change to the caching logic.

```python
def billing_month(collect_date):
    (year, month, _) = last_collect_day(collect_date)
    return (year + month // 12, month % 12 + 1)    # one month after the last reading day

amount = charge_func(config['contract_amperage'], power_kwh, billing_month(config['collect_date']))
```

  `billing_month()` is a function of its own, next to `load_collect_date()`, so that the tests can call it.

- **The billing month is the month of the upcoming reading day.** A bill is named after the month in which the meter is read, and it uses that month's rates. The usage the device is counting now will be billed at the upcoming reading day. On a reading day itself, the upcoming one is next month's, because that day's reading has already closed the previous bill.

  | | Example from a real bill | Today, 2026-12-29 |
  |---|---|---|
  | Last reading day | 3 February 2026 | 3 December 2026 |
  | Upcoming reading day | 4 March 2026 | 5 January 2027 |
  | Usage counted | 3 February to 3 March | 3 December to 4 January |
  | Billing month | 2026-03 | 2027-01 |
  | Rates in `nencho_saiene.json` | `2026-03`: adjustment -12.09, levy 3.98, as printed on the bill | `2027-01` |

  The code today uses the calendar month, which is right only from the first of a month to that month's reading day. On 2026-12-29 it uses `2026-12`.
- With this rule the device needs a month's rates about a month earlier than it does today. On 2026-12-28 the file held the fuel adjustment up to `2027-02`, which covers the usage counted until the reading day in February. A month without a figure is charged with an adjustment of zero and no warning (section 13.2).
- **Add** `CalcCharge.invalidate()`, which clears the cached file list so the next call reloads. The app calls it after a tariff file has been replaced. Without it a new file would not be read until the month changes.
- `verify()` for a tariff file builds a throwaway `CalcCharge` on the calculator's file list, with the candidate in place of the file it replaces, and computes one charge for the contracted amperage and a fixed usage. An exception means the file is unusable. `chargedb.py` needs no change for this.

`charge.py`, its four wrappers and the `eval()` in `SMM.py` stay as they are.

### 7.2 Calendar (done)

Built in increment 3. `load_collect_date(year)` in `apps/SMM.py` builds the driver's 13-element list from `calendar.json`: index 1 to 12 are the reading days of that year, index 0 is December of the year before, and a month missing from the file takes the scalar `collect_date` from `SmartMeter.json`. It runs at boot and when the year changes, checked in the 60 s block, and the app assigns the new list to its own config and to the driver explicitly.

Added by this spec:

- After `calendar.json` has been replaced, the app runs the same assignment again.
- `verify()` for the calendar checks the structure in section 8.

## 8. Calendar format (done)

One rolling file keyed like the tariff data, built in increment 3:

```json
{
  "collect_base": 2,
  "collect_date": {"2026-12": 3, "2027-01": 5, "2027-02": 3, "2027-03": 4, "2027-04": 6},
  "last_updated": "2026-12-15 18:16:01+08:00"
}
```

- The scraper maps each fiscal year column to its real `YYYY-MM` key and merges into the existing file. It fetches the main page and one year back by default, because January to March of a calendar year are on the previous fiscal year's page.
- A run that finds nothing new writes the existing file back byte for byte, `last_updated` included, so a weekly refresh does not make the device rewrite its copy.
- Structure check, used by `verify()`: `collect_date` is an object, keys match `YYYY-MM`, values are integers from 1 to 28.

The per-year `calendar_<year>.json` files it replaced could not roll over: they were labelled by fiscal year and selected by calendar year.

## 9. Status

After the callback has handled an accepted file, `apps/SMM.py` publishes a retained status through the existing client. The replay of retained messages on every connect triggers it too, so the topic is refreshed after each connect.

```json
{
  "nencho_saiene.json": {"crc32": "9f3a11c2", "result": "unchanged"},
  "tepco_b.json": {"crc32": "0b77e4d0", "result": "ok"},
  "calendar.json": {"crc32": "51c0aa1e", "result": "rejected: collect_date missing"}
}
```

- `crc32` is computed from the bytes on flash when the status is built. It can be compared with the file on the Green.
- `result` is what `apply()` last returned for that file since the device started.
- This is a plain topic. It needs no change to `mqtt.py`. A Home Assistant entity for it is deferred (section 13.2).

Draft 4 also reported which data was missing for the month in use. That is a separate concern from delivery and is deferred (section 13.2).

## 10. Refresh and publish on the Home Assistant Green

Decided: the built-in `shell_command` integration runs the scrapers, and the `mqtt.publish` action publishes the result. Pyscript was considered and rejected. The scrapers block on `urllib` and rely on `HTMLParser` callbacks, neither of which runs as Pyscript code, so they would stay standalone scripts either way and Pyscript would only add a custom integration.

### 10.1 Scripts

The scrapers and `refresh.sh` are copied from `utils/` to `/config/smartmeter/` on the Green. They use the standard library only, so nothing is installed.

`refresh.sh` changes in three ways:

```
refresh.sh            # as today: refresh all three files
refresh.sh <name>     # refresh only that file, for example: refresh.sh calendar.json
```

- **An optional file name.** With a name it runs only the scraper that produces that file and exits with that scraper's result. The existing rule is unchanged: the previous file is rotated out only when the scraper exits cleanly. One file per call matters on the Green because `shell_command` kills a process after 60 s with no way to extend it. Each scraper gets its own 60 s, and one failing scraper does not block the others.
- **It changes to its own directory first.** The script uses relative paths and is run today from `utils/` by the Makefile. Started by Home Assistant it would run from Home Assistant's directory and find nothing.
- **The interpreter is `${PYTHON:-python3}`.** The script calls `python` today, which may not exist in the container.

### 10.2 Home Assistant configuration

The repository carries this as an example package file, `utils/smartmeter_package.example.yaml`, to be placed in `/config/packages/`:

```yaml
shell_command:
  smartmeter_refresh: "sh /config/smartmeter/refresh.sh {{ name }}"
  smartmeter_read: "cat /config/smartmeter/{{ name }}"

automation:
  - alias: SmartMeter config refresh
    triggers:
      - trigger: time
        at: "04:30:00"
    conditions:
      - condition: time
        weekday: [mon]
    actions:
      - repeat:
          for_each: [tepco_b.json, nencho_saiene.json, calendar.json]
          sequence:
            - action: shell_command.smartmeter_refresh
              data: {name: "{{ repeat.item }}"}
              response_variable: refresh
            - if: "{{ refresh.returncode == 0 }}"
              then:
                - action: shell_command.smartmeter_read
                  data: {name: "{{ repeat.item }}"}
                  response_variable: file
                - action: mqtt.publish
                  data:
                    topic: "echonet/config/{{ repeat.item }}"
                    payload: "{{ file.stdout }}"
                    retain: true
              else:
                - action: persistent_notification.create
                  data:
                    title: SmartMeter refresh failed
                    message: "{{ repeat.item }}: {{ refresh.stderr }}"
```

- The file list, the topic prefix and the schedule live in this one file. The prefix must match `mqtt.config_prefix` on the device.
- Templated shell commands allow no pipes or redirection, and only the text after the first space can come from a template. Both commands above stay within that.
- Publishing is unconditional after a successful scrape. Republishing unchanged content costs the device one byte comparison per file.
- A failed scrape raises a notification. The status topic (section 9) is the end-to-end check that data arrived.

### 10.3 To verify on the Green before building on this

1. **`python3` is on the path inside the `homeassistant` container.** The documentation only says that the available tools are those in the container image. A `shell_command` running `which python3` settles it.
2. **`refresh.sh` runs under the container's shell.** It is written for bash and uses `diff -c` to show what changed. The diff is informational and its failure does not stop the script, but the option may not exist there.
3. **JSON passes through the payload template unchanged.** The documentation says the payload must be a string and does not say what happens when a template renders text that looks like a dict. Publish one file and compare it with the device status `crc32`. If the text is altered, the fallback is the `file.read_file` action followed by `to_json`, which needs the directory in `allowlist_external_dirs`.
4. **Each scraper finishes well inside 60 s** when run from the Green.

### 10.4 Development machine

`make refresh`, `make` and `make push` work as they do today. To push a test payload during development, use the `mqtt.publish` action in Home Assistant's developer tools. Because the broker wins (section 4), a data file changed on the development machine has to be published to reach a device that has this feature.

## 11. Increments

Each step is pushed and observed before the next one starts, and each starts on an explicit go-ahead.

| # | Increment | Touches | Observable result | State |
|---|---|---|---|---|
| 1 | Test harness and baselines for current behaviour (`spec-testing.md`, T1 to T3) | `tests/`, `Makefile`, `utils/loganalyze.py` | `make test` passes against unchanged code | Done |
| 2 | Month rollover: pass the billing month to the charge function | `apps/SMM.py` | Monthly charge follows the month without a restart | Done 2026-12-29 and confirmed on the device: at 589.3 kWh the charge went from 23,946 yen (rates of 2026-12) to 23,551 yen (rates of 2027-01), the 0.67 yen per kWh between the two fuel adjustments. Still to see: the change to 2027-02 on 5 January without a restart |
| 3 | Rolling calendar: scraper output, list builder, year change | `utils/tepco_kenshinbi.py`, `utils/refresh.sh`, `apps/SMM.py`, `Makefile`, `README.md` | Correct reading days after 1 January | Done 2026-12-28. The device loads `calendar.json`. The year change on 1 January 2027 has not been seen yet |
| 4a | `configsync.apply()` and `CalcCharge.invalidate()`, not yet used | `configsync.py`, `chargedb.py`, `tests/` | `make test` | Done 2026-12-29, 13 tests. Not run under MicroPython yet |
| 4b | Receive path in the app: charge call before the loop, callback, subscribe, `check_msg()`, the two `verify` checks, reload, status topic | `apps/SMM.py`, `Makefile` | A file published from developer tools is applied and shown in the status | To do |
| 5 | Green: `refresh.sh` changes, package file, the checks in 10.3 | `utils/refresh.sh`, `utils/smartmeter_package.example.yaml` | Weekly refresh with no manual step | To do |

Increment 2 fixes a defect that exists today and does not depend on MQTT. Without it a device that is not restarted keeps the rates of the month in which it started.

## 12. Tests

Tests are written before the code they cover. The harness, layout, stand-ins and baseline workflow are defined in `spec-testing.md`.

Done with increments 1 and 3:

| Subject | Covered |
|---|---|
| `chargedb.py`, `charge.py` | Baseline table of charges for every plan over a grid of contract, usage and month. Month absent from the file, unknown contract amperage |
| `days_after_collect()`, `last_collect_day()` | Baseline table for every day across a year end |
| `load_collect_date()` | Baseline 13-element list per year, index 0 from the previous December. Missing months, missing or malformed file |
| `tepco_kenshinbi.py` | Baseline `calendar.json` from saved TEPCO pages, merge into an existing file. Page with no table |

Done with increment 2: `billing_month()` is checked for every day from 2026-11-25 to 2027-02-10 against the first reading day after that day, worked out from the calendar file, including the reading days themselves, and against the 2026-03 bill. A month passed as `(year, month)` reaches the rates, and passing a different month reloads them.

Done with increment 4a: `tests/test_configsync.py` covers `apply()`. A changed file is checked and then replaces the old one, with the check seeing the candidate while the old file is still in use. An identical payload writes nothing. A file the device does not have, a leftover `.new`, and a payload with non-ASCII text are handled. Rejected with the file on flash untouched and no candidate left: empty, oversized, malformed JSON, JSON that is not an object, a file the consumer refuses, a rename that fails, flash that cannot be written. `tests/test_charge.py` covers `invalidate()`: without it a replaced file is not read in the same month, with it the next call reads it.

To come:

| Increment | Subject | Positive cases | Negative cases |
|---|---|---|---|
| 4b | The two `verify` checks | A usable tariff file and a usable calendar pass | A tariff file without rates, a calendar with a bad key or a day out of range |

On device, by hand: publish a changed file and watch the status topic and the next monthly charge. Publish garbage and confirm the file on flash survives. Restart the broker and confirm resubscribe.

## 13. Technical debt and deferred items

### 13.1 Debt introduced or left in place by this spec

- **A blocking read can hang the loop.** `umqtt.simple` reads the first byte of an inbound message without blocking and the rest in blocking mode with no timeout. If the broker dies in the middle of a message the loop blocks, and the watchdog is disabled. The current publish-only code never reads from the socket in the loop. Messages arrive only just after a subscribe and after the weekly publish, so the exposure is small, but this is the one place where this feature can stop a device that otherwise runs for months.
- **Message size is checked after receipt.** `umqtt.simple` reads a whole message into RAM before the callback runs, so the size limit bounds what is stored, not what is received.
- **Config push is authenticated by the broker login only.** There is no signature on the payload.
- **The app reads the calculator inside `charge.py`** (`charge._db`) for the list of files in use and to call `invalidate()`. A plan table in `charge.py` would give both properly (section 13.2).
- **The data files grow without limit.** The scraper merges new months and never drops old ones. `nencho_saiene.json` holds every month since 2024-06 and is about 2 KB, against a limit of 8 KB.
- **The loop glue in `apps/SMM.py` is not covered by automated tests**, because the app is a single script under `if __name__ == '__main__'`.
- **The Home Assistant package and `refresh.sh` are not covered by automated tests.** The checks in 10.3 are manual.
- **The scripts on the Green are a deployed copy of `utils/`.** Nothing keeps `/config/smartmeter/` in step with the repository.
- **The 60 s limit on `shell_command` is fixed.**
- **The reading day logic stays in the radio driver**, and `charge.py` keeps four near-identical wrappers selected by `eval()`. Both are kept on purpose under the constraint in section 2.
- **The reading day list does not carry its year.** The driver receives 13 reading days indexed by month and indexes them by today's month, so the list is only right for the year it was built for. Correctness depends on the app rebuilding it when the year changes. That holds today because the year check sits directly in front of its use in the 60 s block. Any new caller must run the same check first. Index 0 (December of the year before) is a convention that covers one month back and nothing more.
- **The scalar `collect_date` stays** as the fallback for a month missing from the calendar. The code describes it as backward compatibility.

### 13.2 Deferred, to decide later

| Item | Note |
|---|---|
| Warning when the data does not cover the month in use | A month without a fuel adjustment or levy is charged with zero and no warning. On 2026-12-28 the file had no fuel adjustment from 2027-03. Could be a log warning, or a field in the status |
| Dropping old months from the data files | In the scrapers. The device only needs the months around today |
| Uptime and free heap as diagnostic sensors | Would give a memory baseline on the current code before new features land |
| Watchdog | Commented out today because a reboot costs a slow rejoin. It is the mitigation for the blocking read above |
| Scan result cached on flash | Channel, PAN ID and MAC address in their own file. `need_scan()` and `reset_scan()` already support it. Makes a restart cheap |
| Scheduled reboot | Nice to have. The current code ran over three months without a restart |
| Home Assistant entity for the status | A diagnostic `binary_sensor` needs `mqtt.py` to publish something other than `sensor` |
| Plan table in `charge.py` | Would replace the four wrappers and the `eval()`, and give the app the file list without reaching into the module |
| Reading day logic in its own module | Would take calendar knowledge out of `BP35A1.py`. `days_after_collect()`, `last_collect_day()`, `load_collect_date()` and `billing_month()` would live together, imported by both the driver and the app. Today the app imports `last_collect_day` from the radio driver's module for `billing_month()`, which reads oddly. Two alternatives were considered on 2026-12-29 and rejected: moving `billing_month()` into the driver (a billing concern in the driver, and the import stays), and deriving it from the reading day that `monthly_power()` returns (increment 4 needs the billing month before the first meter request, so the import would come back). The move is also the point at which to look reading days up by `YYYY-MM` directly, which removes the year coupling above |
| `refresh.sh` options | Tariff plan and district code are hardcoded at the top of the script |
| Deploying scripts to the Green | Options reviewed: manual copy, or a git checkout on the Green updated deliberately |
| Generated data in git | Options reviewed: keep committing by hand, push from the Green with a deploy key, or stop committing and keep curated copies under `tests/data/` |
| Staging copies | The Makefile copies data files from `utils/` to the repository root before `make push` |
| `main.py` | A copy of `apps/SMM.py` made by the Makefile |
| `mqtt.py` | Logs with bare `print()`, and its test block has broker credentials in a tracked file |
| NTP | The device syncs from `jp.pool.ntp.org`, which is an internet dependency. A failed sync at start-up is fatal: the device resets and tries again, so it cannot start while NTP is unreachable. On 2026-12-29 two start-ups in a row failed this way before the third succeeded, and two hourly re-syncs timed out (those are only warnings). The board has a real-time clock, so start-up could carry on with the clock's time when NTP fails |
| Loop scheduling | The loop uses `t % N == 0`, which skips a cycle when a request spans the matching second. Seen on 2026-12-29 during the history backfill |
| Other uses of the receive path | None at present. Export of history on request would have used it and was dropped, so the subscribe path serves config only |

## 14. Relation to code OTA

Code OTA is a later phase. It can reuse the topic scheme and the receive path. What it adds is independent of the transport: a launcher that is never updated over the air, staging a set of files and swapping them together, rollback when the new code fails to reach a successful meter read, and authentication of the payload.

## 15. Open questions

1. **Which month's rates to use: settled on 2026-12-29.** The billing month is the month of the upcoming reading day, confirmed against the 2026-03 bill (section 7.1).
2. **Firmware facts to confirm on the device:** `os.rename()` over an existing file on `/flash`, and `gc.mem_free()` during normal running. The first apply on the device shows whether the rename works: if it does not, the result is `rejected` with the error and nothing is lost. A firmware that cannot rename over a file would need the old file removed first, and a power loss between the two steps would then leave no file, which needs a decision. `binascii.crc32` is confirmed: the history cache uses it on the device.
3. **Home Assistant facts to confirm on the Green:** the four checks in section 10.3.

Decided:

- **Where the scrapers run:** on the Home Assistant Green, through `shell_command`.
- **How files reach the broker:** Home Assistant's `mqtt.publish` action. No MQTT client is added anywhere.
- **Code structure:** kept as it is. Refactors are deferred (section 13.2).
- **Transport:** retained MQTT topics, kept after review on 2026-12-29.
- **Apply:** verify the candidate, then replace. No backup copy and no rollback.
- **Billing month:** the month of the upcoming reading day.
- **Accepted files:** the exact names in use.

## 16. Changes by file

| File | Change | State |
|---|---|---|
| `tests/` | Section 12 | Increments 1 and 3 done |
| `utils/tepco_kenshinbi.py` | Rolling `calendar.json` output and merge | Done |
| `Makefile`, `README.md` | `make test`, `make baseline`, `calendar.json` in the file list, calendar and refresh sections | Done |
| `apps/SMM.py` | `load_collect_date()` and the year check | Done |
| `apps/SMM.py` | `billing_month()`, passed to the charge function | Done |
| `configsync.py` (new) | `apply()` | Done (4a) |
| `chargedb.py` | Add `invalidate()` | Done (4a) |
| `apps/SMM.py`, `Makefile` | One charge call before the loop, callback, subscribe in `publish_MQTT()`, `check_msg()` in the loop, the two `verify` checks, reload, status publish. `configsync.py` pushed to the device | Increment 4b |
| `utils/refresh.sh` | Optional file name, change to its own directory, `${PYTHON:-python3}` | Increment 5 |
| `utils/smartmeter_package.example.yaml` (new) | Shell commands and automation for the Green | Increment 5 |
| `BP35A1.py`, `charge.py`, `mqtt.py` | No change from this spec | |

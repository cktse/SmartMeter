# Spec: OTA config push over MQTT

Status: draft 6, 2026-12-30. Increments 1 to 4b are built, and the device side was restructured around `ConfigSync` (section 6.2). Draft 5 of 2026-12-29: Revised after the history cache work. The apply logic is simpler (verify before replacing, one function, no queue), accepted files are named exactly, the status is reduced, the billing month is specified, and the parts already built are marked done.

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
- **Simple code, little state, and one place for it.** The mechanism lives in `configsync.py`, and each file's check lives with the code that reads the file. The app holds only the scaffolding: build the rule table, subscribe, and call `step()` from the loop.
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

### 6.1 Accepted files and the rule table

The device accepts an update only for a file it is using: the files the charge calculator has loaded, and the calendar file. For the TEPCO plan that is `nencho_saiene.json`, `tepco_b.json` and `calendar.json`. A message for any other name is not kept.

Which files, and what checks each one, is a table the app builds once and hands to `ConfigSync`:

```python
rules = {'calendar.json': accept_calendar}
for name in charge._db.json_files:
    rules[name] = lambda name, path: charge._db.accept(name, path, config['contract_amperage'])
config_sync = ConfigSync(rules)
```

- **The table's keys are the accepted names.** They are compared exactly. `SmartMeter.json` is never among them, so there is no exclusion rule to get wrong. Draft 4 accepted any `.json` already on flash except `SmartMeter.json`, which a differently cased name could have passed on a filesystem that ignores case.
- **An action is `action(name, path)`.** It is called with the candidate file, before the candidate replaces the file in use. It raises if the candidate cannot be used. Otherwise it has its consumer read the file again at its next use. It cannot load the new file itself, because the file is not in place yet.
- **Each action lives with the code that reads the file.** The calculator's is `CalcCharge.accept()` in `chargedb.py`, and the calendar's is `accept_calendar()` in the app, beside `load_collect_date()` (section 7).
- **The charge files come from the calculator** (`json_files`), which holds them after its first use, even if that use failed on an unreadable file. The app makes one charge call before the loop starts, so the names are known when the table is built. That call also shows at start-up whether the tariff files on flash are usable.
- The automation can publish every plan it scrapes. A device stores only the ones it uses.
- A file for a plan the device does not use yet is installed once over USB, together with the change of `charge_func` in `SmartMeter.json`.

### 6.2 `configsync.py`

One generic class, with no imports from the rest of the project. It has the shape of the history cache: the app builds an object, calls `step()` once per loop pass, and publishes its status.

```python
config_sync = ConfigSync(rules, dir='/flash', limit=8192)

config_sync.receive(topic, payload)    # the umqtt callback: keeps the message if its file has a rule
config_sync.step()                     # checks and applies what was kept, returns [(name, result)]
config_sync.results                    # name -> {'result', 'crc32'}: the status (section 9)
```

- **`receive()` only keeps the message.** `umqtt.simple` calls it from inside `subscribe()` and `check_msg()`, in the middle of its exchange with the broker, so nothing else is done there: no flash access, no parsing. It keeps one payload per name in the table, so at most three are held.
- **`step()` does the work, outside umqtt.** For every file kept since the last call it applies the file (section 6.3) and records the result. At a connect the broker replays all its retained files at once, and one call handles them all.

In `apps/SMM.py`:

1. One charge call before the loop (section 6.1).
2. The rule table and `ConfigSync` are built in a guarded block, as the history cache is, and `set_callback(config_sync.receive)` is installed. If that fails the app runs without config push.
3. After every successful `connect()` in `publish_MQTT()`, the device subscribes to `<config_prefix>/+`, then runs discovery as before. A subscribe that fails is logged, and publishing carries on.
4. The loop calls `check_msg()` and then `config_sync.step()` once per pass while connected. If anything was handled it logs it and publishes the status. An `OSError` flags the connection as down, as a failed publish does. Any other error is logged and ignored.

How this got its shape: the first version of 4b did the checking and applying inside the callback, with the checks and four globals in the app. It was restructured on 2026-12-30 in two steps, first into a class that did nothing but store a message inside umqtt, then around the rule table, which took the file names and the checks out of the class.

Meter reads can block the loop for several seconds. Inbound messages wait in the socket buffer during that time, which is acceptable for data that changes monthly.

### 6.3 Apply

For each file, `step()` does this in order:

1. Reject if the payload is empty or larger than `limit`. An empty payload is what a broker sends when a retained message is cleared, so deleting a file by MQTT is not supported.
2. Compare the payload with the bytes on flash. If they are identical, the result is `unchanged`. This is what prevents a flash write on every reconnect. The file's action is not called.
3. Parse as JSON. Reject if it does not parse to an object.
4. Write the payload to `<name>.new`.
5. Call the file's action with `<name>.new`.
6. Rename `<name>.new` to `<name>`. The result is `ok`.

If the write, the action or the rename fails, `<name>.new` is removed and the result is `rejected` with the reason. The file in use is untouched in every such case.

The candidate is checked before it replaces anything, so there is no backup copy, no rollback and nothing to repair at boot. Draft 4 replaced the file first and restored a `.bak` copy if the consumer could not use it.

This depends on the firmware renaming over an existing file in one step, which it does (confirmed on the device, open question 2). Had it not, the rename would have failed, the file in use would have stayed, and the status would have shown the error. A `<name>.new` left behind by a power loss is harmless: the next apply overwrites it.

An action marks its consumer stale before the rename. If the rename then fails, the consumer reads the old file again, which costs a reload and nothing else.

### 6.4 Failure modes

| Event | Result |
|---|---|
| Broker or Wi-Fi down | Device keeps the files on flash. Retained messages are replayed on reconnect |
| Device offline when the automation publishes | Same as above |
| Malformed or truncated JSON | Rejected at step 3, the file on flash is untouched |
| Valid JSON the consumer cannot use | Rejected at step 5, the file on flash is untouched |
| Power loss during apply | The file on flash is either the old one or the new one. A leftover `.new` is overwritten later |
| File the device does not use | Ignored, with nothing in the log or the status. Accepted on 2026-12-30: junk is dropped silently, and a mistyped name shows only as the missing result |
| Error while checking or applying | Logged, monitoring carries on |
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
- **Add** `CalcCharge.invalidate()`, which marks the loaded rates as stale so the next call reads the files again. Without it a new file would not be read until the month changes. It keeps the calculator's file list and month, which `accept()` needs. The first version cleared the file list instead, and that broke the second of two tariff files pushed in a row: on the device on 2026-12-31, `tepco_b.json` was applied and `nencho_saiene.json`, seconds later, was rejected with `'NoneType' object isn't iterable`, because no charge calculation had run in between to restore the list. The calculator now has a `loaded` flag for this. A side effect is that a load that failed part way is tried again at the next call, where before the half-loaded table was served from the cache.
- **Add** `CalcCharge.accept(name, path, contract)`, the action for a tariff file. It builds a throwaway `CalcCharge` on the calculator's own files and month, with the candidate in place of the file it replaces, and computes one charge for the contracted amperage. An exception means the candidate is unusable. Otherwise it calls `invalidate()`. The contract is passed in by the app, so the check does not depend on an earlier successful calculation: a device that started with an unreadable tariff file can be repaired by a push.
- **Files arrive one message at a time**, so a tariff candidate is checked against the other file as it is on flash at that moment, and the calculator may reload once per changed file if a 60 s block falls between two of them. The reload itself is lazy. This was reviewed on 2026-12-30 and left as it is: checking a set of files together would need a way to say which one is bad.

`charge.py`, its four wrappers and the `eval()` in `SMM.py` stay as they are.

### 7.2 Calendar (done)

Built in increment 3. `load_collect_date(year)` in `apps/SMM.py` builds the driver's 13-element list from `calendar.json`: index 1 to 12 are the reading days of that year, index 0 is December of the year before, and a month missing from the file takes the scalar `collect_date` from `SmartMeter.json`. It runs at boot and when the year changes, checked in the 60 s block, and the app assigns the new list to its own config and to the driver explicitly.

Added by this spec:

- `accept_calendar(name, path)`, the action for the calendar, in the app beside `load_collect_date()`. It checks the structure in section 8 and then sets `collect_year` to `None`, so that the year check in the 60 s block finds no match and rebuilds the reading days from the new file within a minute. It moves with the reading day logic, should that get its own module (section 13.2).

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
- A run that finds nothing new writes the existing file back byte for byte, `last_updated` included, so a weekly refresh does not make the device rewrite its copy. The comparison in `refresh.sh` (section 10.1) will make this hold for all three files, and this rule inside the calendar scraper is removed with that change.
- Structure check, used for a pushed calendar: `collect_date` is an object, keys match `YYYY-MM`, values are integers from 1 to 28.

The per-year `calendar_<year>.json` files it replaced could not roll over: they were labelled by fiscal year and selected by calendar year.

## 9. Status

After `step()` has handled at least one file, `apps/SMM.py` publishes `config_sync.results` as a retained status through the existing client. The replay of retained messages on every connect triggers it too, so the topic is refreshed after each connect.

```json
{
  "nencho_saiene.json": {"result": "unchanged", "crc32": "9f3a11c2"},
  "tepco_b.json": {"result": "ok", "crc32": "0b77e4d0"},
  "calendar.json": {"result": "rejected: bad reading day 2027-01: 40"}
}
```

- `result` is the outcome of the last push of that file since the device started. A file the broker has never sent does not appear.
- `crc32` is that of the file in use, for comparison with the file on the Green. It is present when the pushed file is the one in use (`ok` or `unchanged`), and taken from the payload, so the file is not read again. After a rejection the file in use is the earlier one, and no checksum is given.
- This is a plain topic. It needs no change to `mqtt.py`. A Home Assistant entity for it is deferred (section 13.2).

Draft 4 also reported which data was missing for the month in use. That is a separate concern from delivery and is deferred (section 13.2).

## 10. Refresh and publish on the Home Assistant Green

Decided: the built-in `shell_command` integration runs the scrapers, and the `mqtt.publish` action publishes the result. Pyscript was considered and rejected. The scrapers block on `urllib` and rely on `HTMLParser` callbacks, neither of which runs as Pyscript code, so they would stay standalone scripts either way and Pyscript would only add a custom integration.

### 10.1 Scripts

The scripts run on the Green from `/config/smartmeter/`: `refresh.sh`, `samedata.py` and the three scrapers. They use the standard library only, so nothing is installed.

**The configuration folder has two names.** Inside Home Assistant, where the shell commands run, it is `/config`, and that is the path in the package file. Over ssh the same folder appears where the ssh add-on mounts it, which can be `/config`, `/homeassistant` or, on the Green this was first installed on, `/root/config`. `<config>` below stands for the path as seen over ssh. That the shell commands find the scripts under `/config/smartmeter/` is one of the checks in section 10.3.

**This repository is the source of the scripts, and the Green holds a deployed copy.** The tests are here, so a fix is made here and then deployed:

```
make deploy-ha HA=<user>@homeassistant.local:<config>/smartmeter
```

- It copies the five scripts over ssh, and nothing else. It never copies the JSON data, so it cannot overwrite what the Green has refreshed.
- It writes a `VERSION` file beside them naming the commit they come from, and refuses to run while any of the five has uncommitted changes, so that the stamp is true.
- The destination has no default. `SCP` can be set to `scp -O` for an ssh server without sftp.
- Settings that belong to one machine (`HA`, `SCP` with a key file) go in `local.mk`, which the Makefile reads if it exists and git ignores. With `HA` set there, `make deploy-ha` needs no argument.
- The folder on the Green has to be writable by the user that ssh logs in as. With the Advanced SSH & Web Terminal add-on a scripted connection stays the configured user and does not become root, so the folder is handed to that user once, from a root session: `mkdir -p <config>/smartmeter && chown -R <user> <config>/smartmeter`. Home Assistant runs the scripts as root, which can use the folder whoever owns it. Ownership is not recorded in the snapshot, so a restore may need the `chown` again.
- First run against the Green on 2026-12-31: the five scripts and `VERSION` were copied, using `scp -O`.

**The data files in `/config/smartmeter/` are the live copies** once the weekly refresh runs. They do not have to be put there first: each scraper builds its file from nothing when there is none, and `refresh.sh` moves it into place. Only `nencho_saiene.json` is worth copying over once from `utils/`, because the scraper merges into what is there and a file built from nothing holds only the months the utility's page shows today, where the copy here goes back to 2024-06. The device needs only the current billing month. The first publish from the Green gives `ok` and not `unchanged` for a file it built itself, since at least the timestamp differs from the device's copy. The copies in this repository's `utils/` then only serve the first `make push` of a device, and go stale otherwise.

**Everything under `/config` is recorded by the Home Assistant configuration repository** (`hass-config-tokyo`), which is a snapshot committed by hand from the Green from time to time. So the deployed scripts, the package file and the data are versioned there without any further step, though only as often as a snapshot is taken. A script changed directly on the Green shows up in the next snapshot's diff and has to be brought back here.

Routes considered on 2026-12-30 and not taken: committing the scripts through a local clone of `hass-config-tokyo`, which would make that repository two-way and lead to merges on the Green, where the tree usually holds uncommitted changes from the GUI. And a checkout of this repository inside `/config`, which gives one copy of the code and an exact version, but needs a data directory argument for `refresh.sh` and a nested repository, to save copying a file about once a year. The checkout remains the fallback if the Green ever runs much more from this repository.

`refresh.sh` changed in four ways (increments 5a and 5b):

```
refresh.sh            # as today: refresh all three files
refresh.sh <name>     # refresh only that file, for example: refresh.sh calendar.json
```

- **An optional file name.** With a name it runs only the scraper that produces that file and exits with that scraper's result. A name it does not know is an error, and nothing runs. The existing rule is unchanged: the previous file is rotated out only when the scraper exits cleanly. One file per call matters on the Green because `shell_command` kills a process after 60 s with no way to extend it. Each scraper gets its own 60 s, and one failing scraper does not block the others.
- **It changes to its own directory first.** The script uses relative paths and is run today from `utils/` by the Makefile. Started by Home Assistant it would run from Home Assistant's directory and find nothing.
- **The interpreter is `${PYTHON:-python3}`.** The script called `python` before, which may not exist in the container. It can be set from the environment.
- **A refresh that brings no new data keeps the old file.** `tepco_scraper.py` and `tokyo_adj_scraper.py` stamp `last_updated` with the current time on every run, so their output always differs from the file before, and the device would rewrite both files every week and report `ok` where nothing had changed. Seen on 2026-12-30, when a re-run of the script produced a `nencho_saiene.json` that differed only in its timestamp. The comparison is made once, at the end, on the data and not on the text: load the old and the new file as JSON, remove every `last_updated` entry, and compare what is left. If the two are equal the old file stays as it is, byte for byte, and the new one is discarded. If they differ the files are rotated as today. A small script, `utils/samedata.py OLD NEW`, does the comparison and exits with 0 when the data is the same. It covers all three files in one place, so the scrapers do not each need their own rule. The rule inside `tepco_kenshinbi.py`, which writes the existing text back when its merge finds nothing new, is removed as part of the same change, together with the test that covers it. That scraper then stamps every run like the other two, and one comparison decides for all of them.

### 10.2 Home Assistant configuration

The repository carries this as an example package file, `utils/smartmeter_package.example.yaml`. Its header lists the install steps. On the Green it sits with the scripts, as `/config/smartmeter/smartmeter.yaml`, and `configuration.yaml` reads that folder's `.yaml` files as packages:

```yaml
homeassistant:
  packages: !include_dir_named smartmeter
```

Loaded on the Green on 2026-12-31: the configuration check passes and both shell commands appear. Three things came up on the way. `packages` has to be under `homeassistant:`, since at the left margin it is taken for an integration and rejected. The file name becomes the package name and must be a plain name, so the `.example` part has to go. And "Reload Core" does not load what a package contains: "All YAML configuration" does, or a restart.

The package:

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

A first `shell_command` needs a restart of Home Assistant, not a reload: the integration is not loaded, and its reload option does not appear, until one exists at start-up. Later changes, including a newly added package, are picked up by reloading "All YAML configuration". Seen on the Green on 2026-12-31.

1. **The scripts are found at `/config/smartmeter/` from inside Home Assistant, and `python3` is on the path there.** Confirmed on the Green on 2026-12-31: a shell command running `ls && pwd` starts in `/config`, and `which python3` gives `/usr/local/bin/python3`. The path over ssh is not evidence for the first, since it is a different container.
2. **`refresh.sh` runs under the container's shell.** Confirmed on the Green on 2026-12-31 for `calendar.json`: the scraper fetched both fiscal-year pages and the file was created. One fault showed: the container's `diff` (BusyBox) has no `-c` option and printed its usage text. It was harmless, since the diff is only informational, and the script now uses `diff -u`, which both that `diff` and the one on the development machine accept. On a first run, with no current file, `diff` and the first `mv` each report the missing file, which is expected. A second run found the file, reported `calendar.json: no new data, kept as it is`, and ended with return code 0 and nothing on standard error.
3. **JSON passes through the payload template unchanged.** Confirmed on the Green on 2026-12-31: the automation published `tepco_b.json` and `calendar.json`, and the device checked and applied both (`ok`), which it would not have done with altered JSON. The published text may differ from the file by its final newline, which the shell command's output does not keep. That is the same every week, so it costs one rewrite on the device the first time and none after.
4. **Each scraper finishes well inside 60 s** when run from the Green. All three completed in the first run of the automation on 2026-12-31. Their run times were not measured.

### 10.4 Development machine

`make refresh`, `make` and `make push` work as they do today. To push a test payload during development, use the `mqtt.publish` action in Home Assistant's developer tools. Because the broker wins (section 4), a data file changed on the development machine has to be published to reach a device that has this feature.

## 11. Increments

Each step is pushed and observed before the next one starts, and each starts on an explicit go-ahead.

| # | Increment | Touches | Observable result | State |
|---|---|---|---|---|
| 1 | Test harness and baselines for current behaviour (`spec-testing.md`, T1 to T3) | `tests/`, `Makefile`, `utils/loganalyze.py` | `make test` passes against unchanged code | Done |
| 2 | Month rollover: pass the billing month to the charge function | `apps/SMM.py` | Monthly charge follows the month without a restart | Done 2026-12-29 and confirmed on the device: at 589.3 kWh the charge went from 23,946 yen (rates of 2026-12) to 23,551 yen (rates of 2027-01), the 0.67 yen per kWh between the two fuel adjustments. Still to see: the change to 2027-02 on 5 January without a restart |
| 3 | Rolling calendar: scraper output, list builder, year change | `utils/tepco_kenshinbi.py`, `utils/refresh.sh`, `apps/SMM.py`, `Makefile`, `README.md` | Correct reading days after 1 January | Done 2026-12-28. The year change was seen on the device at 00:00:02 on 1 January 2027: the 60 s block rebuilt the list as `[3, 5, 3, 4, 6, 7, 4, 6, 4, 3, 5, 4, 3]` for 2027, with December 2026 at index 0, and the monthly figure carried on from the same baseline with no restart |
| 4a | `apply()` and `CalcCharge.invalidate()`, not yet used | `configsync.py`, `chargedb.py`, `tests/` | `make test` | Done 2026-12-29 |
| 4b | `ConfigSync` with a rule table, the two actions, and the scaffolding in the app: charge call before the loop, subscribe, `check_msg()` and `step()` in the loop | `configsync.py`, `chargedb.py`, `apps/SMM.py`, `Makefile`, `tests/` | A file published to the broker is applied and shown in the status | Done 2026-12-30 and confirmed on the device the same day with files published by `mosquitto_pub`: an identical calendar and identical tariff files gave `unchanged`, garbage gave `rejected: not JSON`, an empty message gave `rejected: empty`, a name without a rule was dropped silently, and a changed `nencho_saiene.json` gave `ok`. For that one the log shows the trial calculation on `/flash/nencho_saiene.json.new`, and the files read again at the next 60 s block, ten seconds later. Monitoring ran every scheduled cycle throughout. A changed calendar was applied on 2026-12-31, and the reading days were rebuilt by the year check 40 s later, at the next 60 s block. Still to see: the replay of all files at a restart |
| 5a | Same-data comparison: `samedata.py`, `refresh.sh` keeps the old file when the data is the same, the calendar scraper's own rule removed | `utils/samedata.py`, `utils/refresh.sh`, `utils/tepco_kenshinbi.py`, `tests/` | A re-run of `make refresh` with no new data leaves all three files untouched | Code and tests done 2026-12-30. A real `make refresh` with no new data is still to be run |
| 5b | Green: the other `refresh.sh` changes, package file, `make deploy-ha`, the checks in 10.3 | `utils/refresh.sh`, `utils/smartmeter_package.example.yaml`, `Makefile`, `tests/` | Weekly refresh with no manual step | Done 2026-12-31 and running on the Green. The scripts were deployed with `make deploy-ha`, the package is loaded, and the automation was run by hand twice. First run: `tepco_b.json` and `calendar.json` applied on the device, `nencho_saiene.json` rejected by the calculator fault described in section 7.1. Second run, ten minutes later: `nencho_saiene.json` applied, the other two `unchanged`. The scheduled Monday run has not happened yet |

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

Done with increments 4a and 4b:

| Subject | Positive | Negative |
|---|---|---|
| `ConfigSync.receive()` | Keeps a message and touches nothing: no file written, no action called, no result. A later message for a file replaces an earlier one | Files without a rule are not kept: `SmartMeter.json` in any spelling, a plan not in use, anything that is not a data file |
| `ConfigSync.step()`, with actions that record what they were given | A changed file is checked and then replaces the old one, and the action sees the candidate while the old file is still in use. An identical payload writes nothing and calls no action. Everything received is handled in one call. Results are kept across calls. A file the device does not have, a leftover `.new`, non-ASCII text | Empty, oversized, malformed JSON, JSON that is not an object, a file its action refuses, a rename that fails, flash that cannot be written. In each the file on flash is untouched, no candidate is left and no checksum is reported |
| `CalcCharge.accept()` and `invalidate()` | A usable candidate is accepted and the next calculation reads the files again. Without `invalidate()` a replaced file is not read in the same month | A tariff file without rates, adjustments without the month in use or of the wrong shape, a plan without the contracted amperage, a calculator that has not been used |
| `accept_calendar()` | A usable calendar has the reading days rebuilt. A calendar with no months yet is usable | A bad month, a bad day, a wrong shape. Nothing is rebuilt |
| The table as the app builds it | A pushed tariff file changes the next charge in the same month. A pushed calendar is applied. A broken tariff file on flash is repaired by a push. Two tariff files pushed one after the other, and replayed together, are both applied with no charge calculation in between | An unusable tariff file and an unusable calendar are rejected and nothing changes |

The app's scaffolding (subscribe, `check_msg()`, the status publish) is not covered.

Done with increment 5a, in `tests/test_samedata.py`. `samedata.py`: the same data with a different timestamp is the same, for all three files, whether the timestamp sits at the top or under `default`, and whatever the layout of the text. Not the same: a changed value, an added month, a removed month, a changed rate table, a file that is not JSON, a missing file. `refresh.sh` is run with stand-ins for the three scrapers, which would otherwise fetch from the utility web sites: with no new data every file is left byte for byte as it was, with new data the file is replaced and the previous one kept as `old_`, a failed scraper keeps the file, and a first run without a current file works. The calendar scraper's test for an identical file on unchanged data is replaced by one that expects a new timestamp and the same data.

Done with increment 5b, also in `tests/test_samedata.py`: without a name every scraper runs, with a name only that file's scraper runs and only that file changes, the exit status is that scraper's, an unknown name runs nothing, the script works when started from another directory and when run with `sh`, and the interpreter defaults to `python3`. The package file has no automated test.

On device, by hand, with the broker tools on the development machine:

```
mosquitto_sub -h <broker> -u <user> -P <pass> -t 'echonet/+/config/status' -v          # watch the status
mosquitto_pub -h <broker> -u <user> -P <pass> -t echonet/config/calendar.json -r -f utils/calendar.json
```

Publish a file as it is on the device and expect `unchanged`. Publish a changed file and watch the status and the next monthly charge. Publish garbage and confirm the file on flash survives. Restart the device and the broker and confirm the files are replayed. The first `ok` also shows that the firmware renames over an existing file (open question 2).

## 13. Technical debt and deferred items

### 13.1 Debt introduced or left in place by this spec

- **A blocking read can hang the loop.** `umqtt.simple` reads the first byte of an inbound message without blocking and the rest in blocking mode with no timeout. If the broker dies in the middle of a message the loop blocks, and the watchdog is disabled. The current publish-only code never reads from the socket in the loop. Messages arrive only just after a subscribe and after the weekly publish, so the exposure is small, but this is the one place where this feature can stop a device that otherwise runs for months.
- **Message size is checked after receipt.** `umqtt.simple` reads a whole message into RAM before the callback runs, so the size limit bounds what is stored, not what is received.
- **Config push is authenticated by the broker login only.** There is no signature on the payload.
- **The app reaches into `charge.py` for its calculator** (`charge._db`), to read its file list for the rule table and to use its `accept()` as their action.
- **A replaced calendar takes effect through the year check.** `accept_calendar()` sets `collect_year` to `None` and relies on the 60 s block to rebuild the list. It works because that check sits in front of the only use of the list.
- **Giving `ConfigSync` the `config` dictionary** was considered on 2026-12-30 for passing settings to actions, and parked until the reading day logic is sorted out. The one value an action needs today, the contracted amperage, is passed by the app in the rule table. A plan table in `charge.py` would give both properly (section 13.2).
- **The data files grow without limit.** The scraper merges new months and never drops old ones. `nencho_saiene.json` holds every month since 2024-06 and is about 2 KB, against a limit of 8 KB.
- **The loop glue in `apps/SMM.py` is not covered by automated tests**, because the app is a single script under `if __name__ == '__main__'`.
- **The Home Assistant package is not covered by automated tests,** and `refresh.sh` only for its rotation rule, with stand-in scrapers. The checks in 10.3 are manual.
- **The scripts on the Green are a deployed copy of `utils/`.** They are in step only after `make deploy-ha`. The `VERSION` file there says which commit is deployed.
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
| Deploying scripts to the Green | Decided 2026-12-30: `make deploy-ha` over ssh (section 10.1) |
| Generated data in git | Partly settled 2026-12-30: the Green's copies in `/config/smartmeter/` are the live ones and are recorded by the Home Assistant configuration repository. Whether to keep committing refreshed copies under `utils/` here is still open |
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
2. **Firmware facts: settled on 2026-12-30.** `os.rename()` replaces an existing file on `/flash`: the first changed file pushed to the device was applied with result `ok`. `binascii.crc32` is present. `gc.mem_free()` during normal running has not been measured, and nothing depends on it.
3. **Home Assistant facts to confirm on the Green:** the four checks in section 10.3.

Decided:

- **Where the scrapers run:** on the Home Assistant Green, through `shell_command`.
- **How files reach the broker:** Home Assistant's `mqtt.publish` action. No MQTT client is added anywhere.
- **Code structure:** kept as it is. Refactors are deferred (section 13.2).
- **Transport:** retained MQTT topics, kept after review on 2026-12-29.
- **Apply:** verify the candidate, then replace. No backup copy and no rollback.
- **Billing month:** the month of the upcoming reading day.
- **Scripts on the Green:** a copy deployed over ssh from this repository, which is the source.
- **Accepted files:** the exact names in use.

## 16. Changes by file

| File | Change | State |
|---|---|---|
| `tests/` | Section 12 | Increments 1 and 3 done |
| `utils/tepco_kenshinbi.py` | Rolling `calendar.json` output and merge | Done |
| `Makefile`, `README.md` | `make test`, `make baseline`, `calendar.json` in the file list, calendar and refresh sections | Done |
| `Makefile` | `make deploy-ha`: copy the refresh scripts and a `VERSION` file to the Home Assistant host | Done (5b), not yet run against the Green |
| `apps/SMM.py` | `load_collect_date()` and the year check | Done |
| `apps/SMM.py` | `billing_month()`, passed to the charge function | Done |
| `configsync.py` (new) | `ConfigSync`: receive, step, apply, driven by a rule table | Done (4a, 4b) |
| `chargedb.py` | Add `invalidate()` and `accept()` | Done (4a, 4b) |
| `apps/SMM.py`, `Makefile` | One charge call before the loop, `accept_calendar()`, the rule table and `ConfigSync` built in a guarded block, subscribe in `publish_MQTT()`, `check_msg()`, `step()` and status publish in the loop. `configsync.py` pushed to the device | Done (4b), not yet on the device |
| `utils/refresh.sh` | Optional file name, change to its own directory, `${PYTHON:-python3}`, keep the old file when the data is the same | Done (5a, 5b) |
| `utils/samedata.py` (new) | Compare two JSON files with every `last_updated` entry removed | Done (5a) |
| `utils/tepco_kenshinbi.py` | Remove its own rule for writing the existing file back when nothing is new | Done (5a) |
| `utils/smartmeter_package.example.yaml` (new) | Shell commands and automation for the Green | Written (5b), not yet tried on the Green |
| `BP35A1.py`, `charge.py`, `mqtt.py` | No change from this spec | |

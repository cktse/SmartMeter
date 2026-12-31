# SmartMeter

Part of my Japan "Smart Home" Project: monitor energy usage in real-time and publish into Home Assistant for trending and analysis.
<img width="1195" height="896" alt="SmartMeter+HA" src="https://github.com/user-attachments/assets/cf315b49-f745-462d-ad59-9f4e225b9ea9" />
<img width="3006" height="1294" alt="Smartmeter+HA Dashboard" src="https://github.com/user-attachments/assets/48f6ad60-ff4f-484c-a629-39390493765d" />

As of 2026, most if not all meters in Japan have been upgraded to [Smart Meter](https://www.tepco.co.jp/en/pg/development/domestic/smartmeter-e.html) which supports the so called "Route B" service, made available electricity meter data in real-time over a 920Mhz radio [Wi-SUN](https://wi-sun.org/about/). Any consumer can apply for the Route B login credential and, with the right hardware and software, connect to the smart meter at home to monitor energy usage. This forms part of the [ECHONET Lite](https://echonet.jp/features_en/) standard which details the communication protocol between hundreds of different types of home appliances to enable home energy management systems.

## Why another fork?

While a number of similar projects had existed for some time, I ended up chosing Miyaichi-san's design as the baseline to build on. Reasons being:

- Micropython being a scripting language allows for rapid iteration, perfect for someone learning about IoT dev
- [M5StickC-PLUS2](https://docs.m5stack.com/zh_CN/core/M5StickC%20PLUS2) is a slick ESP32 device with its own color LCD screen to show real-time data at a glance
- Simple and lightweight code base with minimal dependencies as a starting point, for example this very nice [project](https://github.com/yonmas/SMM3-SmartMeterMonitor_v3?tab=readme-ov-file) supports relaying data to another child device for visualization which I won't need as I plan to integrate with Home Assistant. I also prefer not to introduce internet dependency by using Google Sheet to store configuration details.

## What's new in 2.0

- **Config push** -- refreshed tariff and calendar files are pushed to the device over MQTT and applied without a restart or a USB cable. Home Assistant can refresh and publish them weekly (see [Config push](#config-push))
- **History cache** -- the meter's 30-minute readings are read once per day and kept on flash, so the meter is no longer asked for the same day every minute (see [History cache](#history-cache))
- **Charges follow the billing month** -- the estimate uses the rates of the month in which the bill will be read, and changes month on the reading day without a restart
- **More efficient and robust meter access** -- power and both phase currents in one request, an undelivered request is given up at once instead of after 60 seconds, and the Wi-SUN module's flash is no longer written on every start
- **New sensors** -- `Last Update` and `Billing Period Start`
- **Automated tests** that run with no device attached, a log analyser, and a decoder for the history files (see [Testing](#testing))

## Earlier changes to the original project

- Support the newer device M5StickC-PLUS2 and Wi-SUN HAT rev0.2 (see Hardware below)
- Migrate to the latest UIFlow 2.0 firmware (V2.5) based on Micropython v1.27.0 -- major API changes with the unified M5 library replacing the legacy M5Stack library
- Run as an energy sensor to publish real-time usage data into Home Assistant over MQTT
- Improve accuracy of Tepco charge calculator -- support the [meter reading day (検針日)](https://www.tepco.co.jp/pg/consignment/liberalization/kyoukyusya/change/retail/calendar.html) calendar including utility scripts to scrap data off the TEPCO web site

## Route B Service

- Apply online for the [Route B Service](https://www.tepco.co.jp/pg/consignment/liberalization/smartmeter-broute.html) -- this link is for TEPCO but there should be similar links for other providers
- You will receive an email from route_b_information@tepco.co.jp containing a 12-character password -- note that the embedded spaces are just there for readability and are not part of the password!
- Interestingly, you will only receive the 32-character user ID by post (same address as your billing address) -- why is this not the other way round is beyond me. Similarly note that the embedded spaces are just there for readability

## Hardware

- [M5StickC-PLUS2](https://www.switch-science.com/products/9350) - ESP32 controller with a nice color display and expandable I/O
- Note that the new board [M5StickS3](https://www.switch-science.com/products/10921) released in March 2026 is sadly pin-incompatible with Wi-SUN HAT (HAT2 is now 16-pin) It also lacks RTC, so may not be ideal for real-time energy tracking use cases
- [BP35A1](https://www.rohm.com/products/wireless-communication/specified-low-power-radio-modules/bp35a1-product#productDetail) -- Wi-SUN Compatible Wireless Module, EOL as of 2026 so only available while stock lasts
- [BP35C1-J11-T01]() -- alternative to BP35A1, evaluation board for the newer, surface mount [BP35C0-J11](https://www.rohm.com/products/wireless-communication/specified-low-power-radio-modules/bp35c0-j11-product) module
- [Wi-SUN HAT rev0.2](https://booth.pm/ja/items/1650727) -- M5Stick HAT kit for the Wi-SUN module, make sure to buy the matching version for BP35A1 vs. BP35C1-J11-T01.
- If you end up finding an old rev0.1 stock, you will need to modify the python code to use GPIO pin 36 instead of 26 for the UART Rx line.

## Software

### Firmware

Flash the M5StickC-PLUS2 with UIFlow 2.0 firmware (V2.5.0 or later) using [M5Burner](https://docs.m5stack.com/en/uiflow/m5burner/intro). Make sure the Boot Option `Run main.py directly` is selected instead of the default `Show startup menu and network setup`, which would break `mpremote`. Also make sure Timezone is `GMT+9`.

### Local Timezone Support
Note that firmware comes with local timezone support (GMT+9 for Japan) which must be configured at the time of burning. There was a firmware bug (found on V2.4.3) which caused the timezone to flip-flop between GMT+9 and GMT-9 on every reboot which was resolved by upgrading to V2.5.0. This repository now assumes that utime.localtime() is reliable and hence removed the need for manual +9 hours offset in the code. If this becomes problematic for your specific device/firmware, burn with Timezone `GMT+0` -- a zero offset has no sign to flip -- and add the +9 hours manually in `ntptime.py` when setting the RTC, so that `utime.localtime()` returns JST everywhere and no other code needs to change. Note that this leaves the RTC holding JST rather than UTC, which matters for anything that assumes the epoch is UTC.

### Clone this repository

```bash
git clone https://github.com/cktse/SmartMeter.git
cd SmartMeter
```

### Dependencies

Everything needed at runtime is either bundled with the UIFlow 2.0 firmware (`M5`, `umqtt.simple`, `network`, `machine`) or included in this repository (`BP35A1.py`, `history.py`, `configsync.py`, `mqtt.py`, `charge.py`, `chargedb.py`, `ntptime.py`, `logging.py`). No `pip install` etc. to keep dependencies to a minimal. No external cloud services so all of your data stay local by default (unless you opt into Ambient -- see below).

- `ntptime.py` here is the standard Micropython module with the NTP host defaulted to `jp.pool.ntp.org` -- TODO: revert to the firmware version to reduce clutter
- `logging.py` is a simple fork of the micropython-lib logging module -- TODO: enable datetime logging; explore [micropython-ulogging](https://github.com/iabdalkader/micropython-ulogging)
- [Home Assistant](https://www.home-assistant.io) integration (optional) is built-in via MQTT broker
- [Ambient](https://ambidata.io/) is still available as an optional cloud sink -- see [Ambient (optional)](#ambient-optional) below

### Copy configuration file

```bash
cp SmartMeter.example.json SmartMeter.json
```

### Configuration

#### SmartMeter.json

Holds the Route B credential used to reach the smart meter, the contracted amperage (契約アンペア数) and meter reading day (検針日) used to work out monthly usage, and -- if you are integrating with Home Assistant -- the MQTT broker connection details.

| Name              | Description                                        | Example                                              |
| ----------------- | -------------------------------------------------- | ---------------------------------------------------- |
| wifi_ssid         | Wi-Fi SSID                                         | "XXXXXXXXXXXX" |
| wifi_password     | Wi-Fi Password                                     | "XXXXXXXXXXXX" |
| id                | Route B ID (32 characters)                         | "000000XXXXXX00000000000000XXXXXX"                   |
| password          | Route B password (12 characters)                   | "XXXXXXXXXXXX"                                       |
| contract_amperage | Contracted amperage (契約アンペア数)               | "60"                                                 |
| charge_func       | Charge calculation function, see charge.py         | "tepco"                                              |
| collect_date      | Meter reading day (検針日), fallback if no calendar | "4"                                                 |
| mqtt              | MQTT broker connection details                     | see below                                            |
| ambient           | Ambient channel details (optional)                 | {"channel_id": "XXXXX","write_key": "XXXXXXXXXXXXXXXX"} |

The `mqtt` block:

| Name             | Description                                           | Example              |
| ---------------- | ----------------------------------------------------- | -------------------- |
| server           | MQTT broker hostname or IP                            | "homeassistant.local"|
| port             | MQTT broker port                                      | "1883"               |
| user             | MQTT username                                         | "XXXXXX"             |
| password         | MQTT password                                         | "XXXXXXXXXXXXXXXXXXXX" |
| discovery_prefix | Home Assistant discovery prefix, defaults to "homeassistant" | "homeassistant" |
| config_prefix    | Topic prefix for pushed data files, defaults to "echonet/config" | "echonet/config" |

Both `mqtt` and `ambient` are optional -- drop the whole block and that publisher is simply not started, leaving the device as a standalone LCD display. If a block is present, all of its keys must be present for the device to start up.

Note that `SmartMeter.json` holds your Route B credential and MQTT password in clear text, so it is gitignored here -- only `SmartMeter.example.json` is tracked.

### Home Assistant over MQTT

This is the main reason for the fork. On startup, after the Route B session with the meter is established, the device announces itself to Home Assistant using [MQTT Discovery](https://www.home-assistant.io/integrations/mqtt/#mqtt-discovery) and then keeps publishing state -- zero-configuration on the Home Assistant side, the sensors just appear.

The meter identifies itself over ECHONET Lite with its manufacturer code (メーカーコード, EPC `8A`) and production number (製造番号, EPC `8D`), which are used to build a stable device ID of the form `smartmeter_<manufacturer_code>_<production_number>`. Because the ID is derived from the meter and not from the M5Stick, you can replace or re-flash the controller without orphaning the history in Home Assistant.

| Entity                             | Unit | device_class | state_class      | Source                                          |
| ---------------------------------- | ---- | ------------ | ---------------- | ----------------------------------------------- |
| Instantaneous Power                | W    | power        | measurement      | Instantaneous power (瞬時電力計測値, E7)        |
| Instantaneous Current (R phase)    | A    | current      | measurement      | Instantaneous current (瞬時電流計測値, E8)      |
| Instantaneous Current (T phase)    | A    | current      | measurement      | Instantaneous current (瞬時電流計測値, E8)      |
| Cumulative Energy                  | kWh  | energy       | total_increasing | Cumulative energy, normal direction (積算電力量計測値, EA) |
| Cumulative Energy (Reverse)        | kWh  | energy       | total_increasing | Cumulative energy, reverse direction (逆方向, EB) |
| Monthly Energy                     | kWh  | energy       | total            | EA minus the reading at the last meter reading day |
| Monthly Charge                     | JPY  | monetary     | total            | calculated, see charge calculation below        |
| Billing Period Start               |      | date         |                  | The last meter reading day                      |
| Last Update                        |      | timestamp    |                  | Time of the last successful meter reading       |

- R phase and T phase currents are published separately rather than summed, as single-phase three-wire (単相3線式) service splits the load across two live wires -- let Home Assistant template them if you want a single number. The on-device LCD still shows the sum for a quick glance vs. contracted amperes
- `Cumulative Energy` is the meter's own lifetime total, which is what you want to feed into the Home Assistant Energy Dashboard as a `total_increasing` source. `Monthly Energy` is derived on device from the meter reading day (検針日) and resets every billing period, so it is `total` rather than `total_increasing`
- `Cumulative Energy (Reverse)` (EB, e.g. export from solar) is declared but not populated yet -- see [Open questions / features planned](#open-questions--features-planned)
- `Last Update` only advances when a reading succeeds, so it shows how fresh the data is. A value that stops moving means the meter link or the device is down

Topics used:

```
homeassistant/sensor/smartmeter_<mfr>_<serial>/<entity>/config   # discovery, retained
echonet/smartmeter_<mfr>_<serial>/<entity>/state                 # state, retained
```

State is retained so that a restarting Home Assistant picks up the last known values immediately instead of showing `unknown` until the next publish. Discovery configs are cleared (empty retained payload) and re-published on every connect, so changes to the entity definitions in `mqtt.py` take effect on the next boot rather than leaving stale entities behind.

Publishing cadence follows the polling loop: instantaneous power and current every 10s, monthly energy / charge / cumulative energy every 60s. The Route B radio link is the bottleneck here, not MQTT -- there is little point polling the meter faster. Publishing happens inside the same `try` as the meter read, so a failed read skips the publish instead of re-sending the previous value.

If the broker connection drops, the publish helper flags the connection as down and retries on the next cycle, re-running discovery once it is back. Wi-Fi is checked (and bounced if necessary) on the same path. The intent is that a broker or Wi-Fi outage degrades the device to a local display rather than taking it down -- meter polling and the LCD keep working regardless.

`mqtt.py` can also be run standalone on the device for testing, which publishes discovery plus a set of dummy values so you can confirm the entities show up in Home Assistant before the real meter session is up.

#### Charge calculation

Given the contracted amperage (契約アンペア数) and the meter reading day (検針日), the electricity charge can be estimated reasonably well. The rate tables live in JSON and are processed by the generic calculation engine in `chargedb.py`; `charge.py` is just a thin wrapper per tariff plan, and you pick one by name via `charge_func` in `SmartMeter.json` (e.g. `"charge_func": "tepco"`).

Presets provided in `charge.py`: `tepco` (TEPCO 従量電灯B), `tokyo_gas_1` (Tokyo Gas ずっとも電気1), `tokyo_gas_1s`, `tokyo_gas_2`. Each one loads a pair of JSON files -- the tariff plan (e.g. tepco_b.json) plus adjustments (nencho_saiene.json) Total charge is the sum of:

- Base rate (基本料金) -- flat rate looked up by contracted amperage (or per-10A prorated, for plans priced that way)
- Energy rate (電力量料金) -- tiered by usage, e.g. TEPCO 従量電灯B is 120kWh / 300kWh / above
- Fuel cost adjustment (燃料費調整額, `nencho`) -- per kWh, changes monthly and is frequently negative
- Renewable energy levy (再生可能エネルギー発電促進賦課金, `saiene`) -- per kWh, changes annually in May

Because the fuel and renewable adjustments are dated, the JSON db is keyed by `YYYY-MM` with an optional `default` block; the entry for the month being billed is merged over the default. The month being billed is the month of the upcoming meter reading day: usage counted from 3 December to 4 January is the January bill and takes January's rates. This is what makes the estimate track reality across a rate change instead of drifting. Note that there may be special discount given on top which are not modeled -- the goal is a number that trends correctly, not an exact invoice.

To add your own plan, drop a JSON file next to the others following the same `basic` / `tiers` shape (potentially a new web scraper in `utils/`) and add a three-line wrapper to `charge.py`.

#### Meter reading day (検針日) calendar

The TEPCO meter reading day is not a fixed day of the month -- it varies by month and by district code (基準検針日, 1 to 5, printed on your bill). TEPCO publishes the schedule per fiscal year (年度, April to March), one page per year. The scraper now maps each column to its real calendar month and merges the current and prior year into a single `calendar.json` file indexed by `YYYY-MM`. This handles year-end rollover seamlessly without the need to cut a separate file.

```json
{"collect_base": 2, "collect_date": {"2026-12": 3, "2027-01": 5, "2027-02": 3, "2027-03": 4}, "last_updated": "..."}
```

#### History cache

The meter keeps 30-minute cumulative readings for the last 45 days. `history.py` fetches each day once, checks it, and stores it on flash under `/flash/hist/<mfr>_<serial>/YYYY-MM.bin`:

- On first start the cache works backwards through the 45 days, one request every 30 seconds (about 23 minutes). After that it makes one request a day, shortly after midnight
- The monthly energy figure takes its baseline (the reading at 00:00 on the last meter reading day) from the cache. The meter is only asked directly on the reading day itself, or on cache miss
- The cache is optional. If it fails to start or flash fills up, the display and MQTT publishing carry on as before
- `make pull` copies the files to `./hist` (this stops the app, so restart it afterwards), and `python utils/hist2csv.py hist/*/*.bin > history.csv` turns them into one row per half hour: time, raw counter, kWh and usage
- Progress is published, retained, to `echonet/smartmeter_<mfr>_<serial>/history/status`

Design notes are in `docs/spec-history-cache.md`.

#### Refreshing the tariff and calendar data

Rates and the calendar both go stale -- the fuel cost adjustment monthly, the renewable levy every May, the calendar every fiscal year (年度), when TEPCO publishes the next one. The scrapers in `utils/` pull them straight off the utility web sites; these are meant to run off device (e.g. on the Home Assistance Green)

```bash
make refresh          # runs utils/refresh.sh: scrapes all three, keeps the previous copy as old_*.json
make                  # copies the refreshed json from utils/ into the staging root
utils/refresh.sh calendar.json   # refresh one file only
```

`refresh.sh` is deliberately conservative: each JSON is only rotated out when the scraper that produced its replacement exited cleanly, so a web site redesign leaves you with stale-but-valid data rather than an empty file. A file is also left untouched when the scraper brought nothing new (same data, only a newer timestamp). It also prints a `diff -u` of what changed, which is worth eyeballing before pushing anything to the device. Edit the top of the script to match your own plan and district code (`COLLECT_BASE`).

The individual scrapers can also be run by hand from `utils/`:

```bash
python tepco_scraper.py tepco_b --nodate tepco_b.json   # rate table (--nodate: store as 'default', no rate history)
python tokyo_adj_scraper.py nencho_saiene.json new.json # fuel / renewable adjustments, merged into existing db
python tepco_kenshinbi.py 2 calendar.json new.json      # meter reading day calendar for district code 2, merged into existing calendar
```

#### Config push

The device subscribes to `echonet/config/+` and accepts a new version of any data file it is using: the calendar and the tariff files of your plan. Publish a file, retained, to the topic named after it:

```bash
mosquitto_pub -h <broker> -u <user> -P <pass> -t echonet/config/calendar.json -r -f utils/calendar.json
```

- A file is checked before it replaces anything: a tariff file by a trial charge calculation, a calendar by its structure. A file that fails stays out, and the one in use is untouched
- An identical file costs nothing, so publishing the same content again is harmless
- The result for each file (`ok`, `unchanged` or `rejected: <why>`) is published, retained, to `echonet/smartmeter_<mfr>_<serial>/config/status`
- The broker's copy wins: the device takes whatever is retained there at every connect, so once you publish a file, change it by publishing and not by `make push`
- `SmartMeter.json` is never accepted

To have Home Assistant refresh and publish the files every week, copy the scripts over and load the package:

```bash
make deploy-ha HA=<user>@homeassistant.local:<config>/smartmeter
```

`utils/smartmeter_package.example.yaml` is the package, and its header has the install steps. Settings for your own machine (`HA`, an `scp` key) go in a `local.mk` beside the Makefile, which git ignores. Design notes are in `docs/spec-ota-config.md`.

#### Ambient (optional)

The original project's [Ambient](https://ambidata.io/) integration is still in place for anyone who wants a hosted chart without running Home Assistant. Set the `ambient` block in `SmartMeter.json` and download the module:

```bash
curl -o ambient.py https://raw.githubusercontent.com/AmbientDataInc/ambient-python-lib/master/ambient.py
```

Data is sent every 30s, i.e. 2,880 times a day, under Ambient's limit of 3,000:

| Name   | Unit | Description                                                    |
| ------ | ---- | -------------------------------------------------------------- |
| data 1 | A    | Instantaneous current (瞬時電流計測値, E8) -- R + T summed      |
| data 2 | W    | Instantaneous power (瞬時電力計測値, E7)                        |
| data 3 | kWh  | Energy used this billing period, since the last 検針日 (EA)     |
| data 4 | JPY  | Estimated charge for this billing period                        |

## Install

Copy the required files onto the M5StickC-PLUS2. Under UIFlow 2.0, scripts placed in `/flash/apps/` show up in the boot menu. The Makefile drives everything over [mpremote](https://docs.micropython.org/en/latest/reference/mpremote.html):

```bash
make refresh          # run web scrapers to refresh json files in utils/
make                  # copy json files from utils/ into staging
make connect          # serial REPL (^C to break out of boot, ^] to exit mpremote)
make push             # copy config + modules + app from staging to the device
make pull             # copy the history cache from the device into ./hist
make deploy-ha        # copy the refresh scripts to the Home Assistant host
make run              # run apps/SMM.py from staging, without installing
```

`make connect` uses a hardcoded serial device path -- adjust it to whatever your board enumerates as.

What ends up where:

/flash/apps/

- SMM.py

/flash/

- BP35A1.py
- history.py
- configsync.py
- mqtt.py
- charge.py
- chargedb.py
- ntptime.py
- logging.py
- SmartMeter.json
- tepco_b.json (or whichever tariff your `charge_func` loads)
- nencho_saiene.json
- calendar.json (meter reading day calendar)
- ambient.py (only if using Ambient)

/flash/hist/ is created by the device for the history cache.

## Testing

The tests run under ordinary Python on your computer. The MicroPython modules (`machine`, `utime`, `M5` and so on) are replaced by stand-ins, and the meter is replayed from conversations recorded off a real device.

```bash
make test             # run all tests
make baseline         # regenerate the expected results, review the diff before committing
```

To summarise a console log captured from the device (requests per property, failed sends, timeouts, missed polling cycles):

```bash
python utils/loganalyze.py smm.log --fast-epc E7 --slow-epc EA
```

Console logs contain your Route B credential, so keep them out of git.

## Debug

Logs are emitted at DEBUG level. Connect to the M5StickC serial console to watch what the device is doing:

```bash
make connect
make run
```

Useful things to look for on the console:

- `BP35A1 config:` / `Connected. BP35A1 info:` -- the Route B session came up (scan can take a couple of minutes on first join)
- `MQTT config:` -- broker details as actually parsed from `SmartMeter.json`
- `Discovery:` lines -- one per entity announced to Home Assistant
- `collect_date:` -- the meter reading day list in use, i.e. whether the calendar file was found
- `History cache:` -- how many of the last 45 days are stored, and how many are still missing
- `Config [...]` -- the result of each data file pushed over MQTT

On the broker side, `mosquitto_sub -h <broker> -u <user> -P <pass> -t 'echonet/#' -v` is the quickest way to confirm state is flowing independently of Home Assistant.

## Open questions / features planned

- **Reverse direction (逆方向, EB) cumulative energy** -- the `Cumulative Energy (Reverse)` entity is declared in `mqtt.py` but never published. `BP35A1.monthly_power()` only reads EA; EB needs to be read and, more interestingly, factored into the monthly total for a household with solar. No solar here to test against
- **Surviving a Wi-Fi outage** -- `checkWiFi()` bounces the interface and gives up gracefully, and the periodic watchdog timer is currently commented out because a reboot mid-session costs a slow Route B re-join. Meter polling and the LCD should keep working indefinitely without a network; this has not been properly soak tested
- **Manufacturer code lookup** -- `MANUFACTURERS` in `mqtt.py` only maps a handful of codes (the full list is defined by the ECHONET consortium and is too big to carry on device). Unknown codes fall back to the raw hex, which works but reads badly in Home Assistant. Send a PR if your meter's maker is missing
- **Logging in `mqtt.py`** -- still uses bare `print()` rather than the logger, so MQTT chatter cannot be filtered by log level
- **Hourly usage** -- the 30-minute history is now stored on the device, but `CalcCharge.calc_charge()` still takes a single total. Time-of-use plans need the charge calculation to use it
- **History export over MQTT** -- publishing the month files so they can be pulled without stopping the device. Designed, on hold
- **Device logs in Home Assistant** -- the log is only visible over USB. Publishing warnings and errors to an MQTT topic is the likely route
- **Billing period end** -- only the start is published. The end needs the next reading day, which in December is in the following year's calendar
- **Start-up needs NTP** -- the device will not start while it cannot reach the time server, although the board has a real-time clock
- **Polling loop timing** -- a block only runs if the loop happens to check the clock on the exact second, so a slow request can make it skip a cycle
- **BP35C1-J11 support** -- the driver is written against BP35A1's SK command set. The newer module is close but not identical, and is untested here

## Credit

- [miyaichi/SmartMeter](https://github.com/miyaichi/SmartMeter) -- the original project this is forked from

- [M5StickC で家庭用スマートメーターをハックする！](https://kitto-yakudatsu.com/archives/7206)

- [B ルートやってみた - スカイリー・ネットワークス](http://www.skyley.com/products/b-route.html)

- [特定省電力無線モジュール BP35A1 スタートガイド](https://micro.rohm.com/jp/download_support/wi-sun/data/other/bp35a1-startguide_v150.pdf)

- [BP35A1 コマンドリファレンスマニュアル（SE 版）](https://rabbit-note.com/wp-content/uploads/2016/12/50f67559796399098e50cba8fdbe6d0a.pdf)

- [ECHONET 規格書 Version 3.21 （日本語版）/ APPENDIX ECHONET 機器オブジェクト詳細規定](https://echonet.jp/spec_g/#standard-02)

- [Home Assistant MQTT Discovery](https://www.home-assistant.io/integrations/mqtt/#mqtt-discovery)

#
# SMM.py  –  Smart Meter Monitor for M5StickC Plus2
# UIFlow 2.x  (import M5 / from M5 import *)
#
# Display object  : M5.Lcd  (aliased as Display via "from M5 import *")
#   • M5.Lcd and Display refer to the same M5GFX object.
#   • Font constants: M5.Lcd.FONTS.DejaVu9 / DejaVu12 / DejaVu18 / DejaVu24
#   • Key drawing calls used here:
#       Display.setFont(M5.Lcd.FONTS.DejaVuXX)
#       Display.setTextColor(fgcolor=0xRRGGBB, bgcolor=0xRRGGBB)
#       Display.setCursor(x, y)
#       Display.getCursor() -> (x,y)
#       Display.print(text)
#       Display.textWidth(text)          – pixel width with current font
#       Display.fillRect(x, y, w, h, color)
#       Display.setRotation(r)           – 1=landscape, 3=landscape-flip
#       Display.clear(color)
#

import M5
from M5 import *          # exports: Display, BtnA, BtnB, Widgets, …
import machine
import ujson
import utime
import ntptime
import network
import logging
import charge
from BP35A1 import BP35A1, last_collect_day
##from mock_BP35A1 import BP35A1

# ---------------------------------------------------------------------------
# Global variables
# ---------------------------------------------------------------------------
level        = logging.DEBUG   # Log level
bp35a1       = None            # BP35A1 object
config       = {}              # Configuration dict
rotation     = 1               # 1=LANDSCAPE  3=LANDSCAPE_FLIP  (M5GFX)
logger       = None            # Logger object
logger_name  = 'SMM'           # Logger name
ambient_client = None          # Ambient instance
mqtt_client  = None            # MQTT client instance
_mqtt_connected = False
max_retries  = 30              # Maximum consecutive failures before reset
_wifi_sta    = None            # WLAN STA interface
calendar_file = '/flash/calendar.json'   # 検針日カレンダー
collect_default = None         # Fixed meter reading day from SmartMeter.json
collect_year = None            # Year the collect_date list was built for
hist         = None            # History cache, optional: the app runs without it
config_sync  = None            # Config push over MQTT, optional: the app runs without it
config_prefix = 'echonet/config'   # Topic prefix of the pushed data files (mqtt.config_prefix)

# ---------------------------------------------------------------------------
# Colormap (tab10) — identical to original
# ---------------------------------------------------------------------------
colormap = (
    0x1f77b4,  # tab:blue
    0xff7f0e,  # tab:orange
    0x2ca02c,  # tab:green
    0xd62728,  # tab:red
    0x9467bd,  # tab:purple
    0x8c564b,  # tab:brown
    0xe377c2,  # tab:pink
    0x7f7f7f,  # tab:gray
    0xbcbd22,  # tab:olive
    0x17becf,  # tab:cyan
)
bgcolor = 0x000000   # Background color
uncolor = 0xa9a9a9   # Label / unit color
color1  = colormap[0]  # Instantaneous value color (blue)
color2  = colormap[1]  # Monthly total color        (orange)

# ---------------------------------------------------------------------------
# Font helpers
#
# UIFlow 2 font constants (confirmed from official docs):
#   M5.Lcd.FONTS.DejaVu9   ≈  9 px tall
#   M5.Lcd.FONTS.DejaVu12  ≈ 12 px tall
#   M5.Lcd.FONTS.DejaVu18  ≈ 18 px tall
#   M5.Lcd.FONTS.DejaVu24  ≈ 24 px tall
#
# These replace the UIFlow-1 lcd.FONT_DefaultSmall / lcd.FONT_Ubuntu /
# lcd.FONT_DejaVu24 constants.
# ---------------------------------------------------------------------------
# Convenience aliases – resolved lazily at runtime once M5.begin() has run
def _FONT_TINY():   return M5.Lcd.FONTS.DejaVu12
def _FONT_SMALL():  return M5.Lcd.FONTS.DejaVu18
def _FONT_MEDIUM(): return M5.Lcd.FONTS.DejaVu24
def _FONT_LARGE():  return M5.Lcd.FONTS.DejaVu40

# Approximate pixel heights (used for manual layout arithmetic)
_H_SMALL  = 18
_H_MEDIUM = 24
_H_LARGE  = 40

# M5StickC Plus2 screen in landscape: 240 x 135 px
_SCREEN_W = 240
_SCREEN_H = 135

# ---------------------------------------------------------------------------
# Button A callback – flip screen orientation
# ---------------------------------------------------------------------------
def _btnA_pressed(_):
    global rotation
    rotation = 3 if rotation == 1 else 1
    Display.setRotation(rotation)
    Display.clear(bgcolor)
    if logger:
        logger.info('Set screen rotation: %d', rotation)

# ---------------------------------------------------------------------------
# Wi-Fi helpers  (replaces UIFlow-1 wifiCfg module)
# ---------------------------------------------------------------------------
def _wifi_init():
    """Activate the STA interface and associate using the credentials in
    SmartMeter.json (no dependency on what was stored in NVS at burn time)"""
    global _wifi_sta
    if not _wifi_sta:
        _wifi_sta = network.WLAN(network.STA_IF)
    _wifi_sta.active(True)
    _wifi_sta.connect(config['wifi_ssid'], config['wifi_password'])

def _wifi_is_connected():
    return _wifi_sta and _wifi_sta.isconnected()

def checkWiFi():
    logger.debug('checkWifi: status=%s connected=%s', _wifi_sta.status(), _wifi_sta.isconnected())

    """Non-blocking by design to allow sensor to continue to function even when wifi is down"""
    if _wifi_is_connected():
        return True

    # Toggling active() is not enough to reconnect: the association used to be
    # re-established by the UIFlow 2 startup code from the credentials in NVS.
    # With Boot Option `Run main.py directly` and the credentials in
    # SmartMeter.json, connect() has to be re-issued here.
    status = _wifi_sta.status()
    if status == network.STAT_CONNECTING:
        logger.info('Wi-Fi is connecting (status %s) - let it finish', status)
        return False  # association already under way, let it finish

    logger.warning('Wi-Fi lost (status %s) - attempting reconnect', status)
    try:
        _wifi_sta.connect(config['wifi_ssid'], config['wifi_password'])
    except OSError as e:
        # Driver refuses while busy or wedged; bounce the interface and let the
        # next call re-issue connect()
        logger.warning('Wi-Fi connect() failed: %s - bouncing interface', e)
        _wifi_sta.active(False)
        utime.sleep_ms(500)
        _wifi_sta.active(True)
    return False

def publish_MQTT(values):
    global _mqtt_connected
    try:
        checkWiFi()  # MQTT depends on WiFi, obviously...

        if not _mqtt_connected:
            mqtt_client.mqtt.connect()
            utime.sleep(1)
            if config_sync:
                # subscribe for pushed config files
                try:
                    mqtt_client.mqtt.subscribe(config_prefix + '/+')
                except Exception as e:
                    logger.warning('Config push not available: %s', e)
            mqtt_client.publish_discovery()
            _mqtt_connected = True

        mqtt_client.publish_many(values)

    except OSError as e:
        logger.warning('MQTT connection failed, will try to re-connect: %s', e)
        _mqtt_connected = False

# ---------------------------------------------------------------------------
# Meter reading day (検針日) calendar
# ---------------------------------------------------------------------------
def load_collect_date(year):
    """Meter reading days for `year` as the 13-element list the driver uses:
    index 1-12 are its months, index 0 is December of the year before."""
    # calendar.json is keyed by month, e.g. {'2026-12': 3, '2027-01': 5}
    keys = ['{:04d}-12'.format(year - 1)]
    keys += ['{:04d}-{:02d}'.format(year, month) for month in range(1, 13)]
    try:
        with open(calendar_file) as f:
            calendar = ujson.load(f)['collect_date']
        # a month the calendar does not have takes the fixed day
        collect_date = [int(calendar.get(key, collect_default)) for key in keys]
        logger.info('calendar file %s loaded', calendar_file)
    except Exception as e:
        # a missing or broken calendar is not fatal: every month then takes the fixed day
        logger.warning('calendar file %s not usable: %s', calendar_file, e)
        collect_date = [int(collect_default)] * 13
    logger.info('collect_date for %d: %s', year, collect_date)
    return collect_date

def accept_calendar(name, path):
    """Config push: a candidate calendar file at path. Raises if it cannot be used.
    Otherwise the reading days are rebuilt, once the candidate has taken the calendar's place."""
    global collect_year
    with open(path) as f:
        collect_date = ujson.load(f)['collect_date']
    for key, day in collect_date.items():
        month = int(key[5:])                        # raises on a key that is not YYYY-MM
        if len(key) != 7 or key[4] != '-' or not key[:4].isdigit() or not 1 <= month <= 12 \
                or not isinstance(day, int) or not 1 <= day <= 28:
            raise ValueError('bad reading day %s: %s' % (key, day))
    collect_year = None                             # no year matches: the 60 s block rebuilds the list

def utc_now():
    """The time now as Home Assistant reads a timestamp ISO 8601 in UTC."""
    return '%04d-%02d-%02dT%02d:%02d:%02d+00:00' % utime.gmtime()[:6]

def billing_month(collect_date):
    """(year, month) whose rates apply to the usage being counted: the month of the upcoming reading day."""
    (year, month, _) = last_collect_day(collect_date)
    return (year + month // 12, month % 12 + 1)    # one month after the last reading day

# ---------------------------------------------------------------------------
# Status / progress display
# ---------------------------------------------------------------------------
def status(message):
    logger.debug('STATUS: ' + message)
    """One-line status string centred in the middle of the screen."""
    x, y, w, h = 3, 34, 154, _H_SMALL + 2
    Display.fillRect(x, y, w, h, bgcolor)
    if logger:
        logger.info(message)
    Display.setFont(_FONT_SMALL())
    Display.setTextColor(fgcolor=uncolor, bgcolor=bgcolor)
    tw = Display.textWidth(message)
    Display.setCursor(x + max(0, (w - tw) // 2), y)
    Display.print(message)


def progress(percent):
    """Horizontal progress bar at the bottom of the screen."""
    w  = _SCREEN_W
    h  = _SCREEN_H
    bw = (w - 6) * percent // 100
    Display.fillRect(3,      h - 12, bw,          12, color1)
    Display.fillRect(3 + bw, h - 12, w - 6 - bw,  12, bgcolor)
    Display.setFont(_FONT_TINY())
    Display.setTextColor(fgcolor=uncolor, bgcolor=bgcolor)
    label = '{}%'.format(percent)
    tw = Display.textWidth(label)
    Display.setCursor((w - tw) // 2, h - 10)
    Display.print(label)

# ---------------------------------------------------------------------------
# Instantaneous readings
# ---------------------------------------------------------------------------
def instantaneous_amperage(amperage):
    """Current amperage – top-left """
    x, y, w, h = 3, 3, 113, 47
    Display.fillRect(x, y, w, h, bgcolor)

    # Large numeric value
    amp_str = str(int(amperage))
    Display.setFont(_FONT_LARGE())            # DejaVu40
    Display.setTextColor(fgcolor=color1, bgcolor=bgcolor)
    tw = Display.textWidth(amp_str)
    Display.setCursor(x + 51 - tw, y + 5)
    Display.print(amp_str)

    # 'A' unit suffix (small, baseline-aligned)
    Display.setFont(_FONT_SMALL())            # DejaVu18
    Display.setTextColor(fgcolor=uncolor, bgcolor=bgcolor)
    Display.setCursor(Display.getCursor()[0], y + (h - _H_SMALL))
    Display.print('A')

    # Contract amperage (medium size)
    contract_str = str(int(config['contract_amperage']))
    Display.setFont(_FONT_MEDIUM())           # DejaVu24
    Display.setTextColor(fgcolor=uncolor, bgcolor=bgcolor)
    Display.setCursor(x + 65, y + (h - _H_MEDIUM))
    Display.print(contract_str)

    # 'A' suffix for contract value
    Display.setFont(_FONT_SMALL())
    Display.setCursor(Display.getCursor()[0], y + (h - _H_SMALL))
    Display.print('A')


def instantaneous_power(power_kw):
    """Instantaneous power – top-right """
    x, y, w, h = 116, 3, 124, 47
    Display.fillRect(x, y, w, h, bgcolor)

    pw_str = str(int(power_kw))
    Display.setFont(_FONT_LARGE())
    Display.setTextColor(fgcolor=color1, bgcolor=bgcolor)
    tw = Display.textWidth(pw_str)
    # Right-align, reserving ~20 px for 'kW' suffix
    Display.setCursor(x + w - 20 - tw, y + 5)
    Display.print(pw_str)

    Display.setFont(_FONT_SMALL())
    Display.setTextColor(fgcolor=uncolor, bgcolor=bgcolor)
    Display.setCursor(Display.getCursor()[0], y + (h - _H_SMALL))
    Display.print('W')

# ---------------------------------------------------------------------------
# Monthly readings
# ---------------------------------------------------------------------------
def collect_range(collect, update):
    """Billing-period date range centred below the top strip."""
    x, y, w, h = 3, 50, 237, 25
    Display.fillRect(x, y, w, h, bgcolor)

    s = '{}~{}'.format(collect[5:10], update[5:10])
    Display.setFont(_FONT_SMALL())
    Display.setTextColor(fgcolor=uncolor, bgcolor=bgcolor)
    tw = Display.textWidth(s)
    Display.setCursor(x + (w - tw) // 2, y + 5)
    Display.print(s)


def monthly_power(power_kwh):
    """Monthly energy total – lower-left """
    x, y, w, h = 3, 75, 107, 60
    Display.fillRect(x, y, w, h, bgcolor)

    kwh_str = str(int(power_kwh))
    Display.setFont(_FONT_LARGE())
    Display.setTextColor(fgcolor=color2, bgcolor=bgcolor)
    tw = Display.textWidth(kwh_str)
    Display.setCursor(x + w - tw - 15, y + 5)
    Display.print(kwh_str)

    Display.setFont(_FONT_SMALL())
    Display.setTextColor(fgcolor=uncolor, bgcolor=bgcolor)
    tw2 = Display.textWidth('kWh')
    Display.setCursor(x + w - tw2 - 15, y + 40)
    Display.print('kWh')


def monthly_fee(fee):
    """Estimated monthly electricity cost – lower-right."""
    x, y, w, h = 110, 75, 130, 60
    Display.fillRect(x, y, w, h, bgcolor)

    fee_str = str(int(fee))
    Display.setFont(_FONT_LARGE())
    Display.setTextColor(fgcolor=colormap[1], bgcolor=bgcolor)
    tw = Display.textWidth(fee_str)
    Display.setCursor(x + w - tw, y + 5)
    Display.print(fee_str)

    Display.setFont(_FONT_SMALL())
    Display.setTextColor(fgcolor=uncolor, bgcolor=bgcolor)
    tw2 = Display.textWidth('Yen')
    Display.setCursor(x + w - tw2, y + 40)
    Display.print('Yen')

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
if __name__ == '__main__':
    try:
        # -- Initialise M5 hardware (display, buttons, power, IMU ...) -------
        M5.begin()

        # -- Logger -----------------------------------------------------------
        logger = logging.getLogger(logger_name)
        logger.setLevel(logging.DEBUG)

        # -- Display ----------------------------------------------------------
        Display.setRotation(rotation)          # 1 = landscape
        Display.clear(bgcolor)
        Display.setFont(_FONT_SMALL())
        Display.setTextColor(fgcolor=0xFFFFFF, bgcolor=bgcolor)

        # -- Button A: flip orientation ---------------------------------------
        # UIFlow 2 button API:
        #   BtnA.setCallback(type=BtnA.CB_TYPE.WAS_PRESSED, cb=function)
        BtnA.setCallback(type=BtnA.CB_TYPE.WAS_PRESSED, cb=_btnA_pressed)

        # -- Load configuration -----------------------------------------------
        status('Load configuration')
        config_file = '/flash/SmartMeter.json'
        with open(config_file) as f:
            config = ujson.load(f)
        for key in ('id', 'password', 'contract_amperage',
                    'wifi_ssid', 'wifi_password',
                    'collect_date', 'charge_func'):
            if key not in config:
                raise Exception(f'{key} is not defined in SmartMeter.json')

        if 'ambient' in config:
            for key in ('channel_id', 'write_key'):
                if key not in config['ambient']:
                    raise Exception(f'ambient.{key} is not defined in SmartMeter.json')

        if 'mqtt' in config:
            for key in ('server', 'port', 'user', 'password'):
                if key not in config['mqtt']:
                    raise Exception(f'mqtt.{key} is not defined in SmartMeter.json')

        # 検針日カレンダーから今年の検針日リストを作る (カレンダーに無い月は SmartMeter.json の collect_date)
        collect_default = config['collect_date']
        collect_year = utime.localtime()[0]
        config['collect_date'] = load_collect_date(collect_year)

        # -- Wi-Fi ------------------------------------------------------------
        status('Connecting Wi-Fi')
        _wifi_init()
        for _t in range(30):
            if checkWiFi():
                break
            utime.sleep(1)
        if not _wifi_is_connected():
            raise Exception('Cannot connect to WiFi.')

        # -- NTP time sync ----------------------------------------------------
        status('Set Time')
        ntptime.settime()
        logger.info('utime.localtime after ntptime.settime: %s', utime.localtime())

        # -- Create objects ---------------------------------------------------
        status('Create objects')
        bp35a1 = BP35A1(
            config['id'],
            config['password'],
            int(config['contract_amperage']),
            config['collect_date'],
            progress_func=progress,
            logger_name=logger_name,
        )
        logger.info('BP35A1 config: (%s, %s, %s, %s)',
                    config['id'], config['password'],
                    config['contract_amperage'], config['collect_date'])

        # Renamed to avoid shadowing the imported `charge` module
        charge_func = eval('charge.{}'.format(config['charge_func']))
        logger.info('charge function: %s', charge_func.__name__)

        # One charge calculation before the loop: it shows whether the tariff files are usable, and after it
        # the calculator knows which files it uses, which are the ones config push accepts
        try:
            charge_func(config['contract_amperage'], 0, billing_month(config['collect_date']))
        except Exception as e:
            logger.exception(e)

        if 'ambient' in config:
            import ambient
            ambient_client = ambient.Ambient(
                config['ambient']['channel_id'],
                config['ambient']['write_key'],
            )
            logger.info('Ambient config: (%s, %s)',
                        config['ambient']['channel_id'],
                        config['ambient']['write_key'])

        # -- Connect to Smart Meter -------------------------------------------
        status('Connecting SmartMeter')
        (channel, pan_id, mac_addr, lqi) = bp35a1.open()
        logger.info('Connected. BP35A1 info: (%s, %s, %s, %s)',
                    channel, pan_id, mac_addr, lqi)

        # -- Optionally setup MQTT ---------------------------------------
        if 'mqtt' in config:
            from mqtt import BRouteMQTTClient
            from umqtt.simple import MQTTClient
            from machine import unique_id
            from ubinascii import hexlify

            client_id = "bp35a1_" + hexlify(unique_id()).decode()
            mqtt = MQTTClient(
                client_id=client_id,
                server=config['mqtt']['server'],
                port=config['mqtt']['port'],
                user=config['mqtt']['user'],
                password=config['mqtt']['password']
            )
            mqtt_client = BRouteMQTTClient(
                mqtt=mqtt,
                manufacturer_code=bp35a1.manufacturer_code,
                production_number=bp35a1.production_number,
                discovery_prefix=config['mqtt'].get('discovery_prefix', 'homeassistant')
            )
            logger.info('MQTT config: (%s, %s, %s, %s)',
                        mqtt.client_id,
                        mqtt.server,
                        mqtt.port,
                        mqtt.user)

            # -- Config push ------------------------------------------------------
            # Optional: if it cannot be set up the app carries on without it
            try:
                from configsync import ConfigSync
                # which files may be pushed, and what checks each one: the calendar, and the calculator's files
                rules = {calendar_file.rsplit('/', 1)[-1]: accept_calendar}
                for name in charge._db.json_files:
                    rules[name] = lambda name, path: charge._db.accept(name, path, config['contract_amperage'])
                config_sync = ConfigSync(rules)
                mqtt.set_callback(config_sync.receive)
                config_prefix = config['mqtt'].get('config_prefix', config_prefix)
            except Exception as e:
                logger.exception(e)
                config_sync = None

        # -- History cache ----------------------------------------------------
        # Optional: if it cannot be loaded or set up the app carries on without it
        try:
            from history import History
            hist = History(bp35a1.history_power,
                           '%s_%s' % (bp35a1.manufacturer_code, bp35a1.production_number))
            logger.info('History cache: %s', hist.status())
            bp35a1.history = hist.get      # the monthly figure takes the reading day from the cache
        except Exception as e:
            logger.exception(e)
            hist = None

        # -- Monitoring loop --------------------------------------------------
        status('Start monitoring')
        amperage  = power_kw = power_kwh = cumulative_kwh = amount = 0
        update    = collect = 'YYYY-MM-DD hh:mm:ss'
        retries   = 0
        t         = 0

        while retries < max_retries:
            # Process button callbacks and internal UIFlow 2 housekeeping
            M5.update()

            # Every 10 s – instantaneous readings
            if t % 10 == 0:
                try:
                    (update, power_kw, amperage_r, amperage_t) = bp35a1.instantaneous()
                    amperage = amperage_r + amperage_t
                    instantaneous_amperage(amperage)  # TODO: r+t logic is technically incorrect
                    instantaneous_power(power_kw)

                    if mqtt_client:
                        publish_MQTT({
                            "power":power_kw,
                            "current_r":amperage_r,
                            "current_t":amperage_t,
                            "last_update":utc_now()
                        })
                    retries = 0
                except Exception as e:
                    logger.exception(e)
                    retries += 1

            # Every 60 s – monthly totals
            if t % 60 == 0:
                try:
                    # a new year needs a new list, for the app and for the driver
                    if utime.localtime()[0] != collect_year:
                        collect_year = utime.localtime()[0]
                        config['collect_date'] = bp35a1.collect_date = load_collect_date(collect_year)
                    (collect, power_kwh, cumulative_kwh) = bp35a1.monthly_power()
                    amount = charge_func(config['contract_amperage'], power_kwh, billing_month(config['collect_date']))
                    collect_range(collect, update)
                    monthly_power(power_kwh)
                    monthly_fee(amount)

                    if mqtt_client:
                        publish_MQTT({
                            "monthly_energy":power_kwh,
                            "monthly_charge":amount,
                            "cumulative_energy":cumulative_kwh,
                            "billing_start":collect[:10]
                        })
                    retries = 0
                except Exception as e:
                    logger.exception(e)
                    retries += 1

            # Every 30 s – send to Ambient
            if t % 30 == 0:
                try:
                    if ambient_client:
                        checkWiFi()
                        result = ambient_client.send({
                            'd1': amperage,
                            'd2': power_kw,
                            'd3': power_kwh,
                            'd4': amount,
                        })
                        if result.status_code != 200:
                            raise Exception(
                                'ambient.send() failed, status: %s'
                                % result.status_code)
                        retries = 0
                except Exception as e:
                    logger.exception(e)
                    retries += 1

            # History cache – at most one request to the meter, when one is due.
            # An error here must not disturb the monitoring above.
            if hist:
                try:
                    event = hist.step()
                    if event:
                        logger.info('History %s: %s', event, hist.status())
                        if mqtt_client and _mqtt_connected:
                            mqtt_client.mqtt.publish('echonet/%s/history/status' % mqtt_client.device_id,
                                                     ujson.dumps(hist.status()), retain=True)
                except Exception as e:
                    logger.exception(e)

            # Config push – take a data file waiting on the MQTT socket, then check and apply what has arrived.
            # An error here must not disturb the monitoring above.
            if config_sync and _mqtt_connected:
                try:
                    mqtt_client.mqtt.check_msg()
                    handled = config_sync.step()
                    if handled:
                        logger.info('Config %s', handled)
                        mqtt_client.mqtt.publish('echonet/%s/config/status' % mqtt_client.device_id,
                                                 ujson.dumps(config_sync.results), retain=True)
                except OSError as e:
                    logger.warning('MQTT connection failed, will try to re-connect: %s', e)
                    _mqtt_connected = False
                except Exception as e:
                    logger.exception(e)

            # Every 1 h – keep-alive ping and NTP re-sync for RTC drift
            if t % 3600 == 0:
                bp35a1.skPing()
                try:
                    ntptime.settime()
                except Exception as e:
                    # non-fatal here, unlike at start up: the clock is already set
                    logger.warning('NTP re-sync failed: %s', e)

            utime.sleep(1)
            t = utime.time()

    except (Exception, KeyboardInterrupt) as e:
        try:
            from utility import print_error_msg
            print_error_msg(e)
        except ImportError:
            print('ERROR:', e)
    finally:
        machine.reset()


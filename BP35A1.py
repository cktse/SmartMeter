import logging
import machine
import utime

# global variables

logger = None

# decorator


def iofunc(func):
    def wrapper(obj, *args):
        if (args):
            logger.debug('> %s', args[0].strip())
        response = func(obj, *args)
        if (response):
            logger.debug('< %s', response.decode().strip())
        # utime.sleep(0.5)
        return response

    return wrapper


def skfunc(func):
    def wrapper(obj, *args, **kwds):
        logger.debug('%s', func.__name__)
        # utime.sleep(0.5)
        response = func(obj, *args, **kwds)
        if response:
            logger.info('%s: Succeed', func.__name__)
        else:
            logger.error('%s: Failed', func.__name__)
        # utime.sleep(0.5)
        return response

    return wrapper


def propfunc(func):
    def wrapper(obj, *args, **kwds):
        logger.info('%s: %s', func.__name__, args)
        response = func(obj, *args, **kwds)
        logger.info('%s: %s', func.__name__, response)
        # utime.sleep(0.5)
        return response

    return wrapper


# date time function　　[y, m, d] の曜日を求める 0 = 日曜日　｛未使用｝
def day_of_week(y, m, d):
    t = (0, 3, 2, 5, 0, 3, 5, 1, 4, 6, 2, 4)
    if m < 3:
        y -= 1
    return (y + y // 4 - y // 100 + y // 400 + t[m - 1] + d) % 7


#　[y, m, d] が、1月1日から何日目かを求める
def days_of_year(y, m, d):
    t = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)
    if m > 2 and (y % 4 == 0) and (y % 100 == 0 or y % 400 != 0):
        d += 1
    return sum(t[:m - 1]) + d


def strftime(tm, *, fmt='{:04d}-{:02d}-{:02d} {:02d}:{:02d}:{:02d}'):
    (year, month, mday, hour, minute, second) = tm[:6]
    return fmt.format(year, month, mday, hour, minute, second)


# 直近の検針日 collect_date からの経過日数を求める
def days_after_collect(collect_date):
    (year, month, today) = utime.localtime()[:3]
    days1 = days_of_year(year, month, today)  # days1 1月1日からの経過日数
    if today < collect_date[month] :    # 今日が今月の検針日より前なら
        mday = collect_date[month - 1]      # 起点は前月の検針日
        if month == 1 :                     # 検針日より前かつ1月なら
            return 31 - mday + today        # 検針日からの経過日数を返す
        else :                              # 検針日より前で1月以外なら
            days2 = days_of_year(year, month - 1, mday) # 前月検針日の経過日数
    else :                              # 今日が今月の検針日以後なら
        mday = collect_date[month]          # 起点は当月の検針日
        days2 = days_of_year(year, month, mday) # 今月検針日の経過日数
    return days1 - days2  # [今日 - 直近検針日] を返す


def last_collect_day(collect_date):
    (year, month, today) = utime.localtime()[:3]  # 今日の日付 today を求める
    if today < collect_date[month]:               # 今日が今月の検針日より前なら
        day = collect_date[month - 1]               #     起点は前月の検針日
        if month == 1:                            #     （検針日より前かつ）1月なら
            year -= 1                             #         直近検針日は前年
            month = 12                            #         直近検針日は12月
        else:                                     #     （検針日より前）かつ1月以外なら
            month -= 1                            #         直近検針日は前月
    else:                                         # 今日が今月の検針日以後なら
        day = collect_date[month]                 #     起点は当月の検針日
    return (year, month, day)                     # 直近の検針日を返す

class BP35A1:
    def __init__(self,
                 id,
                 password,
                 contract_amperage,
                 collect_date,
                 *,
                 progress_func=None,
                 logger_name=__name__):
        global logger
        logger = logging.getLogger(logger_name)
        # TODO: debug 
        logger.setLevel(logging.DEBUG)

        self.progress = progress_func if progress_func else lambda _: None

        # Wi-SUN HAT rev2.0 GPIO for UART rx changed to 26 (rev1.0 was 36)
        ##self.uart = machine.UART(1, tx=0, rx=36)
        self.uart = machine.UART(1, tx=0, rx=26)
        self.uart.init(115200, bits=8, parity=None, stop=1, timeout=2000)

        self.id = id
        self.password = password
        self.contract_amperage = int(contract_amperage)
        self.collect_date = collect_date if isinstance(collect_date, list) else [int(collect_date)]*13

        self.channel = None
        self.pan_id = None
        self.mac_addr = None
        self.lqi = None

        self.ipv6_addr = None
        self.power_coefficient = None
        self.power_unit = None
        self.manufacturer_code = None
        self.production_number = None

        self.timeout = 60
        self.tid = 0  # ECHONET Lite TID, incremented per request
        self.history = None  # optional lookup set by the app: history(date) -> that day's 48 counters, or None

    def next_tid(self):
        self.tid = (self.tid + 1) & 0xFFFF
        return self.tid

    def drain(self):
        """
        Discard whatever is left in the UART buffer from an earlier exchange,
        so a stale frame cannot be mistaken for the response we are about to
        wait for.
        """
        while self.uart.any():
            logger.debug('drain: %s', self.uart.readline())

    def flush(self):
        utime.sleep(0.5)
        while self.uart.any():
            _ = self.uart.read()
        self.uart.write('\r\n')
        utime.sleep(0.5)

    def need_scan(self):
        return not (self.channel and self.pan_id and self.mac_addr
                    and self.lqi)

    def reset_scan(self):
        self.channel = self.pan_id = self.mac_addr = self.lqi = None

    @iofunc
    def readln(self):
        s = utime.time()
        while utime.time() - s < self.timeout:
            if self.uart.any():
                return self.uart.readline()
        raise Exception('BP35A1.readln() timeout.')

    @iofunc
    def write(self, data):
        self.uart.write(data)

    @iofunc
    def writeln(self, data):
        self.uart.write(data + '\r\n')

    def exec_command(self, cmd, arg=''):
        self.writeln(cmd + arg)
        return self.wait_for_ok()

    @skfunc
    def skInit(self):
        if not (self.exec_command('SKRESET') and self.exec_command('SKSREG SFE 0')):
            return False

        # ERXUDPデータ表示形式の確認 (ROPT): 'OK 01' = 16進ASCII表示, 'OK 00' = バイナリ表示
        self.writeln('ROPT')
        while True:
            ln = self.readln()
            if ln.startswith('FAIL'):
                return False
            if ln.startswith('OK'):
                break
        if ln.decode().strip() == 'OK 01':
            return True

        # WOPT is written to the module's flash (10,000 writes at most), so it is sent only when the mode is wrong
        return self.exec_command('WOPT 01')

    @skfunc
    def skVer(self):
        return self.exec_command('SKVER')

    @skfunc
    def skSetPasswd(self):
        return self.exec_command('SKSETPWD C ', self.password)

    @skfunc
    def skSetID(self):
        return self.exec_command('SKSETRBID ', self.id)

    @skfunc
    def skSetChannel(self):
        return self.exec_command('SKSREG S2 ', self.channel)

    @skfunc
    def skSetPanID(self):
        return self.exec_command('SKSREG S3 ', self.pan_id)

    @skfunc
    def skTerm(self):
        return self.exec_command('SKTERM')

    @skfunc
    def skScan(self, duration=6):
        while duration <= 10:
            self.reset_scan()
            self.writeln('SKSCAN 2 FFFFFFFF ' + str(duration))
            while True:
                ln = self.readln()
                if ln.startswith('EVENT 22'):
                    break

                if ':' in ln:
                    key, val = ln.decode().strip().split(':')[:2]
                    if key == 'Channel':
                        self.channel = val
                    elif key == 'Pan ID':
                        self.pan_id = val
                    elif key == 'Addr':
                        self.mac_addr = val
                    elif key == 'LQI':
                        self.lqi = val

            if self.channel and self.pan_id and self.mac_addr and self.lqi:
                return True

            duration = duration + 1

        return False

    @skfunc
    def skLL64(self):
        self.writeln('SKLL64 ' + self.mac_addr)
        while True:
            ln = self.readln()
            val = ln.decode().strip()
            if val:
                self.ipv6_addr = val
                return True

    @skfunc
    def skPing(self):
        self.writeln('SKPING ' + self.ipv6_addr)
        while True:
            ln = self.readln()
            val = ln.decode().strip()
            if val.startswith('EPONG'):
                return True

    @skfunc
    def skJoin(self):
        self.writeln('SKJOIN ' + self.ipv6_addr)
        while True:
            ln = self.readln()
            if ln.startswith('EVENT 24'):
                return False
            elif ln.startswith('EVENT 25'):
                return True

    @skfunc
    def skSendTo(self, data):
        self.write('SKSENDTO 1 {0} 0E1A 1 {1:04X} '.format(
            self.ipv6_addr, len(data)))
        self.write(data)
        return True

    @propfunc
    def read_property(self, *epcs):
        """
        プロパティ値読み出し (複数のプロパティを1回の要求で読み出せる)
        """
        tid = self.next_tid()
        self.drain()
        self.skSendTo((
            b'\x10\x81'  # EHD
        ) + bytes([tid >> 8, tid & 0xFF]) + (  # TID
            b'\x05\xFF\x01'  # SEOJ
            b'\x02\x88\x01'  # DEOJ 低圧スマート電力量メータークラス
            b'\x62'  # ESV プロパティ値読み出し(62)
        ) + bytes([len(epcs)]) + (  # OPC
            b''.join(bytes([int(epc, 16), 0]) for epc in epcs)  # EPC, PDC Read
        ))
        # a reply lists its properties in request order, so the first one identifies it
        return self.wait_for_data(epcs[0], '72', '%04X' % tid)

    @propfunc
    def write_property(self, epc, value):
        """
        プロパティ値書き込み
        """
        tid = self.next_tid()
        self.drain()
        self.skSendTo((
            b'\x10\x81'  # EHD
        ) + bytes([tid >> 8, tid & 0xFF]) + (  # TID
            b'\x05\xFF\x01'  # SEOJ
            b'\x02\x88\x01'  # DEOJ 低圧スマート電力量メータークラス
            b'\x61'  # ESV プロパティ値書き込み(61)
            b'\x01'  # OPC 1個
        ) + bytes([int(epc, 16)]) + (
            b'\x01'  # PDC Write
        ) + bytes([value]))
        return self.wait_for_data(epc, '71', '%04X' % tid)

    def open(self):
        """
        スマートメーターへの接奥
        """
        # バッファをクリア
        self.progress(0)
        self.flush()

        # BP53A1の初期化
        self.progress(10)
        if not self.skInit():
            return False

        # Bルート認証IDの設定
        self.progress(30)
        if not (self.skSetPasswd() and self.skSetID()):
            return False

        while True:
            try:
                # スマートメーターのスキャン
                self.progress(40)
                if self.need_scan():
                    if not self.skScan():
                        continue

                # IPV6アドレスの取得
                self.progress(50)
                if not self.skLL64():
                    continue

                # 無線CH設定、受信PAN-IDの設定
                self.progress(60)
                if not (self.skSetChannel() and self.skSetPanID()):
                    continue

                # スマートメーターに接続
                self.progress(70)
                if not self.skJoin():
                    # スキャン結果をリセット
                    self.reset_scan()
                    continue

                # 係数(D3)の取得
                self.progress(80)
                self.power_coefficient = self.read_property('D3')
                utime.sleep(1)

                # 積算電力量単位(E1)の取得
                self.progress(90)
                self.power_unit = self.read_property('E1')
                utime.sleep(1)

                # メーカコード
                self.progress(92)
                self.manufacturer_code = self.read_property('8A')
                utime.sleep(1)

                # 製造番号
                self.progress(94)
                self.production_number = self.read_property('8D')
                utime.sleep(1)

                self.progress(100)
                return (self.channel, self.pan_id, self.mac_addr, self.lqi)

            except Exception as e:
                logger.error(e)

    def total_power(self):
        """
        積算電力量計測値(EA)の取得
        """
        return self.read_property('EA')

    def instantaneous_power(self):
        """
        瞬時電力計測値(E7)の取得
        """
        return self.read_property('E7')

    def instantaneous_amperage(self):
        """
        瞬時電流計測値(E8)の取得
        """
        return self.read_property('E8')

    def instantaneous(self):
        """
        瞬時電力計測値(E7)と瞬時電流計測値(E8)を1回の要求で取得: (時刻, 電力, R相電流, T相電流)
        """
        reply = self.read_property('E7', 'E8')
        if len(reply) != 4:
            raise Exception('Meter answered only part of E7+E8.')
        return reply

    def monthly_power(self):
        """
        前回検針日を起点とした積算電力量
        """
        collect = last_collect_day(self.collect_date)  # (YYYY, MM, DD)

        # 検針日の 30分毎の計測値 48個: 履歴キャッシュにあればそこから、無ければメーターから
        slots = None
        if self.history:
            try:
                slots = self.history(collect)  # (year, month, day)
            except Exception as e:
                logger.exception(e)  # the cache must not cost the monthly figure
        if not slots or slots[0] is None:
            # 積算履歴収集日１(E5)の設定
            # TODO: around midnight rollover, possible that we are ahead or behind that of the meter by 1 day
            self.write_property('E5', days_after_collect(self.collect_date))

            # 積算電力量計測値履歴１(E2)の取得
            (days, slots) = self.read_property('E2')
            # without the 00:00 reading there is no baseline to subtract
            if slots[0] is None:
                raise Exception('Meter has no reading for the last meter reading day.')
        collected_power = slots[0] * self.power_coefficient * self.power_unit

        # 積算電力量計測値 (正方向計測値) (EA)の取得
        (created, power) = self.read_property('EA')

        # 前回検針日と積算電力量計測値(EA)との差分
        # TODO: figure out how to factor into 'EB' (like EA but in reverse direction)
        return (strftime(collect + (0, 0, 0)), power - collected_power, power)

    def history_power(self, day):
        """
        day 日前の積算電力量計測値履歴１(E2)の取得: (収集日, 30分毎の計測値 48個, 係数・単位の適用前, データ無しは None)
        """
        # 積算履歴収集日１(E5)の設定
        self.write_property('E5', day)

        # 積算電力量計測値履歴１(E2)の取得
        return self.read_property('E2')

    def close(self):
        """
        スマートメーターとの接奥解除
        """
        self.skTerm()

    def wait_for_ok(self):
        while True:
            ln = self.readln()
            if ln.startswith('OK'):
                return True
            elif ln.startswith('FAIL'):
                return False

    def wait_for_data(self, epc_want=None, esv_want=None, tid_want=None):
        start = utime.time()
        while utime.time() - start < self.timeout:
            ln = self.readln()

            # module reports the request was not delivered, so no reply is coming
            if ln.startswith('EVENT 21') and ln.decode().strip().endswith(' 01'):
                self.wait_for_ok()  # take the command's closing OK, so the next command starts clean
                raise Exception('BP35A1 send failed (EVENT 21 01).')

            if not ln.startswith('ERXUDP'):
                continue

            values = ln.decode().strip().split(' ')
            if not len(values) == 9:
                continue

            data = values[8]
            tid = data[4:4 + 4]
            seoj = data[8:8 + 6]
            esv = data[20:20 + 2]
            epc = data[24:24 + 2]

            # 低圧スマート電力量メータ(028801)
            if seoj != '028801':
                continue

            # Correlate the frame against the request that is being waited on.
            # Duplicated, late or unsolicited frames are otherwise handed to
            # whoever happens to be waiting -- e.g. a stale E8 response being
            # returned to a caller that asked for E7, which then leaves the
            # real E7 response queued up to confuse the next read as well.
            if epc_want and epc != epc_want:
                logger.warning('Discarding EPC:%s (want EPC:%s) TID:%s ESV:%s',
                               epc, epc_want, tid, esv)
                continue

            # The meter is required to echo our TID back; warn rather than
            # discard, in case a given meter does not honour that
            if tid_want and tid != tid_want:
                logger.warning('TID:%s (want TID:%s) for ESV:%s EPC:%s',
                               tid, tid_want, esv, epc)

            if esv_want and esv != esv_want:
                # 状態変化通知(INF:73 / INFC:74) ignore push notifications for now
                if esv in ('73', '74'):
                    logger.debug('Discarding notification: ESV:%s EPC:%s', esv, epc)
                    continue
                # エラー応答 (Get_SNA:52 / SetC_SNA:51)
                raise Exception('Meter returned ESV:{} for EPC:{}'.format(esv, epc))

            # 積算電力量係数
            if esv == '72' and epc == 'D3':
                power_coefficient = int(data[-8:], 16)
                return power_coefficient

            # 積算電力量単位
            if esv == '72' and epc == 'E1':
                power_unit = {
                    '00': 1.0,
                    '01': 0.1,
                    '02': 0.01,
                    '03': 0.001,
                    '04': 0.0001,
                    '0A': 10.0,
                    '0B': 100.0,
                    '0C': 1000.0,
                    '0D': 10000.0,
                }[data[-2:]]
                return power_unit

            # 積算電力量計測値履歴１
            if esv == '72' and epc == 'E2':
                days = int(data[28:28 + 4], 16)
                count = (len(data) - 32) // 8
                if count < 48:
                    raise Exception('Short E2 reply: {} of 48 slots.'.format(count))
                # raw counters before coefficient and unit, None where the meter has no data (FFFFFFFE)
                slots = []
                for i in range(48):
                    value = data[32 + 8 * i:40 + 8 * i]
                    slots.append(None if value == 'FFFFFFFE' else int(value, 16))
                return days, slots

            # 積算履歴収集日１
            if esv == '71' and epc == 'E5':
                result = int(data[-2:], 16)
                return result

            # 瞬時電力値 (E7), 瞬時電流計測値 (E8): asked for one at a time, or both in one request
            if esv == '72' and epc in ('E7', 'E8'):
                result = [strftime(utime.localtime())]
                pos = 24
                for _ in range(int(data[22:24], 16)):            # OPC: properties in this reply
                    prop = data[pos:pos + 2]
                    size = 2 * int(data[pos + 2:pos + 4], 16)    # PDC, in hex characters
                    edt = data[pos + 4:pos + 4 + size]
                    pos += 4 + size
                    if prop == 'E7' and len(edt) == 8:
                        power = int(edt, 16)
                        if power >= 0x80000000:
                            power -= 0x100000000  # Handle signed long 2's complement
                        result.append(power)
                    elif prop == 'E8' and len(edt) == 8:
                        for value in (int(edt[:4], 16), int(edt[4:], 16)):  # R相, T相
                            if value == 0x7ffe:
                                value = 0
                            if value >= 0x8000:
                                value -= 0x10000  # Handle signed short 2's complement
                            result.append(value / 10.0)
                    else:
                        raise Exception('Unexpected property in reply: {}'.format(data[20:]))
                return tuple(result)

            # 定時積算電力量
            if esv == '72' and epc == 'EA':
                (year, month, mday, hour, minute,
                 second) = (int(data[-22:-22 + 4],
                                16), int(data[-18:-18 + 2],
                                         16), int(data[-16:-16 + 2], 16),
                            int(data[-14:-14 + 2],
                                16), int(data[-12:-12 + 2],
                                         16), int(data[-10:-10 + 2], 16))
                created = strftime((year, month, mday, hour, minute, second))
                power = int(data[-8:],
                            16) * self.power_coefficient * self.power_unit
                return created, power

            # メーカコード
            if esv == '72' and epc == '8A':
                return data[-6:].rstrip('\x00')

            # 製造番号
            if esv == '72' and epc == '8D':
                return bytes.fromhex(data[-24:]).decode('ascii').rstrip('\x00')

            # TODO: Testing - return raw buffer
            logger.warning('Unhandled response: ESV:{%s} EPC:{%s} EDT:{%s}', esv, epc, data)   
            return data

        raise Exception('BP35A1.wait_for_data() timeout.')

    def close(self):
        self.skTerm()


if __name__ == '__main__':
    # For unit test only
    id = "YOUR-BROUTE-USER-ID"
    password = "YOUR-BROUTE-PASSWORD"
    contract_amperage = 60
    collect_date = 4

    def progress_log(pct):
        print("progress:", pct)

    bp35a1 = BP35A1(id, password, contract_amperage, collect_date, progress_func=progress_log)

    bp35a1.open()

    (datetime, data, _) = bp35a1.monthly_power()
    print('Monthly power {} {}kWh'.format(datetime, data))

    # Support EPC from property map: ['80', '81', '82', '88', '8A', '8D', '97', '98', '9D', '9E', '9F', 'D3', 'D7', 'E0', 'E1', 'E2', 'E3', 'E4', 'E5', 'E7', 'E8', 'EA', 'EB', 'EC', 'ED']
    for epc in ['E8','E7','EB']:
        raw = bp35a1.read_property(epc)
        print(epc, ":", raw)
        utime.sleep(5)

    #(datetime, data) = bp35a1.instantaneous_power()
    #print('Instantaneous power {} {}W'.format(datetime, data))

    #(datetime, data) = bp35a1.total_power()
    #print('Total power {} {}kWh'.format(datetime, data))

    bp35a1.close()

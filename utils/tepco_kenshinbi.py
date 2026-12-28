"""
TEPCO 検針日カレンダー データ抽出スクリプト

Fetches the 検針日 calendar from the TEPCO website and provides a function
to look up dates by 基準検針日 (district code).

Usage: tepco_kenshinbi.py collect_base [calendar.json] new_calendar.json

Writes a rolling calendar for the given district code, keyed by calendar month, e.g.
{"collect_base": 2, "collect_date": {"2026-12": 3, "2027-01": 5, ...}, "last_updated": "..."}
The TEPCO page shows one fiscal year (April to March); the previous fiscal year is fetched as well,
and both are merged into the existing calendar.json if one is given.
"""

import os
import re
import urllib.request
import json
from html.parser import HTMLParser


URL = "https://www.tepco.co.jp/pg/consignment/liberalization/kyoukyusya/change/retail/calendar.html"

# Month order as they appear in the table header (fiscal year: Apr → Mar)


class TableParser(HTMLParser):
    """Minimal HTML parser that extracts <td> / <th> text from the calendar table."""

    def __init__(self):
        super().__init__()
        self.in_table = False
        self.rows = []
        self._current_row = []
        self._current_cell = None
        self._depth = 0  # track nested tags inside a cell

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.in_table = True
        if not self.in_table:
            return
        if tag == "tr":
            self._current_row = []
        elif tag in ("td", "th"):
            self._current_cell = []
            self._depth = 1
        elif self._current_cell is not None:
            self._depth += 1

    def handle_endtag(self, tag):
        if not self.in_table:
            return
        if tag == "table":
            self.in_table = False
        elif tag == "tr":
            if self._current_row:
                self.rows.append(self._current_row)
            self._current_row = []
        elif tag in ("td", "th"):
            if self._current_cell is not None:
                text = "".join(self._current_cell).strip()
                self._current_row.append(text)
                self._current_cell = None
                self._depth = 0
        elif self._current_cell is not None:
            self._depth -= 1

    def handle_data(self, data):
        if self._current_cell is not None:
            self._current_cell.append(data)


def _fetch_calendar_rows(url: str) -> list[list[str]]:
    """Download the page and return all table rows as lists of cell strings."""
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        html = resp.read().decode("utf-8", errors="replace")
    parser = TableParser()
    parser.feed(html)
    return parser.rows


def _build_lookup(rows: list[list[str]]) -> (int, dict[str, list[str]]):
    """
    Parse the raw rows into a dict keyed by 基準検針日.

    Each value is a 13-element list:
      [計量日, Apr, May, Jun, Jul, Aug, Sep, Oct, Nov, Dec, Jan, Feb, Mar]
    """
    # Find the data rows: rows whose first cell looks like a 2-digit code (e.g. "01")
    data: dict[str, list[str]] = {}
    year = None
    for row in rows:
        if not row:
            continue
        code = row[0].strip()
        if re.fullmatch(r"\d{2}", code) and len(row) >= 14:
            # row[0] = 基準検針日, row[1] = 計量日, row[2..13] = Apr..Mar
            entry = [None]*13
            entry[0] = int(row[1])
            for i in row[2:]:  # MM/DD
                (mm, dd) = i.split('/', 2)
                entry[int(mm)] = int(dd)
            data[code] = entry
        else:
            match = re.search(r"(\d{4})年度", row[0])
            if match:
                year = int(match.group(1))
    return year, data


# ── Public API ───────────────────────────────────────────────────────────────

_cache: dict[str, list[str]] | None = None
_year: int | None = None

def _get_data() -> dict[str, list[str]]:
    global _year, _cache
    if _cache is None:
        rows = _fetch_calendar_rows(URL)
        _year, _cache = _build_lookup(rows)
    return _cache

def get_year() -> int:
    global _year, _cache
    if _cache is None:
        rows = _fetch_calendar_rows(URL)
        _year, _cache = _build_lookup(rows)
    return _year

def get_kenshinbi(kijun_kenshinbi: str) -> list[str]:
    """
    Return the 検針日 data for the given 基準検針日 (district code).

    Parameters
    ----------
    kijun_kenshinbi : str
        The 基準検針日 code, e.g. "01", "12", "26".
        Zero-padding is applied automatically if a single digit is given.

    Returns
    -------
    list[str]
        A 13-element list where:
          index 0  → 計量日
          index 1  → 4月の検針日
          index 2  → 5月の検針日
          ...
          index 9  → 12月の検針日
          index 10 → 1月の検針日
          index 11 → 2月の検針日
          index 12 → 3月の検針日

        Dates are formatted as "月/日" (e.g. "4/3").

    Raises
    ------
    KeyError
        If the given code is not found in the calendar table.
    """
    code = kijun_kenshinbi.zfill(2)
    data = _get_data()
    if code not in data:
        available = sorted(data.keys())
        raise KeyError(
            f"基準検針日 '{code}' が見つかりません。"
            f"利用可能なコード: {available}"
        )
    return data[code]

def get_available_codes():
    return sorted(_get_data().keys())


# ── Rolling calendar ─────────────────────────────────────────────────────────

def previous_year_url(url: str, year: int) -> str:
    """Earlier fiscal years are published beside the main page as <year>.html."""
    return url.rsplit('/', 1)[0] + f'/{year - 1}.html'


def monthly_dates(kijun_kenshinbi: str, url: str = URL) -> tuple[int, dict[str, int]]:
    """
    検針日 for one 基準検針日 (district code), keyed by calendar month.

    Returns the fiscal year of the page and e.g. {'2027-04': 6, ..., '2028-03': 6}.
    A fiscal year runs April to March, so January to March belong to the following calendar year.
    """
    year, data = _build_lookup(_fetch_calendar_rows(url))
    if year is None or not data:
        raise ValueError(f'検針日カレンダーの表が見つかりません: {url}')
    code = kijun_kenshinbi.zfill(2)
    if code not in data:
        raise KeyError(f"基準検針日 '{code}' が見つかりません。利用可能なコード: {sorted(data.keys())}")
    entry = data[code]
    months = {}
    for month in range(1, 13):
        if entry[month] is not None:
            months[f'{year if month >= 4 else year + 1:04d}-{month:02d}'] = entry[month]
    return year, months


# ── CLI ──────────────────────────────────────────────────────────────────────

def main(argv=None) -> int:
    import argparse
    import sys
    from datetime import datetime

    ap = argparse.ArgumentParser(
        description='Scrape the TEPCO meter reading day (検針日) calendar into a rolling calendar.json.')
    ap.add_argument('collect_base', help='基準検針日 (district code printed on the bill), e.g. 2')
    ap.add_argument('files', nargs='+', metavar='calendar.json',
                    help='[calendar.json] new_calendar.json: the existing file to merge into (optional), '
                         'then the file to write')
    ap.add_argument('--url', default=URL, help='page of the current fiscal year (default: the TEPCO page)')
    ap.add_argument('--previous', type=int, default=1,
                    help='earlier fiscal years to fetch as well, from <year>.html beside the page (default 1)')
    args = ap.parse_args(argv)
    if len(args.files) > 2:
        ap.error('expected [calendar.json] new_calendar.json')
    calfile = args.files[0] if len(args.files) == 2 else None
    calfile_new = args.files[-1]

    try:
        year, months = monthly_dates(args.collect_base, args.url)
    except Exception as e:
        print(f'ERROR: {args.url}: {e}', file=sys.stderr)
        return 1
    print(f'INFO: {year}年度:', months)

    # January to March of the current calendar year are only on the previous fiscal year's page
    for back in range(1, args.previous + 1):
        url = previous_year_url(args.url, year - back + 1)
        try:
            earlier_year, earlier = monthly_dates(args.collect_base, url)
        except Exception as e:
            print(f'WARNING: skipping {url}: {e}', file=sys.stderr)
            continue
        print(f'INFO: {earlier_year}年度:', earlier)
        months = {**earlier, **months}

    # Merge into the existing calendar, if any: months no longer published are kept
    existing, existing_text = {}, None
    if calfile is not None:
        try:
            print('INFO: reading json from:', calfile)
            with open(calfile, encoding='utf-8') as f:
                existing_text = f.read()
            existing = json.loads(existing_text)
        except FileNotFoundError:
            print('Warning: file not found:', calfile)
    merged = {**existing.get('collect_date', {}), **months}
    cal = {'collect_base': int(args.collect_base), 'collect_date': merged,
           'last_updated': str(datetime.now().astimezone())}

    print('INFO: writing json to:', calfile_new)
    with open(calfile_new, 'w', encoding='utf-8') as f:
        if merged == existing.get('collect_date') and cal['collect_base'] == existing.get('collect_base'):
            f.write(existing_text)      # nothing new: keep the file byte for byte, so the device is not asked to rewrite it
        else:
            json.dump(cal, f, indent=2, ensure_ascii=False, sort_keys=True)
            f.write('\n')
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())

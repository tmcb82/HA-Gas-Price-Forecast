"""Public price table and authorized API adapters. No HTML dependencies."""
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
import math
import re
import asyncio

from .const import STATEWIDE, PADD

AAA_URL = "https://gasprices.aaa.com/"
EIA_URL = "https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx"
TE_URL = "https://api.tradingeconomics.com"
LABELS = {"current avg": "current", "yesterday avg": "yesterday", "week ago avg": "week_ago", "month ago avg": "month_ago", "year ago avg": "year_ago"}
FUEL_HEADERS = {"regular":"regular", "mid":"midgrade", "mid-grade":"midgrade", "midgrade":"midgrade", "premium":"premium", "diesel":"diesel"}

class SourceError(Exception):
    """A source could not provide validated data."""

def number(s):
    try:
        value = float(str(s).replace("$", "").replace(",", "").strip())
        return value if math.isfinite(value) else None
    except (ValueError, TypeError):
        return None

class Tables(HTMLParser):
    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.tables = []
        self.text = []
        self.title = STATEWIDE
        self.heading = None
        self.stack = []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag == "h3" and "data-title" in dict(attrs):
            self.heading = []
        if tag == "table":
            self.stack.append({"title":self.title,"table":[],"row":None,"cell":None})
        elif self.stack:
            t=self.stack[-1]
            if tag == "tr":
                t["row"]=[]
            elif tag in ("td","th") and t["row"] is not None:
                t["cell"]=[]

    def handle_data(self, data):
        self.text.append(data)
        if self.heading is not None:
            self.heading.append(data)
        if self.stack and self.stack[-1]["cell"] is not None:
            self.stack[-1]["cell"].append(data)

    def handle_endtag(self, tag):
        if tag == "h3" and self.heading is not None:
            self.title = " ".join("".join(self.heading).split())
            self.heading = None
        if not self.stack:
            return
        t=self.stack[-1]
        if tag in ("td","th") and t["cell"] is not None and t["row"] is not None:
            t["row"].append(" ".join("".join(t["cell"]).split()))
            t["cell"]=None
        elif tag == "tr" and t["row"] is not None:
            t["table"].append(t["row"])
            t["row"]=None
            t["cell"]=None
        elif tag == "table":
            self.tables.append((t["title"],t["table"]))
            self.stack.pop()

def parse_aaa(html):
    parser = Tables(html)
    match = re.search(r"Price\s+as\s+of\s+(\d{1,2}/\d{1,2}/(?:\d{4}|\d{2}))", " ".join(parser.text), re.I)
    if not match:
        raise SourceError("AAA publication date missing")
    raw = match.group(1)
    day = datetime.strptime(raw, "%m/%d/%Y" if len(raw.split("/")[-1]) == 4 else "%m/%d/%y").date().isoformat()
    output = {}
    for area, table in parser.tables:
        header = {}
        prices = {}
        for row in table:
            if not row:
                continue
            candidate = {i: FUEL_HEADERS[v.lower()] for i, v in enumerate(row) if v.lower() in FUEL_HEADERS}
            if candidate:
                header = candidate
                continue
            label = LABELS.get(row[0].lower().rstrip("."))
            if not label or not header:
                continue
            for i, fuel in header.items():
                value = number(row[i]) if i < len(row) else None
                if value is not None and 0 < value < 30:
                    prices.setdefault(fuel, {})[label] = value
        if any("current" in v for v in prices.values()):
            output.setdefault(area, prices)
        elif area in output:
            for row in table:
                if len(row) < 4:
                    continue
                fuel = {"regular unleaded":"regular","diesel":"diesel"}.get(row[0].lower())
                if fuel in output[area]:
                    value = number(row[-2])
                    if value and 0 < value < 30:
                        output[area][fuel].update(record_high=value, record_date=row[-1])
    if STATEWIDE not in output:
        raise SourceError("AAA state price table missing")
    return day, output

def parse_eia_daily(html):
    result = {}
    for _, table in Tables(html).tables:
        for row in table:
            if len(row) != 6:
                continue
            m = re.match(r"^(\d{4}) ([A-Za-z]{3})-\s*(\d{1,2}) to ", row[0])
            if not m:
                continue
            try:
                day = datetime.strptime(" ".join(m.groups()), "%Y %b %d").date()
            except ValueError:
                continue
            for i, val in enumerate(row[1:]):
                value = number(val)
                if value is not None:
                    result[(day + timedelta(days=i)).isoformat()] = value
    if not result:
        raise SourceError("EIA daily price table missing")
    return result

def parse_eia_weekly(html):
    result = {}
    for _, table in Tables(html).tables:
        for row in table:
            if not row or not re.fullmatch(r"\d{4}-[A-Za-z]{3}", row[0]):
                continue
            year = row[0][:4]
            for i in range(1, len(row)-1, 2):
                try:
                    day = datetime.strptime(year + "/" + row[i].strip(), "%Y/%m/%d").date()
                except ValueError:
                    continue
                value = number(row[i+1])
                if value is not None and value > 0:
                    result[day.isoformat()] = value
    if not result:
        raise SourceError("EIA weekly stock table missing")
    return result

async def fetch(session, url, params=None, json=False):
    try:
        async with session.get(url, params=params, timeout=25, headers={"User-Agent": "HomeAssistant-GasPriceForecast/1.0", "Accept": "application/json" if json else "text/html"}) as response:
            if response.status != 200:
                raise SourceError(f"Source returned HTTP {response.status}")
            return await response.json(content_type=None) if json else await response.text()
    except SourceError:
        raise
    except Exception:
        raise SourceError("Source connection or response failed") from None

async def aaa(session, state, executor):
    html = await fetch(session, AAA_URL, {"state": state})
    return await executor(parse_aaa, html)

async def eia(session, series, executor, weekly=False):
    html = await fetch(session, EIA_URL, {"n":"PET", "s":series, "f":"W" if weekly else "D"})
    return await executor(parse_eia_weekly if weekly else parse_eia_daily, html)

def parse_te_history(rows):
    result = {}
    if not isinstance(rows, list):
        raise SourceError("Invalid Trading Economics history")
    for row in rows:
        if not isinstance(row, dict):
            continue
        row = {k.lower():v for k,v in row.items()}
        try:
            day = date.fromisoformat(str(row.get("date", row.get("datetime", "")))[:10]).isoformat()
        except ValueError:
            continue
        value = number(row.get("close", row.get("value")))
        if value is not None:
            result[day] = value
    if not result:
        raise SourceError("Trading Economics history unavailable for this plan")
    return result

async def te_markets(session, key, wholesale):
    rows = await fetch(session, TE_URL + "/markets/commodities", {"c":key}, json=True)
    if not isinstance(rows, list):
        raise SourceError("Trading Economics credentials or plan rejected")
    symbols = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        row = {k.lower():v for k,v in row.items()}
        name = str(row.get("name","")).lower()
        path = str(row.get("url","")).rstrip("/").lower()
        if name == "crude oil" or path.endswith("/commodity/crude-oil"):
            symbols["oil"] = row.get("symbol")
        if name == "gasoline" or path.endswith("/commodity/gasoline"):
            symbols["wholesale"] = row.get("symbol")
    if not symbols.get("oil"):
        raise SourceError("Trading Economics crude oil symbol unavailable")
    today = date.today()
    async def history(kind):
        symbol = symbols.get(kind)
        if not symbol or not re.fullmatch(r"[A-Za-z0-9:._-]+", symbol):
            raise SourceError("Trading Economics symbol unavailable")
        rows = await fetch(session, TE_URL + "/markets/historical/" + symbol,
                           {"c":key,"d1":(today-timedelta(days=400)).isoformat(),"d2":today.isoformat()}, json=True)
        return parse_te_history(rows)
    oil = await history("oil")
    gasoline = {}
    if wholesale:
        try:
            gasoline = await history("wholesale")
        except SourceError:
            pass
    return oil, gasoline

async def markets(session, config, executor):
    if config["provider"] == "trading_economics":
        oil, gasoline = await te_markets(session, config["api_key"], config["wholesale"])
    else:
        oil = await eia(session, "RWTC", executor)
        gasoline = {}
        if config["wholesale"]:
            try:
                gasoline = await eia(session, "EER_EPMRU_PF4_Y35NY_DPG", executor)
            except SourceError:
                pass
    supply = {}
    if config["regional"]:
        try:
            supply = await eia(session, f"WGTSTP{PADD[config['state']]}1", executor, weekly=True)
        except SourceError:
            pass
    return {"oil": oil, "wholesale": gasoline, "supply": supply}

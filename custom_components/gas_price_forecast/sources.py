"""Public price table and authorized API adapters. No HTML dependencies."""
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
import math
import re
import asyncio
import csv
import json as jsonlib
import io
from urllib.parse import urlsplit, urljoin, parse_qsl

from .const import STATEWIDE, PADD, selected_fuels, GASOLINE_FUELS

AAA_URL = "https://gasprices.aaa.com/"
EIA_URL = "https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx"
EIA_API_URL = "https://api.eia.gov/v2/seriesid/"
EIA_WPSR_URL = "https://ir.eia.gov/wpsr/psw02.2.csv"
EIA_USER_AGENT = "GasPriceForecast/3.7.1 (+https://github.com/tmcb82/HA-Gas-Price-Forecast/issues)"
TE_URL = "https://api.tradingeconomics.com"
FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv"
FRED_API_URL = "https://api.stlouisfed.org/fred/series/observations"
FRED_SERIES = {"RWTC":"DCOILWTICO","EER_EPMRU_PF4_Y35NY_DPG":"DGASNYH","EER_EPD2DXL0_PF4_Y35NY_DPG":"DDFUELNYH"}
LABELS = {"current avg": "current", "yesterday avg": "yesterday", "week ago avg": "week_ago", "month ago avg": "month_ago", "year ago avg": "year_ago"}

class SourceError(Exception):
    """A source could not provide validated data."""

def number(s):
    try:
        value = float(str(s).replace("$", "").replace(",", "").strip())
        # No supported retail, commodity, inventory or production series can
        # realistically approach this magnitude. Guard downstream differences
        # and squared validation errors against finite-number overflow.
        return value if math.isfinite(value) and abs(value)<=1e12 else None
    except (ValueError, TypeError):
        return None

class Tables(HTMLParser):
    def __init__(self, html, collect_text=True):
        super().__init__(convert_charrefs=True)
        self.tables = []
        self.text = [] if collect_text else None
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
        if self.text is not None:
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
            if self.stack and self.stack[-1]["cell"] is not None:
                self.stack[-1]["cell"].append(" ".join(cell for row in t["table"] for cell in row if cell))

def parse_aaa(html):
    parser = Tables(html)
    match = re.search(r"Price\s+as\s+of\s+(\d{1,2}/\d{1,2}/(?:\d{4}|\d{2}))", " ".join(parser.text), re.I)
    if not match:
        raise SourceError("AAA publication date missing")
    raw = match.group(1)
    try:
        day = datetime.strptime(raw, "%m/%d/%Y" if len(raw.split("/")[-1]) == 4 else "%m/%d/%y").date().isoformat()
    except ValueError:
        raise SourceError("AAA publication date invalid") from None
    output = {}
    aliases={"regular":"regular","regularunleaded":"regular","mid":"midgrade","midgrade":"midgrade",
             "premium":"premium","premiumunleaded":"premium","highgrade":"premium","midgradeunleaded":"midgrade","diesel":"diesel"}
    def fuel_name(value):
        return aliases.get(re.sub(r"[^a-z]","",value.lower())) or aliases.get(value.lower().strip())
    for area, table in parser.tables:
        columns={}
        prices={}
        for row in table:
            if not row:
                continue
            label=LABELS.get(row[0].lower().rstrip("."))
            if not label:
                candidate={fuel_name(v):i for i,v in enumerate(row) if fuel_name(v)}
                if candidate and len(row)>2 and not any(number(v) is not None for v in row[1:]):
                    columns=candidate
                continue
            for fuel,i in columns.items():
                value=number(row[i]) if i<len(row) else None
                if value is not None and 0<value<30:
                    prices.setdefault(fuel,{})[label]=value
        valid={fuel:values for fuel,values in prices.items() if "current" in values}
        if valid:
            output.setdefault(area,{}).update(valid)
        elif area in output:
            for row in table:
                fuel=fuel_name(row[0]) if row else None
                if fuel in output[area] and len(row)>=4:
                    value=number(row[-2])
                    if value is not None and 0<value<30:
                        output[area][fuel].update(record_high=value,record_date=row[-1])
    if STATEWIDE not in output:
        raise SourceError("AAA state price table missing")
    return day, output

def parse_eia_daily(html):
    result = {}
    for _, table in Tables(html,collect_text=False).tables:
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
    for _, table in Tables(html,collect_text=False).tables:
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

def parse_fred(text, symbol):
    rows = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    if not rows.fieldnames or symbol not in rows.fieldnames:
        raise SourceError("FRED CSV series missing")
    day_key = next((k for k in rows.fieldnames if k.lower() in ("date","observation_date")), None)
    if not day_key:
        raise SourceError("FRED CSV date missing")
    data = {}
    for row in rows:
        try:
            day = date.fromisoformat(row[day_key]).isoformat()
        except (ValueError, TypeError):
            continue
        value = number(row.get(symbol))
        if value is not None:
            data[day] = value
    if not data:
        raise SourceError("FRED CSV observations missing")
    return data

def parse_fred_api(payload, today=None):
    """Validate observations without exposing upstream error messages."""
    today = today or date.today()
    cutoff = (today-timedelta(days=450)).isoformat()
    if not isinstance(payload, dict) or not isinstance(payload.get("observations"), list):
        raise SourceError("FRED API returned no observation list")
    data = {}
    for row in payload["observations"]:
        if not isinstance(row, dict):
            continue
        try:
            day = date.fromisoformat(str(row.get("date", ""))).isoformat()
        except ValueError:
            continue
        value = number(row.get("value"))
        if value is not None and cutoff <= day <= today.isoformat():
            data[day] = value
    if not data:
        raise SourceError("FRED API returned no usable observations")
    return data

async def fred_api(session, series, executor, key, today=None):
    today = today or date.today()
    payload = await fetch(session, FRED_API_URL, {
        "series_id": FRED_SERIES[series], "api_key": key, "file_type": "json",
        "observation_start": (today-timedelta(days=450)).isoformat(),
        "observation_end": today.isoformat(),
    }, json=True, timeout=25)
    return await executor(parse_fred_api, payload, today)

def error_message(error):
    # Only SourceError messages created locally are safe for logs, never raw URLs or keys.
    return str(error) if isinstance(error, SourceError) else type(error).__name__

EIA_ERROR_CODES = frozenset({
    "API_KEY_MISSING", "API_KEY_INVALID", "API_KEY_DISABLED",
    "API_KEY_UNAUTHORIZED", "API_KEY_UNVERIFIED", "OVER_RATE_LIMIT",
    "HTTPS_REQUIRED", "NOT_FOUND",
})

def eia_http_detail(body, content_type):
    """Classify an EIA error without echoing any keys, URLs, headers or body text."""
    content_type=(content_type or "").lower()
    raw=body.decode("utf-8",errors="replace").lstrip()
    if "json" in content_type or raw.startswith("{"):
        try:
            parsed=jsonlib.loads(raw)
            error=parsed.get("error",{}) if isinstance(parsed,dict) else {}
            code=error.get("code") if isinstance(error,dict) else None
            if isinstance(code,str) and code in EIA_ERROR_CODES:
                return code
        except (ValueError,TypeError):
            pass
        return "JSON error (no recognized API error code)"
    if "html" in content_type or raw.lower().startswith(("<!doctype html","<html")):
        return "HTML denial page (not an API key error response)"
    return "Non-JSON response"

MAX_RESPONSE_BYTES = 16 * 1024 * 1024
CREDENTIAL_PARAMS = frozenset({"api_key","c"})
SOURCE_HOSTS = frozenset({"api.eia.gov","www.eia.gov","eia.gov","ir.eia.gov",
    "gasprices.aaa.com","www.gasprices.aaa.com","fred.stlouisfed.org","api.stlouisfed.org","api.tradingeconomics.com"})
CREDENTIAL_HOSTS = {"api_key": frozenset({"api.eia.gov","api.stlouisfed.org"}), "c": frozenset({"api.tradingeconomics.com"})}

async def _read_bounded(response):
    """Limit decompressed bytes too, even if Content-Length is absent or small."""
    body=bytearray()
    async for chunk in response.content.iter_chunked(65536):
        if len(body)+len(chunk)>MAX_RESPONSE_BYTES:
            raise SourceError("Source response exceeds size limit")
        body.extend(chunk)
    return body

async def fetch(session, url, params=None, json=False, accept=None, timeout=20):
    try:
        origin=urlsplit(url)
        host=origin.hostname
        if (origin.scheme!="https" or host not in SOURCE_HOSTS or origin.username is not None
                or origin.password is not None or origin.port not in (None,443)):
            raise ValueError
        # Keys belong only in explicit request parameters for the approved API.
        if any(k.lower() in CREDENTIAL_PARAMS for k,_ in parse_qsl(origin.query)):
            raise ValueError
        keys={str(k).lower() for k in (params or {})}
        if any(host not in CREDENTIAL_HOSTS[k] for k in CREDENTIAL_PARAMS.intersection(keys)):
            raise ValueError
    except (TypeError,ValueError):
        raise SourceError("Refused insecure or unauthorized source URL") from None
    user_agent=EIA_USER_AGENT if host in ("api.eia.gov","www.eia.gov","ir.eia.gov") else "HomeAssistant-GasPriceForecast/1.0"
    headers={"User-Agent":user_agent,"Accept":accept or ("application/json" if json else "text/html, */*;q=0.8")}
    credentialed=bool(CREDENTIAL_PARAMS.intersection(keys))
    # Public sources may redirect within their own official host family.
    families=({"eia.gov","www.eia.gov","ir.eia.gov"},
              {"gasprices.aaa.com","www.gasprices.aaa.com"},
              {"fred.stlouisfed.org"})
    allowed=next((family for family in families if host in family),{host})
    try:
        async with asyncio.timeout(timeout):
            for hop in range(4):
                async with session.get(url,params=params,timeout=timeout,allow_redirects=False,headers=headers) as response:
                    if response.status in (301,302,303,307,308):
                        location=response.headers.get("Location","")
                        target=urljoin(str(response.url),location)
                        parsed=urlsplit(target)
                        if (credentialed or hop==3 or not location or "\\" in location or
                            any(ord(c)<32 or ord(c)==127 for c in location) or
                            parsed.scheme!="https" or parsed.hostname not in allowed or
                            parsed.username is not None or parsed.password is not None or
                            parsed.port not in (None,443) or
                            any(k.lower() in CREDENTIAL_PARAMS for k,_ in parse_qsl(parsed.query))):
                            raise SourceError(f"{host}: refused redirect")
                        url=target
                        params=None
                        continue
                    if response.status!=200:
                        message=f"{host}: HTTP {response.status}"
                        if host=="api.eia.gov":
                            try:
                                body=await response.content.read(8192)
                                message+=f" ({eia_http_detail(body,response.headers.get('Content-Type',''))})"
                            except Exception:
                                message+=" (response detail unavailable)"
                        raise SourceError(message)
                    body=await _read_bounded(response)
                    if json:
                        return await asyncio.to_thread(jsonlib.loads,body)
                    return body.decode(response.charset or "utf-8")
    except SourceError:
        raise
    except Exception as exc:
        raise SourceError(f"{host}: {type(exc).__name__}") from None

async def aaa(session, state, executor):
    html = await fetch(session, AAA_URL, {"state": state})
    return await executor(parse_aaa, html)

async def eia(session, series, executor, weekly=False):
    html = await fetch(session, EIA_URL, {"n":"PET", "s":series, "f":"W" if weekly else "D"})
    return await executor(parse_eia_weekly if weekly else parse_eia_daily, html)

def parse_eia_api(payload, series, today=None):
    # The official v2 legacy-series adapter returns observations in response.data.
    # Never include upstream error messages, which could echo the API key.
    if not isinstance(payload,dict) or "error" in payload:
        raise SourceError("EIA API rejected the request or credentials")
    response=payload.get("response")
    if not isinstance(response,dict) or not isinstance(response.get("data"),list):
        raise SourceError("EIA API returned no observation list")
    today=today or date.today()
    cutoff=(today-timedelta(days=450)).isoformat()
    data={}
    for row in response["data"]:
        if not isinstance(row,dict):
            continue
        row_series=str(row.get("series",series))
        if row_series not in (series, f"PET.{series}.D", f"PET.{series}.W"):
            continue
        try:
            day=date.fromisoformat(str(row.get("period",""))).isoformat()
        except ValueError:
            continue
        value=number(row.get("value"))
        if value is not None and cutoff<=day<=today.isoformat():
            data[day]=value
    if not data:
        raise SourceError("EIA API returned no usable observations")
    return data

def eia_request(series, weekly=False, route="legacy", length=None):
    """Both documented v2 query formats use the same underlying series."""
    length = length if length is not None else (70 if weekly else 350)
    if route == "native":
        resource = "stoc/wstk" if weekly else "pri/spt"
        return f"https://api.eia.gov/v2/petroleum/{resource}/data/", {
            "frequency":"weekly" if weekly else "daily",
            "data[0]":"value", "facets[series][]":series,
            "sort[0][column]":"period", "sort[0][direction]":"desc",
            "length":length,
        }
    return EIA_API_URL+f"PET.{series}.{'W' if weekly else 'D'}", {"length":length}

async def eia_api(session, series, executor, key, weekly=False, today=None, route="legacy", length=None):
    today = today or date.today()
    url, params = eia_request(series, weekly, route, length)
    payload = await fetch(session,url,{"api_key":key,**params},json=True,timeout=25)
    return await executor(parse_eia_api,payload,series,today)

async def probe_eia_api(session, executor, key, route, today=None):
    """One real WTI observation from the HA host; never expose credentials."""
    if not key:
        return {"status":"no_api_key", "route":route}
    try:
        values = await eia_api(session,"RWTC",executor,key,today=today,route=route,length=1)
        day = max(values)
        return {"status":"connected", "route":route, "observation_date":day, "value":values[day]}
    except Exception as exc:
        return {"status":"failed", "route":route, "error":error_message(exc)}

def parse_wpsr_csv(text, series, today=None):
    today = today or date.today()
    cutoff = (today-timedelta(days=450)).isoformat()
    rows = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    required = {"Date","Sourcekey","Frequency","Value","Units","Suppression_Flag"}
    if not rows.fieldnames or not required.issubset(rows.fieldnames):
        raise SourceError("EIA weekly report CSV header missing")
    data = {}
    for row in rows:
        if (row.get("Sourcekey") != series or row.get("Frequency") != "Weekly"
                or row.get("Units") != "thousand barrels" or (row.get("Suppression_Flag") or "").strip()):
            continue
        try:
            day = date.fromisoformat(row["Date"]).isoformat()
            release = date.fromisoformat(row.get("Release_Date") or day).isoformat()
        except (ValueError, TypeError):
            continue
        value = number(row.get("Value"))
        if value is not None and value > 0 and cutoff <= day <= release <= today.isoformat():
            data[day] = value
    if not data:
        raise SourceError("EIA weekly report has no usable regional stock observations")
    return data

class WeeklyReport:
    """Share one bounded weekly-report download (including failures) per poll."""
    def __init__(self):
        self._lock=asyncio.Lock()
        self._text=None
        self._error=None

    async def get(self, session, timeout=25):
        async with self._lock:
            if self._error:
                raise SourceError(self._error)
            if self._text is None:
                try:
                    self._text=await fetch(session,EIA_WPSR_URL,accept="text/csv, */*;q=0.8",timeout=timeout)
                except SourceError as exc:
                    self._error=str(exc)
                    raise
            return self._text


class EiaRequestGate:
    """Serialize API calls and stop further API requests for this poll after a denial."""
    def __init__(self):
        self.lock = asyncio.Lock()
        self.denial = None
        self.last_request = None

    async def call(self, session, series, executor, key, weekly, today, route):
        async with self.lock:
            if self.denial:
                raise SourceError(self.denial+"; further EIA API requests deferred")
            loop = asyncio.get_running_loop()
            if self.last_request is not None:
                await asyncio.sleep(max(0,1.0-(loop.time()-self.last_request)))
            self.last_request = loop.time()
            try:
                return await eia_api(session,series,executor,key,weekly,today,route=route)
            except SourceError as exc:
                if str(exc).startswith(("api.eia.gov: HTTP 401","api.eia.gov: HTTP 403","api.eia.gov: HTTP 429")):
                    self.denial = str(exc)
                raise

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

def te_symbols(rows):
    if not isinstance(rows,list):
        raise SourceError("Trading Economics credentials or plan rejected")
    symbols={}
    for row in rows:
        if not isinstance(row,dict):
            continue
        row={k.lower():v for k,v in row.items()}
        name=str(row.get("name","")).lower()
        path=str(row.get("url","")).rstrip("/").lower()
        if name=="crude oil" or path.endswith("/commodity/crude-oil"):
            symbols["oil"]=row.get("symbol")
        if name=="gasoline" or path.endswith("/commodity/gasoline"):
            symbols["wholesale"]=row.get("symbol")
    return symbols


async def te_markets(session,key,wholesale,executor=None,today=None):
    """Retrieve each subscribed commodity independently, retaining partial data."""
    executor=executor or asyncio.to_thread
    today=today or date.today()
    loop=asyncio.get_running_loop()
    last_request=loop.time()
    rows=await fetch(session,TE_URL+"/markets/commodities",{"c":key},json=True)
    symbols=await executor(te_symbols,rows)
    result={"series":{},"sources":{},"errors":{}}
    kinds=("oil","wholesale") if wholesale else ("oil",)
    for kind in kinds:
        symbol=symbols.get(kind)
        if not isinstance(symbol,str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9:._-]{0,127}",symbol):
            result["errors"][kind]="Trading Economics symbol unavailable"
            continue
        # Keep successive requests at least 200ms apart.
        await asyncio.sleep(max(0,.2-(loop.time()-last_request)))
        last_request=loop.time()
        try:
            rows=await fetch(session,TE_URL+"/markets/historical/"+symbol,
                {"c":key,"d1":(today-timedelta(days=400)).isoformat(),"d2":today.isoformat()},json=True)
            result["series"][kind]=await executor(parse_te_history,rows)
            result["sources"][kind]="Trading Economics"
        except Exception as exc:
            result["errors"][kind]=error_message(exc)
            if isinstance(exc,SourceError) and str(exc).startswith("api.tradingeconomics.com: HTTP 429"):
                for pending in kinds[kinds.index(kind)+1:]:
                    result["errors"][pending]="Trading Economics rate limited; request deferred"
                break
    return result


def published_observations(series, today):
    end=today.isoformat()
    return {d:v for d,v in series.items() if d<=end}


def fresh(series, horizon=10, today=None):
    today = today or date.today()
    return bool(series) and (today-timedelta(days=horizon)).isoformat() <= max(series) <= today.isoformat()

async def eia_resilient(session, series, executor, weekly=False, today=None, eia_key="", fred_key="", prefer_fred=False, api_route="legacy", gate=None, weekly_report=None):
    # FRED republishes the same EIA spot series; no API subscription needed.
    # Return a stale observation only if all alternatives are stale or fail.
    today = today or date.today()
    errors = []
    candidates = []
    primary_name = "EIA API" if eia_key else "EIA"
    async def try_fred():
        try:
            data = await fred_api(session, series, executor, fred_key, today)
            if fresh(data, 10, today):
                return data, "FRED API", "; ".join(errors) or None
            candidates.append((data, "FRED API"))
            errors.append("FRED API historical data is stale")
        except Exception as exc:
            errors.append(error_message(exc))
        return None
    if not weekly and fred_key and prefer_fred:
        result = await try_fred()
        if result:
            return result
    try:
        if eia_key:
            primary = await gate.call(session,series,executor,eia_key,weekly,today,api_route) if gate else await eia_api(session,series,executor,eia_key,weekly,today,route=api_route)
        else:
            primary = await eia(session, series, executor, weekly)
        primary=published_observations(primary,today)
        if fresh(primary, 21 if weekly else 10, today):
            return primary, primary_name, "; ".join(errors) or None
        if primary:
            candidates.append((primary,primary_name))
        errors.append(f"{primary_name} historical data is stale")
    except Exception as exc:
        message=error_message(exc)
        errors.append(message)
    if not weekly and fred_key and not prefer_fred:
        result = await try_fred()
        if result:
            return result
    try:
        if weekly:
            report = await weekly_report.get(session) if weekly_report else await fetch(session,EIA_WPSR_URL,accept="text/csv, */*;q=0.8",timeout=25)
            fallback = await executor(parse_wpsr_csv,report,series,today)
            label = "EIA weekly petroleum report"
        else:
            symbol = FRED_SERIES[series]
            html = await fetch(session, FRED_URL, {"id":symbol,"cosd":(today-timedelta(days=450)).isoformat(),"coed":today.isoformat()}, accept="text/csv, */*;q=0.8",timeout=40)
            fallback = await executor(parse_fred, html, symbol)
            label = "EIA via FRED"
        fallback=published_observations(fallback,today)
        if fresh(fallback, 21 if weekly else 10, today):
            return fallback, label, "; ".join(errors)
        if fallback:
            candidates.append((fallback,label))
        errors.append(f"{label} data is stale")
    except Exception as exc:
        errors.append(error_message(exc))
    if candidates:
        data, label = max(candidates,key=lambda x:max(x[0]))
        return data,label,"; ".join(errors)
    return {},None,"; ".join(errors)

async def markets(session, config, executor, today=None, weekly_report=None):
    series, sources, errors = {}, {}, {}
    tasks = {}
    api_key=(config.get("eia_api_key") or "").strip()
    # The key is optional and only ever sent to the official EIA API domain.
    kwargs={"today":today, **({"eia_key":api_key,"api_route":config.get("eia_route","native"),"gate":EiaRequestGate()} if api_key else {})}
    fred_key=(config.get("fred_api_key") or "").strip()
    spot_kwargs={**kwargs, **({"fred_key":fred_key,"prefer_fred":config["provider"]=="fred"} if fred_key else {})}
    fuels=selected_fuels(config)
    gasoline=any(f in GASOLINE_FUELS for f in fuels)
    diesel="diesel" in fuels
    if config["provider"] == "trading_economics":
        tasks["te"] = te_markets(session,config.get("api_key",""),config["wholesale"] and gasoline,executor,today)
    else:
        tasks["oil"] = eia_resilient(session, "RWTC", executor,**spot_kwargs)
        if config["wholesale"] and gasoline:
            tasks["wholesale"] = eia_resilient(session, "EER_EPMRU_PF4_Y35NY_DPG", executor,**spot_kwargs)
    weekly_kwargs={**kwargs,**({"weekly_report":weekly_report} if weekly_report else {})}
    if config["regional"] and gasoline:
        tasks["supply"] = eia_resilient(session, f"WGTSTP{PADD[config['state']]}1", executor, weekly=True,**weekly_kwargs)
    if diesel and config["wholesale"]:
        tasks["diesel_wholesale"]=eia_resilient(session,"EER_EPD2DXL0_PF4_Y35NY_DPG",executor,**spot_kwargs)
    if diesel and config["regional"]:
        tasks["diesel_supply"]=eia_resilient(session,f"WDISTP{PADD[config['state']]}1",executor,weekly=True,**weekly_kwargs)
    results = await asyncio.gather(*tasks.values(), return_exceptions=True)
    for kind,result in zip(tasks,results):
        if isinstance(result,asyncio.CancelledError):
            raise result
        if isinstance(result,Exception):
            errors["oil" if kind=="te" else kind] = error_message(result)
            if kind=="te" and config["wholesale"] and gasoline:
                errors["wholesale"] = "Trading Economics market request failed"
            continue
        if kind=="te":
            series.update(result["series"])
            sources.update(result["sources"])
            errors.update(result["errors"])
        else:
            data, source, warning = result
            if data:
                series[kind] = data
                sources[kind] = source
            if warning:
                errors[kind] = warning
    today=today or date.today()
    for kind in tuple(series):
        series[kind]=published_observations(series[kind],today)
        if not series[kind]:
            series.pop(kind)
            sources.pop(kind,None)
            errors.setdefault(kind,"No published observations")
    return {"series":series,"sources":sources,"errors":errors}

REGIONAL_FRED = {1:"GASREGECW",2:"GASREGMWW",3:"GASREGGCW",4:"GASREGRMW",5:"GASREGWCW"}

def advanced_series(region):
    return {
        "regional_price":(f"EMM_EPMR_PTE_R{region}0_DPG","dollars per gallon"),
        "refinery_utilization":(f"W_NA_YUP_R{region}0_PER","percent"),
        "gasoline_production":(f"W_EPM0F_YPY_R{region}0_MBBLD","thousand barrels per day"),
        "gasoline_demand":("WGFUPUS2","thousand barrels per day"),
    }

def valid_indicator(kind, value):
    if value is None:
        return False
    if kind=="refinery_utilization":
        return 0<value<=110
    if kind=="regional_price":
        return 0<value<30
    return 0<=value<100000

def parse_advanced_report(text, region, today=None):
    """Parse exact regional weekly refinery series and national implied demand."""
    today=today or date.today()
    cutoff=(today-timedelta(days=450)).isoformat()
    rows=csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    required={"Date","Sourcekey","Frequency","Value","Units","Suppression_Flag"}
    if not rows.fieldnames or not required.issubset(rows.fieldnames):
        raise SourceError("EIA advanced weekly report CSV header missing")
    lookup={series:(kind,unit) for kind,(series,unit) in advanced_series(region).items() if kind!="regional_price"}
    result={}
    for row in rows:
        match=lookup.get(row.get("Sourcekey"))
        if not match or row.get("Frequency")!="Weekly" or (row.get("Suppression_Flag") or "").strip():
            continue
        kind,unit=match
        if row.get("Units")!=unit:
            continue
        try:
            day=date.fromisoformat(row["Date"]).isoformat()
            release=date.fromisoformat(row.get("Release_Date") or day).isoformat()
        except (ValueError,TypeError):
            continue
        value=number(row.get("Value"))
        if cutoff<=day<=release<=today.isoformat() and valid_indicator(kind,value):
            result.setdefault(kind,{})[day]=value
    return result

async def advanced_markets(session, cfg, executor, today, existing, base_errors, weekly_report=None):
    """Weekly optional inputs; one bounded EIA historical request per daily refresh."""
    region=PADD[cfg["state"]]
    symbol=REGIONAL_FRED[region]
    fred_key=(cfg.get("fred_api_key") or "").strip()
    eia_key=(cfg.get("eia_api_key") or "").strip()
    report={"series":{},"sources":{},"errors":{}}
    gasoline=any(f in GASOLINE_FUELS for f in selected_fuels(cfg))
    specs=advanced_series(region)
    if not gasoline:
        specs={k:v for k,v in specs.items() if k=="refinery_utilization"}
    async def get_regional():
        warning=None
        if fred_key:
            try:
                payload=await fetch(session,FRED_API_URL,{"series_id":symbol,"api_key":fred_key,
                    "file_type":"json","observation_start":(today-timedelta(days=450)).isoformat(),
                    "observation_end":today.isoformat()},json=True,timeout=9)
                return await executor(parse_fred_api,payload,today),"FRED API regional retail",None
            except SourceError as exc:
                warning=error_message(exc)
        try:
            raw=await fetch(session,FRED_URL,{"id":symbol,"cosd":(today-timedelta(days=450)).isoformat(),
                      "coed":today.isoformat()},accept="text/csv, */*;q=0.8",timeout=9)
            return await executor(parse_fred,raw,symbol),"EIA regional retail via FRED",warning
        except SourceError as exc:
            raise SourceError("; ".join(v for v in (warning,error_message(exc)) if v)) from None
    async def get_report():
        raw=await weekly_report.get(session,timeout=15) if weekly_report else await fetch(session,EIA_WPSR_URL,accept="text/csv, */*;q=0.8",timeout=15)
        return await executor(parse_advanced_report,raw,region,today)
    jobs={"report":get_report()}
    if gasoline:
        jobs["regional_price"]=get_regional()
    denied=any(any(f"api.eia.gov: HTTP {code}" in str(v) for code in (401,403,429)) for v in base_errors.values())
    # Gradually fill historical data without multiplying polling traffic.
    if eia_key and not denied:
        kinds=list(specs)
        kind=kinds[today.toordinal()%len(kinds)]
        if len(existing.get(kind,{}))<45:
            series=specs[kind][0]
            # All four are documented legacy series IDs served by the official v2 adapter.
            async def get_history():
                url,params=eia_request(series,True,"legacy")
                payload=await fetch(session,url,{"api_key":eia_key,**params},json=True,timeout=15)
                return await executor(parse_eia_api,payload,series,today)
            jobs["history:"+kind]=get_history()
    results=await asyncio.gather(*jobs.values(),return_exceptions=True)
    for name,value in zip(jobs,results):
        if isinstance(value,asyncio.CancelledError):
            raise value
        if isinstance(value,Exception):
            report["errors"][name]=error_message(value)
            continue
        if name=="report":
            for kind,series in value.items():
                if kind not in specs:
                    continue
                report["series"].setdefault(kind,{}).update(series)
                report["sources"][kind]="EIA weekly petroleum report"
            for kind in specs.keys()-{"regional_price"}-value.keys():
                report["errors"][kind]="EIA weekly report series missing"
        else:
            kind=name.split(":")[-1]
            series,label,warning=value if name=="regional_price" else (value,"EIA API historical",None)
            series={d:v for d,v in series.items() if d<=today.isoformat() and valid_indicator(kind,v)}
            if warning:
                report["errors"][kind]=warning
            if series:
                # Retain the newest published report values when there is overlap.
                current=report["series"].get(kind,{})
                report["series"][kind]={**series,**current}
                if not current or max(series)>max(current):
                    report["sources"][kind]=label
            else:
                report["errors"][kind]="No usable indicator observations"
    return report

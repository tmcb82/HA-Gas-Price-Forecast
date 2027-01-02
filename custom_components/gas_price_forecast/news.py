"""Bounded, read-only Tavily news retrieval; only screened metadata reaches AI."""
import asyncio
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
import json
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .const import GASOLINE_FUELS, PADD, STATES, selected_fuels

PRIMARY=("eia.gov","energy.gov","noaa.gov","weather.gov","fema.gov","gasprices.aaa.com","opec.org",
         "marathonpetroleum.com","valero.com","phillips66.com","pbfenergy.com","exxonmobil.com","chevron.com","bp.com","shell.com")
NEWS=("reuters.com","apnews.com","bloomberg.com","cnbc.com","wsj.com","ft.com","argusmedia.com","spglobal.com",
      "dispatch.com","10tv.com","nbc4i.com")
TAVILY_URL="https://api.tavily.com/search"
MAX_RESPONSE_BYTES=512*1024
MAX_ARTICLES=15
EASTERN=ZoneInfo("America/New_York")


class NewsSearchError(Exception):
    """Safe, fixed error message with no request, credential or response body."""


def valid_tavily_key(key):
    return isinstance(key,str) and 0<len(key.strip())<=256 and not any(ord(c)<=32 or ord(c)>=127 for c in key.strip())


def publisher(url):
    """Accept only original HTTPS links from known publishers."""
    if not isinstance(url,str) or len(url)>600 or any(ord(c)<=32 or ord(c)==127 for c in url) or "\\" in url:
        return None
    try:
        parsed=urlsplit(url)
        if parsed.scheme!="https" or not parsed.hostname or parsed.username is not None or parsed.password is not None or parsed.port not in (None,443):
            return None
        host=parsed.hostname.lower().rstrip(".")
    except ValueError:
        return None
    return next((p for p in PRIMARY+NEWS if host==p or host.endswith("."+p)),None)


def article_key(url):
    parsed=urlsplit(url)
    return parsed.hostname.lower().rstrip(".").removeprefix("www.")+parsed.path.rstrip("/")


def _publication_date(value):
    """Tavily reports an estimated publication/update date, not a verified timestamp."""
    if not isinstance(value,str) or len(value)>100:
        return None
    try:
        if len(value)==10:
            return date.fromisoformat(value)
        try:
            stamp=datetime.fromisoformat(value.replace("Z","+00:00"))
        except ValueError:
            stamp=parsedate_to_datetime(value)
        return stamp.astimezone(EASTERN).date() if stamp.tzinfo else stamp.date()
    except (ValueError,TypeError,OverflowError):
        return None


def _clean_text(value, limit):
    return " ".join("".join(c if c.isprintable() else " " for c in value[:limit*2]).split())[:limit] if isinstance(value,str) else ""


def screen_articles(results,day):
    """Bound and deduplicate search results. Undated/old/unapproved sources are omitted."""
    today=date.fromisoformat(day)
    cutoff=today-timedelta(days=3)
    articles={}; seen=set()
    for item in results:
        if not isinstance(item,dict):
            continue
        url=item.get("url"); source=publisher(url)
        published=_publication_date(item.get("published_date"))
        title=_clean_text(item.get("title"),180)
        snippet=_clean_text(item.get("content"),700)
        if not source or not published or not cutoff<=published<=today or not title or not snippet:
            continue
        key=article_key(url)
        if key in seen:
            continue
        seen.add(key)
        articles[f"A{len(articles)+1}"]={"url":url,"published":published.isoformat(),"publisher":source,
            "title":title,"snippet":snippet}
        if len(articles)>=MAX_ARTICLES:
            break
    return articles


def queries(config):
    state=STATES[config["state"]]
    metro=_clean_text(config.get("metro"),100)
    fuels=selected_fuels(config)
    products=" and ".join(name for name,enabled in (("gasoline",any(f in GASOLINE_FUELS for f in fuels)),("diesel","diesel" in fuels)) if enabled)
    return (
        f"{metro} {state} PADD {PADD[config['state']]} {products} refinery outage pipeline fuel supply wholesale prices",
        f"United States {products} refinery outage crude oil supply disruption EIA petroleum inventories",
        f"{metro} {state} {products} fuel demand severe weather supply disruption pump prices",
    )


async def _search(session,key,query):
    """One basic credit per request; do not follow redirects or retry automatically."""
    from aiohttp import ClientTimeout
    payload={"query":query,"topic":"news","time_range":"week","search_depth":"basic","max_results":5,
        "include_published_date":True,"filter_by_published_date":True,"include_domains":list(PRIMARY+NEWS),
        "include_answer":False,"include_raw_content":False,"include_images":False,"auto_parameters":False}
    try:
        async with session.post(TAVILY_URL,json=payload,headers={"Authorization":f"Bearer {key.strip()}","Accept":"application/json"},
                                timeout=ClientTimeout(total=15),allow_redirects=False) as response:
            if response.status in (401,403):
                raise NewsSearchError("Tavily rejected the API key or access")
            if response.status in (429,432,433):
                raise NewsSearchError("Tavily API rate limit or quota exceeded")
            if response.status!=200:
                raise NewsSearchError(f"Tavily HTTP {response.status}")
            body=bytearray()
            async for chunk in response.content.iter_chunked(16384):
                if len(body)+len(chunk)>MAX_RESPONSE_BYTES:
                    raise NewsSearchError("Tavily response exceeded the size limit")
                body.extend(chunk)
            try:
                result=json.loads(body)
            except (ValueError,RecursionError):
                raise NewsSearchError("Tavily returned invalid JSON") from None
            if not isinstance(result,dict) or not isinstance(result.get("results"),list):
                raise NewsSearchError("Tavily response is missing search results")
            return result["results"][:5]
    except NewsSearchError:
        raise
    except asyncio.TimeoutError:
        raise NewsSearchError("Tavily search timed out") from None
    except Exception:
        # Some client error representations contain headers or request details.
        raise NewsSearchError("Tavily connection failed") from None


async def search_articles(hass,config,day):
    """Three sequential searches; stop on the first failure, never use partial news."""
    from homeassistant.helpers.aiohttp_client import async_get_clientsession
    key=config.get("tavily_api_key")
    if not valid_tavily_key(key):
        raise NewsSearchError("Configure a Tavily API key in Gas Price Forecast options")
    session=async_get_clientsession(hass)
    results=[]
    for query in queries(config):
        results.extend(await _search(session,key,query))
    return screen_articles(results,day)

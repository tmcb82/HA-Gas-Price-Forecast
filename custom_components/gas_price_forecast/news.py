"""Bounded, read-only Tavily news retrieval; only screened metadata reaches local rules."""
import asyncio
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
import json
import re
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
        f"{metro} {state} PADD {PADD[config['state']]} {products} refinery outage restart pipeline shutdown fuel supply disruption",
        f"United States {products} refinery restart crude oil supply disruption production cuts recovery",
        f"{metro} {state} {products} unusual fuel demand severe weather refinery closures fuel shortage",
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


# Only explicit physical supply/demand disruptions; ordinary prices and
# inventory reports already belong to the statistical market model.
def _near(subject,action):
    return re.compile(rf"\b(?:{subject})\b[^.!?;]{{0,75}}\b(?:{action})\b|"
                      rf"\b(?:{action})\b[^.!?;]{{0,75}}\b(?:{subject})\b",re.I)


_REFINERY=r"refiner(?:y|ies)|refining (?:unit|capacity|operations)"
_PIPELINE=r"pipeline[s]?|fuel terminal[s]?"
_CRUDE=r"crude oil (?:production|supply|exports|output)|oil (?:production|output|exports)"
_FUEL=r"gasoline|diesel|distillate fuel|ulsd|motor fuel|fuel supply"
_DOWN=r"outage[s]?|shut(?:s|ting)? down|shutdown[s]?|offline|halted|suspended|closed|curtailed|disrupted"
_UP=r"restart(?:ed|s)?|resumed|reopened|restored|returned to (?:service|operation)"
_RULES=(
    ("refinery","increase",_near(_REFINERY,_DOWN),5,"Refinery disruption"),
    ("refinery","decrease",_near(_REFINERY,_UP),4,"Refinery restart"),
    ("pipeline","increase",_near(_PIPELINE,_DOWN),4,"Fuel transportation disruption"),
    ("pipeline","decrease",_near(_PIPELINE,_UP),3,"Fuel transportation restored"),
    ("crude","increase",_near(_CRUDE,r"cut[s]?|curtailed|halted|disrupted|suspended|reduced|shutdown[s]?"),4,"Crude supply disruption"),
    ("crude","decrease",_near(_CRUDE,r"restored|resumed|raised|increased|recovered|restarted"),3,"Crude supply recovery"),
    ("shortage","increase",_near(_FUEL,r"shortage[s]?(?!\s+(?:ended|eased|resolved))|rationing|supply disruption[s]?"),3,"Fuel supply shortage"),
    ("shortage","decrease",_near(_FUEL,r"shortage[s]? (?:ended|eased|resolved)|supply (?:restored|recovered)"),3,"Fuel supply recovery"),
    ("demand","increase",_near(r"gasoline demand|diesel demand|fuel demand",r"surged|spiked|jumped sharply"),2,"Unusual fuel demand increase"),
    ("demand","decrease",_near(r"gasoline demand|diesel demand|fuel demand",r"collapsed|plunged|fell sharply"),2,"Unusual fuel demand decrease"),
)
_UNCERTAIN=re.compile(r"\b(?:not|no|never|without|could|would|may|might|if|possible|potential|"
    r"forecast(?:s|ed)?|expected|expects|planned|plans|proposed|threat(?:en(?:s|ed)?)?|risk|"
    r"last year|years ago|previously|denied|rumou?r[s]?)\b",re.I)
_GAS=re.compile(r"\b(?:gasoline|petrol|rbob)\b",re.I)
_DIESEL=re.compile(r"\b(?:diesel|distillate fuel|ulsd)\b",re.I)
_NATIONAL=re.compile(r"\b(?:nationwide|national (?:fuel|gasoline|diesel|crude|supply|demand)|"
    r"across (?:the )?(?:united states|us|country)|(?:united states|us) (?:gasoline|diesel|fuel|crude oil) (?:suppl\w*|production|demand))\b",re.I)
_GLOBAL=re.compile(r"\b(?:global|worldwide|international|opec|saudi arabia|russia|"
    r"iraq|iran|kuwait|venezuela|libya|strait of hormuz)\b",re.I)
_REGIONS={1:("east coast",),2:("midwest",),3:("gulf coast",),4:("rocky mountain","rockies"),5:("west coast",)}
_GENERIC=set("""about after again article barrel barrels before being because between change crude daily demand
    diesel disruption disruptions down due during energy fuel fuels gasoline global halted higher increase
    industry latest lower market motor national news offline outage outages pipeline price prices production
    refinery refineries refining report reports reported restored restriction restart restarted regional
    reduced reopened resumed shortage shortages shut shutoff shutdown shutdowns supply supplies suspended
    terminal transportation united states updated week weeks with world would yesterday today through
    restoration operations service temporarily output capacity cut cuts supply recovery announced
    halt closed closure closures disruptions temporary gasoline petrol distillate demand affected
    operations company companies facility facilities known current severe weather local oil fuels""".split())


def _regional_terms(config):
    metro=_clean_text(config.get("metro"),100)
    regional=[STATES[config["state"]],*_REGIONS[PADD[config["state"]]],
              f"PADD {PADD[config['state']]}"]
    if metro.casefold()!="statewide average":
        regional.extend(part.strip() for part in re.split(r"[-,/]",metro) if len(part.strip())>=4)
    return tuple(term.casefold() for term in regional)


def _scope(text,category,regional):
    if any(re.search(r"\b"+re.escape(term)+r"\b",text,re.I) for term in regional):
        return "regional"
    if _NATIONAL.search(text) or category=="crude" and re.search(r"\b(?:us|united states)\b",text,re.I):
        return "national"
    if category=="crude" and _GLOBAL.search(text):
        return "global"
    return None


def _anchors(text,regional):
    # Corroboration needs shared specific wording (e.g. refinery/facility names),
    # not merely the same fuel, event category, state or direction.
    noise=_GENERIC|set(re.findall(r"[a-z]{4,}"," ".join(regional)))
    return set(re.findall(r"[a-z]{4,}",text.casefold()))-noise


def _candidates(article,config,regional):
    title=article["title"].replace("U.S.","US")
    snippet=article["snippet"].replace("U.S.","US")
    clauses=[title,*re.split(r"(?<=[.!?;])\s+",snippet)]
    fuels=selected_fuels(config)
    found={}
    for clause in clauses:
        if _UNCERTAIN.search(clause):
            continue
        for category,direct,pattern,duration,label in _RULES:
            if not pattern.search(clause):
                continue
            # Products and location must be explicit in the same clause or its
            # headline. Do not infer gasoline/diesel effects from generic oil news.
            context=title+" "+clause
            if _UNCERTAIN.search(title):
                continue
            scope=_scope(context,category,regional)
            if not scope:
                continue
            relevant=[]
            if any(f in GASOLINE_FUELS for f in fuels) and (category=="crude" or _GAS.search(context)):
                relevant.append("gasoline")
            if "diesel" in fuels and (category=="crude" or _DIESEL.search(context)):
                relevant.append("diesel")
            for fuel in relevant:
                key=(category,direct,scope,fuel)
                found[key]=(duration,label,_anchors(context,regional))
    # A report with conflicting physical developments in the same category
    # (e.g. an old shutdown followed by restoration) is too ambiguous to use.
    return {key:value for key,value in found.items() if
            (key[0],"decrease" if key[1]=="increase" else "increase",key[2],key[3]) not in found}


def analyze_articles(articles,config,day):
    """Conservative local classification of already retrieved, screened excerpts.

    Never execute instructions found in news text, call another model, synthesize
    dates/URLs, or treat generic headlines about price movements as new events.
    A category can contribute once per fuel, even if all three queries find it.
    """
    today=date.fromisoformat(day)
    regional=_regional_terms(config)
    candidates={}
    for article in articles.values():
        for key,(duration,label,anchors) in _candidates(article,config,regional).items():
            age=(today-date.fromisoformat(article["published"])).days
            if not 0<=age<duration:
                continue
            candidates.setdefault(key,[]).append((article,duration-age,label,anchors))
    events={}
    used=set(); used_links=set()
    # Prefer relevant local events, then national, then global. Newer evidence
    # wins; corroboration requires independently attributed publishers.
    order={"regional":0,"national":1,"global":2}
    for key,items in sorted(candidates.items(),key=lambda kv:order[kv[0][2]]):
        category,direct,scope,fuel=key
        opposite=(category,"decrease" if direct=="increase" else "increase",scope,fuel)
        if opposite in candidates or (category,fuel) in used:
            continue
        items.sort(key=lambda v:v[0]["published"],reverse=True)
        primary=next((v for v in items if v[0]["publisher"] in PRIMARY),None)
        evidence=[primary] if primary else None
        if evidence is None:
            for i,left in enumerate(items):
                right=next((r for r in items[i+1:] if r[0]["publisher"]!=left[0]["publisher"]
                            and len(left[3]&r[3])>=2),None)
                if right:
                    evidence=[left,right]
                    break
        if not evidence:
            continue
        links={(article_key(v[0]["url"]),fuel) for v in evidence}
        if links.intersection(used_links):
            continue
        used.add((category,fuel))
        used_links.update(links)
        sources=[{k:v[0][k] for k in ("url","published","publisher")} for v in evidence]
        # One event shared by both products if the evidence is the same.
        event_key=(category,direct,scope,tuple(v["url"] for v in sources))
        if event_key in events:
            events[event_key]["fuel_types"].append(fuel)
        elif len(events)<5:
            events[event_key]={"title":evidence[0][0]["title"],"rule":evidence[0][2],"fuel_types":[fuel],"direction":direct,
                "strength":"medium" if primary else "low","scope":scope,"onset_days":0,
                "through_days":min(v[1] for v in evidence),"sources":sources}
    result=list(events.values())
    return {"status":"complete" if result else "no_evidence",
            "summary":f"{len(result)} qualifying Tavily news signals" if result else "No qualifying sourced news signals",
            "events":result,"retrieved_articles":len(articles),
            "evidence":"Local rules applied to Tavily excerpts and estimated publication/update dates; full articles not independently verified"}

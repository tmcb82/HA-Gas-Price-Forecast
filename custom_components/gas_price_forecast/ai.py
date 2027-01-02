"""Tavily news, optional Gemini analysis and independently validated adjustments."""
from datetime import date, datetime, time, timedelta, timezone
from statistics import mean
from zoneinfo import ZoneInfo

from .const import HORIZONS, GASOLINE_FUELS
from .learning import direction
from .news import search_articles, analyze_articles, valid_tavily_key, NewsSearchError
from .gemini import selected_agent, analyze_with_gemini, discover_gemini_agents, learning_key, NONE

EASTERN=ZoneInfo("America/New_York")
RESEARCH_TIMES=(time(6,30),time(12,30),time(17,30))
RESEARCH_LABELS=tuple(t.isoformat(timespec="minutes") for t in RESEARCH_TIMES)
# Separate learning from previous provider-generated reports.
ANALYZER="tavily_local_v1"
STRENGTH={"low":.02,"medium":.05,"high":.10}
MAX_SIGNAL=.10
MIN_COMPARISON_SIGNAL=.005
_NOT_FETCHED=object()


def scheduled_at(now):
    """All three actual Eastern calendar-day times, DST aware."""
    day=now.astimezone(EASTERN).date()
    return tuple(datetime.combine(day,t,EASTERN) for t in RESEARCH_TIMES)


def current_slot(now):
    instant=now.astimezone(timezone.utc)
    return next((i for i,t in reversed(tuple(enumerate(scheduled_at(now)))) if t.astimezone(timezone.utc)<=instant),None)


def next_run(now):
    instant=now.astimezone(timezone.utc)
    for t in scheduled_at(now):
        if t.astimezone(timezone.utc)>instant:
            return t.astimezone(timezone.utc)
    return datetime.combine(now.astimezone(EASTERN).date()+timedelta(days=1),RESEARCH_TIMES[0],EASTERN).astimezone(timezone.utc)


def signals(analysis,origin,fuel="regular"):
    """Signed, bounded USD/gal candidate effect, with explicit relevance/duration."""
    if not analysis or analysis.get("status")!="complete":
        return {}
    age=(date.fromisoformat(origin)-date.fromisoformat(analysis["day"])).days
    if age not in (0,1):
        return {}
    result={}
    for h in HORIZONS:
        gross=0.0
        for event in analysis["events"]:
            types=event.get("fuel_types",["regular"])
            if fuel not in types and not (fuel in GASOLINE_FUELS and "gasoline" in types):
                continue
            if event["onset_days"]<=age+h<=event["through_days"]:
                scale={"regional":1.0,"national":.7,"global":.5}[event["scope"]]
                gross+=STRENGTH[event["strength"]]*scale*(1 if event["direction"]=="increase" else -1)
        result[str(h)]=round(max(-MAX_SIGNAL,min(MAX_SIGNAL,gross)),4)
    return result


def learn_weights(rows,threshold):
    """Select on older completed pairs and independently check the recent half."""
    result={}
    for h in HORIZONS:
        trials=[r for r in rows if str(r["horizon"])==str(h) and abs(r["candidate_change"]-r["baseline_change"])>=MIN_COMPARISON_SIGNAL]
        trials.sort(key=lambda r:r["day"])
        stats={"samples":len(trials),"weight":0.0}
        result[str(h)]=stats
        if len(trials)<12:
            continue
        holdout=trials[len(trials)//2:]
        # Purge training comparisons whose target price was not yet known at
        # the first holdout origin (especially important for long horizons).
        train=[r for r in trials[:len(trials)//2] if r["target"]<=holdout[0]["day"]]
        if len(train)<6 or len(holdout)<6:
            continue
        stats.update(training_samples=len(train),holdout_samples=len(holdout))
        def metric(records,w):
            changes=[r["baseline_change"]+w*(r["candidate_change"]-r["baseline_change"]) for r in records]
            return (mean(abs(r["actual_change"]-v) for r,v in zip(records,changes)),
                    mean(direction(r["actual_change"],threshold)==direction(v,threshold) for r,v in zip(records,changes)))
        def improves(base,adjusted):
            return base[0]>0 and adjusted[0]<=base[0]*.95 and adjusted[1]>=base[1]
        train_base=metric(train,0)
        choices=[w for w in ((.25,.5) if len(trials)>=24 else (.25,)) if improves(train_base,metric(train,w))]
        if not choices:
            continue
        weight=min(choices,key=lambda w:metric(train,w)[0])
        base=metric(holdout,0); hybrid=metric(holdout,weight)
        stats.update(holdout_samples=len(holdout),baseline_mae=round(base[0],4),candidate_mae=round(hybrid[0],4))
        if improves(base,hybrid):
            stats["weight"]=weight
    return result


def compare_analyzers(local_rows,gemini_rows,threshold):
    """Select Gemini only on same-report paired outcomes and a chronological holdout.

    Historical local-only trials remain eligible for local learning but do not
    count as a head-to-head comparison. No same-day or mismatched snapshot can
    inflate the sample count; the weight is selected only on the older half.
    """
    result={}
    gemini={(r["day"],str(r["horizon"])):r for r in gemini_rows}
    for horizon in HORIZONS:
        h=str(horizon)
        pairs=[]
        for left in local_rows:
            if str(left["horizon"])!=h or left.get("report_id") is None:
                continue
            right=gemini.get((left["day"],h))
            if not right or any(left.get(k)!=right.get(k) for k in
                    ("report_id","target","origin_price","baseline_change","actual_change")):
                continue
            if max(abs(r["candidate_change"]-r["baseline_change"]) for r in (left,right))>=MIN_COMPARISON_SIGNAL:
                pairs.append((left,right))
        pairs.sort(key=lambda pair:pair[0]["day"])
        stats={"samples":len(pairs),"winner":"local_rules","gemini_weight":0.0}
        result[h]=stats
        if len(pairs)<12:
            continue
        holdout=pairs[len(pairs)//2:]
        train=[pair for pair in pairs[:len(pairs)//2] if pair[0]["target"]<=holdout[0][0]["day"]]
        if len(train)<6 or len(holdout)<6:
            continue
        stats.update(training_samples=len(train),holdout_samples=len(holdout))
        def metric(records,method,weight):
            predictions=[pair[method]["baseline_change"]+weight*(pair[method]["candidate_change"]-pair[method]["baseline_change"]) for pair in records]
            actual=[pair[method]["actual_change"] for pair in records]
            return (mean(abs(a-p) for a,p in zip(actual,predictions)),
                    mean(direction(a,threshold)==direction(p,threshold) for a,p in zip(actual,predictions)))
        def improves(old,new):
            return old[0]>0 and new[0]<=old[0]*.95 and new[1]>=old[1]
        options=(.25,.5) if len(pairs)>=24 else (.25,)
        train_base=metric(train,0,0)
        weights=[]
        for method in (0,1):
            good=[w for w in options if improves(train_base,metric(train,method,w))]
            weights.append(min(good,key=lambda w:metric(train,method,w)[0]) if good else 0.0)
        lw,gw=weights
        hold_base=metric(holdout,0,0)
        hold_local=metric(holdout,0,lw)
        hold_gemini=metric(holdout,1,gw)
        stats.update(local_weight=lw,tested_gemini_weight=gw,baseline_mae=round(hold_base[0],4),
            local_mae=round(hold_local[0],4),gemini_mae=round(hold_gemini[0],4),
            local_direction_accuracy=round(hold_local[1],4),gemini_direction_accuracy=round(hold_gemini[1],4))
        if gw and improves(metric(train,0,lw),metric(train,1,gw)) and improves(hold_base,hold_gemini) and improves(hold_local,hold_gemini):
            stats.update(winner="gemini",gemini_weight=gw)
    return result


def overlay(baseline,analysis,learned,origin,threshold,fuel="regular"):
    """Keep the statistical forecast exactly intact until a weight passes evaluation."""
    sig=signals(analysis,origin,fuel)
    output={}; trials={}
    for h,p in baseline.items():
        current=round(p["price"]-p["change"],4)
        candidate=round(max(-current,p["change"]+sig.get(h,0)),4)
        weight=learned.get(h,{}).get("weight",0)
        adjusted=round(p["change"]+weight*(candidate-p["change"]),4)
        applied=round(adjusted-p["change"],4)
        trials[h]={"target":p["date"],"origin_price":current,"baseline_change":p["change"],
                   "candidate_change":candidate,"applied_change":adjusted,"weight":weight}
        info={"baseline_change":p["change"],"baseline_price":p["price"],"baseline_confidence":p.get("confidence"),
              "baseline_method":p.get("method"),"candidate_change":candidate,"adjustment":applied,
              "weight":weight,"learning":learned.get(h,{}),"analysis_day":analysis.get("day") if analysis else None}
        if applied:
            output[h]={**p,"price":round(current+adjusted,4),"change":adjusted,"trend":direction(adjusted,threshold),
                       "confidence":None,"confidence_reason":p.get("confidence_reason") or "ai_adjusted_unvalidated",
                       "method":"provisional","low":None,"high":None,"direction_probabilities":None,
                       "ai_assistance":info}
        else:
            output[h]={**p,"ai_assistance":info}
    return output,trials


def configuration_error(config):
    if not valid_tavily_key(config.get("tavily_api_key")):
        return {"status":"news_search_not_configured","error_detail":"Enter a Tavily API key in Gas Price Forecast Configure"}
    return None


async def research(hass,config,day):
    """Retrieve once, analyze locally and optionally send the same excerpts to Gemini."""
    articles=await search_articles(hass,config,day)
    local=analyze_articles(articles,config,day)
    gemini=await analyze_with_gemini(hass,config,day,articles)
    return {**local,"gemini":gemini}


async def _research_result(hass,config,day,trigger):
    try:
        result=await research(hass,config,day)
    except NewsSearchError as exc:
        result={"status":"failed","error":"News search failed","error_detail":str(exc)}
    except Exception as exc:
        # Do not expose raw response bodies, request details or credential values.
        result={"status":"failed","error":type(exc).__name__}
    return {**result,"research_method":"tavily","analysis_method":"hybrid" if result.get("gemini",{}).get("status") in ("complete","no_evidence") else "local_rules","trigger":trigger,
            "checked_at":datetime.now(timezone.utc).isoformat()}


async def _claim_and_run(hass,database,entry_id,config,day,slot,trigger):
    """Reserve before network access; even failed/interrupted requests consume one slot."""
    db=hass.async_add_executor_job
    attempt=await db(database.claim_ai_update,entry_id,day,ANALYZER,slot,trigger)
    if attempt is None:
        return None
    result=await _research_result(hass,config,day,trigger)
    await db(database.complete_ai_update,entry_id,attempt,ANALYZER,result)
    return {**result,"day":day,"agent":ANALYZER,"slot":slot,"report_id":attempt}


async def scheduled_research(hass,database,entry_id,config,now):
    """Catch up only the latest due window; never replay missed earlier windows."""
    if not config.get("forecast") or not config.get("ai_enabled"):
        return None
    if configuration_error(config):
        return None
    day=now.astimezone(EASTERN).date().isoformat()
    slot=current_slot(now)
    analysis=await hass.async_add_executor_job(database.latest_ai,entry_id,day)
    if slot is not None and (not analysis or analysis["day"]!=day or analysis["slot"]!=slot):
        result=await _claim_and_run(hass,database,entry_id,config,day,slot,"scheduled")
        if result is not None:
            return result
        # An extra manual record or a concurrent/restarted attempt may already
        # have reserved this slot. Reuse the newest report without requesting again.
        analysis=await hass.async_add_executor_job(database.latest_ai,entry_id,day)
    return analysis


async def manual_research(hass,database,entry_id,config,now):
    """Explicit request; satisfy an unclaimed elapsed window or add a manual report."""
    if not config.get("forecast") or not config.get("ai_enabled"):
        return {"status":"disabled"}
    problem=configuration_error(config)
    if problem:
        return problem
    day=now.astimezone(EASTERN).date().isoformat()
    slot=current_slot(now)
    result=await _claim_and_run(hass,database,entry_id,config,day,slot,"manual")
    if result is None and slot is not None:
        result=await _claim_and_run(hass,database,entry_id,config,day,None,"manual")
    return result if result is not None else {"status":"storage_unavailable"}


async def daily_assistance(hass,database,entry_id,config,baseline,observed,origin,mode,now,fuel="regular",*,analysis=_NOT_FETCHED):
    """Reuse latest window report for each fuel; keep one independent learning pair per day."""
    if not config.get("forecast") or not config.get("ai_enabled"):
        return baseline,{"status":"disabled"}
    day=now.astimezone(EASTERN).date().isoformat()
    info={"provider":"Tavily","research_method":"tavily","analysis_method":"local_rules",
          "scheduled_times_eastern":list(RESEARCH_LABELS),"next_analysis":next_run(now).isoformat()}
    problem=configuration_error(config)
    if problem:
        return baseline,{**info,**problem}
    db=hass.async_add_executor_job
    try:
        if analysis is _NOT_FETCHED:
            analysis=await scheduled_research(hass,database,entry_id,config,now)
        if not analysis:
            return baseline,{**info,"status":"waiting_for_analysis"}
        if analysis["agent"]!=ANALYZER:
            return baseline,{**info,"status":"waiting_for_tavily_analysis"}
        age=(date.fromisoformat(day)-date.fromisoformat(analysis["day"])).days
        if age not in (0,1):
            return baseline,{**info,"status":"waiting_for_analysis"}
        info.update(analysis=analysis)
        agent=selected_agent(config)
        if analysis["status"] not in ("complete","no_evidence"):
            return baseline,{**info,"status":"analysis_"+analysis["status"],
                "gemini_status":"disabled" if agent==NONE else "skipped_news_unavailable"}
        gemini=analysis.get("gemini") or {"status":"awaiting_analysis"}
        if agent==NONE:
            gemini={"status":"disabled"}
        elif gemini.get("agent")!=agent:
            gemini={"status":"awaiting_analysis","agent":agent}
        elif gemini.get("status") in ("complete","no_evidence"):
            # A report cached before an agent was reconfigured or disabled may
            # not be used to adjust prices under a different configuration.
            try:
                current=discover_gemini_agents(hass,agent).get(agent)
            except Exception:
                current=None
            if not current or not current["available"]:
                gemini={"status":"agent_unavailable","agent":agent,
                    "error_detail":"Gemini is no longer eligible; using local analysis"}
        info["gemini_status"]=gemini.get("status","awaiting_analysis")
        if gemini.get("error_detail"):
            info["gemini_warning"]=gemini["error_detail"]
        if origin!=day or not baseline:
            return baseline,{**info,"status":"retail_data_not_current"}
        use_gemini=gemini.get("status") in ("complete","no_evidence")
        key=learning_key(agent) if use_gemini else None
        if use_gemini:
            try:
                feedback=await db(database.ai_feedback_many,entry_id,day,observed,(ANALYZER,key),
                    config["provider"],mode,config["threshold"],fuel)
                rows=feedback[ANALYZER]
                gemini_rows=feedback[key]
            except Exception as exc:
                # A failed combined read must not disable viable local learning.
                info.update(gemini_status="evaluation_failed",gemini_warning=type(exc).__name__)
                use_gemini=False
        if not use_gemini:
            rows=await db(database.ai_feedback,entry_id,day,observed,ANALYZER,config["provider"],mode,config["threshold"],fuel)
        learned=learn_weights(rows,config["threshold"])
        info["learning"]=learned
        if not use_gemini and analysis["status"]=="no_evidence":
            return baseline,{**info,"status":"no_evidence"}
        adjusted,local_trials=overlay(baseline,analysis,learned,origin,config["threshold"],fuel)
        comparisons={ANALYZER:local_trials}
        info["selected_analyzers"]={h:"local_rules" for h in baseline}
        if use_gemini:
            try:
                paired=compare_analyzers(rows,gemini_rows,config["threshold"])
                independent=learn_weights(gemini_rows,config["threshold"])
                info.update(gemini_learning=independent,paired_learning=paired,analysis_method="hybrid")
                gemini_weights={h:{**s,"weight":s["gemini_weight"]} for h,s in paired.items()}
                gemini_output,gemini_trials=overlay(baseline,{**gemini,"day":analysis["day"]},
                    gemini_weights,origin,config["threshold"],fuel)
                comparisons[key]=gemini_trials
                for h in baseline:
                    selected=paired.get(h,{}).get("winner","local_rules")
                    info["selected_analyzers"][h]=selected
                    if selected=="gemini":
                        adjusted[h]=gemini_output[h]
                        local_trials[h].update(weight=0.0,applied_change=baseline[h]["change"])
                    else:
                        gemini_trials[h].update(weight=0.0,applied_change=baseline[h]["change"])
                    adjusted[h]["ai_assistance"].update(selected_analyzer=selected,
                        local_candidate_change=local_trials[h]["candidate_change"],
                        gemini_candidate_change=gemini_trials[h]["candidate_change"])
            except Exception as exc:
                # Keep a usable, independently validated local forecast even
                # if Gemini-specific evaluation/storage lookup fails.
                info.update(gemini_status="evaluation_failed",gemini_warning=type(exc).__name__,
                    analysis_method="local_rules")
                adjusted,local_trials=overlay(baseline,analysis,learned,origin,config["threshold"],fuel)
                comparisons={ANALYZER:local_trials}
                use_gemini=False
                info["selected_analyzers"]={h:"local_rules" for h in baseline}
        if analysis["day"]==day and (analysis["status"]=="complete" or use_gemini and gemini["status"]=="complete"):
            # A report can be useful to gasoline but irrelevant to diesel,
            # or expire before a particular horizon. Do not consume that
            # fuel/horizon's first daily slot without a measurable candidate.
            # Keep a zero-signal candidate on either side of a meaningful pair.
            meaningful={h for trials in comparisons.values() for h,p in trials.items()
                        if abs(p["candidate_change"]-p["baseline_change"])>=MIN_COMPARISON_SIGNAL}
            if meaningful:
                await db(database.record_ai_comparisons,entry_id,day,config["provider"],mode,config["threshold"],
                    {agent:{h:p for h,p in trials.items() if h in meaningful}
                     for agent,trials in comparisons.items()},fuel,analysis.get("report_id"))
        applied=any(p["ai_assistance"]["adjustment"] for p in adjusted.values())
        if not applied and analysis["status"]=="no_evidence" and (not use_gemini or gemini.get("status")!="complete"):
            return baseline,{**info,"status":"no_evidence"}
        return adjusted,{**info,"status":"applied" if applied else "comparison_only"}
    except Exception as exc:
        return baseline,{**info,"status":"ai_error","error":type(exc).__name__}

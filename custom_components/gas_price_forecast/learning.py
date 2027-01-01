"""Local cycle detection, chronological model selection, and live forecast evaluation."""
from datetime import date, timedelta
from statistics import mean, median
from collections import Counter
from copy import deepcopy
from functools import lru_cache
from .const import FUELS

@lru_cache(maxsize=8192)
def shift(day, days):
    return (date.fromisoformat(day)+timedelta(days=days)).isoformat()

def bounded(value, low, high):
    return min(high,max(low,value))

def cycle_profile(local, day, threshold=.05):
    """Learn from completed contiguous cycles known by the forecast origin."""
    jump_threshold=max(.08,threshold)
    previous=None
    last_jump=None
    intervals=[]
    jumps=[]
    declines=[]
    cutoff=shift(day,-150)
    for d in sorted(k for k in local if cutoff<=k<=day):
        if previous is None or shift(previous,1)!=d:
            last_jump=None
        else:
            delta=local[d]-local[previous]
            if delta>=jump_threshold:
                if last_jump is not None:
                    gap=(date.fromisoformat(d)-date.fromisoformat(last_jump)).days
                    if 2<=gap<=45:
                        intervals.append(gap)
                last_jump=d
                jumps.append(delta)
            elif last_jump is not None and delta<=0:
                declines.append(delta)
        previous=d
    if last_jump is None or previous!=day or len(intervals)<3 or not jumps:
        return None
    age=(date.fromisoformat(day)-date.fromisoformat(last_jump)).days
    at_risk=[n for n in intervals if n>age]
    return {"age":age,"intervals":intervals,"cycle_count":len(intervals),
            "typical_interval":median(intervals),"typical_increase":median(jumps),
            "daily_decline":median(declines) if declines else 0,
            "at_risk":at_risk}

def cycle_probability(profile, horizon):
    if not profile or len(profile["at_risk"])<3:
        return None
    age=profile["age"]
    return sum(n<=age+horizon for n in profile["at_risk"])/len(profile["at_risk"])

def cycle_delta(profile, horizon):
    probability=cycle_probability(profile,horizon)
    if probability is None:
        return None
    # Expected net change, allowing for subsequent cycles over longer horizons.
    interval=profile["typical_interval"]
    extra=sum(max(0,(horizon-(n-profile["age"]))//interval) for n in profile["at_risk"] if n<=profile["age"]+horizon)/len(profile["at_risk"])
    return bounded(profile["daily_decline"]*horizon+profile["typical_increase"]*(probability+extra),-.8,.8)

def blend(candidates, weights):
    pairs=[(candidates[m],w) for m,w in weights.items() if m in candidates and w>0]
    return sum(v*w for v,w in pairs)/sum(w for _,w in pairs) if pairs else candidates.get("persistence",0.0)

def weights_from_errors(errors):
    if not errors:
        return {"persistence":1.0}
    # Error floor prevents unrealistically large weights for small validation sets.
    weights={name:1/(.035+error)**2 for name,error in errors.items()}
    total=sum(weights.values())
    return {name:w/total for name,w in weights.items()}

def choose_weights(scored):
    """Select a blend only if it improves on persistence on development folds."""
    if not scored:
        return {"persistence":1.0}
    counts=Counter(model for candidates,_ in scored for model in candidates)
    names={model for model,count in counts.items() if count>=.6*len(scored)}
    if not names:
        return {"persistence":1.0}
    errors={m:mean(abs(c.get(m,c["persistence"])-y) for c,y in scored) for m in sorted(names)}
    weights=weights_from_errors(errors)
    baseline=errors.get("persistence",float("inf"))
    ensemble_error=mean(abs(blend(c,weights)-y) for c,y in scored)
    if ensemble_error>=baseline:
        return {"persistence":1.0}
    return weights

def reconcile_weights(weights, live):
    """Use only completed forecasts, conserving the historical validation signal."""
    if not live or live.get("count",0)<12:
        return weights
    errors=live.get("model_mae",{})
    if len(errors)<2 or "persistence" not in errors:
        return weights
    eligible={m:x for m,x in errors.items() if x<=errors["persistence"]}
    if not eligible:
        return weights
    live_weights=weights_from_errors(eligible)
    return {m:.65*weights.get(m,0)+.35*live_weights.get(m,0) for m in sorted(set(weights)|set(live_weights))}

def direction(delta, threshold):
    return "rising" if delta>=threshold else "falling" if delta<=-threshold else "stable"

def record_forecasts(ledger, forecasts, observed, day, mode, threshold, now, provider, score_existing=True):
    """One immutable forecast per fuel, origin and horizon; score exact dates."""
    if score_existing:
        cutoff=shift(now,-450)
        ledger={k:v for k,v in ledger.items() if v.get("fuel") in FUELS and v.get("origin","")>=cutoff}
        for record in ledger.values():
            if record.get("actual_change") is not None:
                continue
            target=record.get("target")
            actual=observed.get(record["fuel"],{}).get(target)
            if target and target<=now and actual is not None and "origin_price" in record:
                record["actual_change"]=round(actual-record["origin_price"],4)
    if day!=now:
        return ledger
    for fuel,predictions in forecasts.items():
        price=observed.get(fuel,{}).get(day)
        if fuel not in FUELS or price is None:
            continue
        for horizon,pred in predictions.items():
            key=f"{fuel}:{day}:{horizon}"
            if key in ledger:
                continue
            fuel_mode=mode.get(fuel,"local_only") if isinstance(mode,dict) else mode
            ledger[key]={"fuel":fuel,"origin":day,"target":pred["date"],"horizon":horizon,
                         "origin_price":price,"predicted_change":pred["change"],
                         "candidate_changes":pred.get("candidate_changes",{}),
                         "method":pred["method"],"data_mode":fuel_mode,"threshold":threshold,
                         "provider":provider,"actual_change":None,"prediction":deepcopy(pred)}
    return ledger

def evaluate_ledger(ledger, day, provider, mode, threshold):
    """Model performance and residuals grouped independently by fuel and horizon."""
    groups={}
    cutoff=shift(day,-180)
    for r in ledger.values():
        fuel=r.get("fuel")
        fuel_mode=mode.get(fuel,"local_only") if isinstance(mode,dict) else mode
        actual=r.get("actual_change")
        if (fuel not in FUELS or actual is None or r.get("target","")>day or r.get("provider")!=provider
                or r.get("data_mode")!=fuel_mode or r.get("threshold")!=threshold
                or r.get("origin","")<cutoff):
            continue
        groups.setdefault((fuel,r["horizon"]),[]).append(r)
    result={}
    for (fuel,h),records in groups.items():
        records=sorted(records,key=lambda r:r["origin"])
        residuals=[r["actual_change"]-r["predicted_change"] for r in records]
        validated=[r for r in records if r.get("method")!="provisional"]
        validated_residuals=[r["actual_change"]-r["predicted_change"] for r in validated]
        model_errors={}
        for r in validated:
            for m,v in r.get("candidate_changes",{}).items():
                model_errors.setdefault(m,[]).append(abs(r["actual_change"]-v))
        result.setdefault(fuel,{})[h]={"count":len(records),"validated_count":len(validated),
            "mae":round(mean(abs(x) for x in residuals),4),
            "direction_accuracy":round(100*mean(direction(r["actual_change"],threshold)==direction(r["predicted_change"],threshold) for r in records),1),
            "model_mae":{m:mean(values) for m,values in model_errors.items() if len(values)>=12 and len(values)==len(validated)},
            "validated_residuals":validated_residuals[-90:]}
    return result

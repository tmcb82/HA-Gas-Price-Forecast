"""Source availability and forecast orchestration, independent of Home Assistant."""
from datetime import date
from copy import deepcopy
from .forecast import forecast, shift
from .const import HORIZONS,ADVANCED_MARKET_KINDS

def build_forecasts(history, market, day, config, mode="market", performance=None):
    series=history.get("regular",{})
    if day not in series:
        return {}
    predictions=forecast(series,market,day,config["provider"],config["threshold"],force_provisional=mode!="market",live=(performance or {}).get("regular",{}))
    for prediction in predictions.values():
        prediction["data_mode"]=mode
    return {"regular":predictions}



class ForecastCache:
    """A single in-memory result, invalidated by any relevant input change."""

    def __init__(self):
        self._inputs=None
        self._result=None

    def build(self,history,market,day,config,mode="market",performance=None):
        inputs=(history.get("regular",{}),market,day,config["provider"],config["threshold"],mode,(performance or {}).get("regular",{}))
        if self._inputs is not None and inputs==self._inputs:
            return deepcopy(self._result)
        result=build_forecasts(history,market,day,config,mode,performance)
        # The coordinator's history and market dictionaries can be updated in
        # place. Snapshot the inputs and results rather than retaining aliases.
        self._inputs=deepcopy(inputs)
        self._result=deepcopy(result)
        return result


def regular_storage(saved):
    """Retain regular observations and forecasts in their existing storage format."""
    result=dict(saved)
    for key in ("history","observed"):
        series=saved.get(key,{}).get("regular",{})
        result[key]={"regular":series} if series else {}
    cached=saved.get("cached")
    if cached:
        prices=cached.get("prices",{}).get("regular",{})
        result["cached"]={**cached,"prices":{"regular":prices}} if "current" in prices else None
    result["forecast_ledger"]={k:v for k,v in saved.get("forecast_ledger",{}).items() if v.get("fuel")=="regular"}
    return result



def merge_market_observations(market,source_names,report):
    """Merge observations without relabeling a newer cached value as an older fallback."""
    for kind,series in report["series"].items():
        if not series:
            continue
        existing=market.setdefault(kind,{})
        if kind in report["sources"] and (not existing or max(series)>=max(existing)):
            source_names[kind]=report["sources"][kind]
        existing.update(series)


def active_market(market, cfg, now, source_names):
    requested=["oil"] + (["wholesale"] if cfg["wholesale"] else []) + (["supply"] if cfg["regional"] else [])
    latest={}
    active={}
    states={}
    for kind in requested:
        values=market.get(kind,{})
        if not values:
            states[kind]="missing"
            continue
        day=max(values)
        latest[kind]={"date":day,"value":values[day],"source":source_names.get(kind)}
        stale=day<shift(now,-(21 if kind=="supply" else 10))
        states[kind]="stale" if stale else "available"
        if not stale:
            active[kind]=values
    if "oil" in active:
        mode="market"
    elif "wholesale" in active:
        mode="partial_market"
    else:
        mode="local_only"
        active={}
    if cfg.get("advanced_market",True):
        for kind in ADVANCED_MARKET_KINDS:
            values=market.get(kind,{})
            if values and shift(now,-21)<=max(values)<=now:
                active[kind]=values
    return latest,active,states,mode



COLLECTING_DATA = "Collecting data"


def missing_value_presentation(value, reason):
    """Only replace an absent value when insufficient history is the known cause."""
    if value is None and reason == "insufficient_history":
        return COLLECTING_DATA
    return value


def expected_change(predictions):
    """Earliest significant direction, or No Change across every forecast horizon."""
    for horizon in HORIZONS:
        prediction = predictions.get(str(horizon), {})
        direction = prediction.get("trend")
        if direction in ("rising", "falling"):
            return ("Increase" if direction == "rising" else "Decrease", horizon, prediction)
        if direction != "stable":
            if prediction.get("confidence_reason") == "insufficient_history":
                return COLLECTING_DATA, None, prediction
            return None, None, {}
    horizon = HORIZONS[-1]
    return "No Change", horizon, predictions[str(horizon)]


def confidence_presentation(prediction):
    """Use numeric percentages when available, without a unit on text states."""
    confidence = prediction.get("confidence")
    if confidence is not None:
        return confidence, "%"
    return missing_value_presentation(None, prediction.get("confidence_reason")), None

def next_change_presentation(predictions):
    """Preserve an actual forecast date; distinguish insufficient history from unknown."""
    for horizon in HORIZONS:
        prediction = predictions.get(str(horizon), {})
        if prediction.get("trend") in ("rising", "falling"):
            try:
                return date.fromisoformat(prediction.get("date"))
            except (TypeError, ValueError):
                return None
    if any(predictions.get(str(h), {}).get("confidence_reason") == "insufficient_history" for h in HORIZONS):
        return COLLECTING_DATA
    return None


def refueling_recommendation(predictions, now):
    """Use the first future threshold crossing, not an invented event date."""
    future=[(h,predictions[str(h)]) for h in HORIZONS if str(h) in predictions and predictions[str(h)].get("date","")>=now]
    increase=next(((h,p) for h,p in future if p.get("trend")=="rising"),None)
    first_change=next(((h,p) for h,p in future if p.get("trend") in ("rising","falling")),None)
    result={"action":None,"days_until_increase":None,"expected_increase":None,"increase_date":None,"decision_reason":"forecast_missing","increase_reason":"forecast_missing"}
    if not future:
        return result
    if increase:
        h,p=increase
        result.update(days_until_increase=(date.fromisoformat(p["date"])-date.fromisoformat(now)).days,
                      expected_increase=p["change"],increase_date=p["date"],
                      increase_confidence=p.get("confidence"),increase_provisional=p.get("method")=="provisional",increase_reason=None)
    else:
        result["increase_reason"]="insufficient_history" if any(p.get("confidence_reason")=="insufficient_history" for _,p in future) else "no_increase_predicted"
    target=first_change[1] if first_change else future[-1][1]
    if target.get("confidence_reason")=="insufficient_history":
        result.update(action=COLLECTING_DATA,decision_reason="insufficient_history")
    elif target.get("method")=="provisional" or target.get("confidence") is None or target["confidence"]<55:
        result.update(action="Monitor Prices",decision_reason="unvalidated_or_low_confidence")
    elif first_change:
        horizon,change=first_change
        remaining=(date.fromisoformat(change["date"])-date.fromisoformat(now)).days
        action=("Fill Up Now" if change["trend"]=="rising" else "Wait") if remaining<=3 else "Monitor Prices"
        result.update(action=action,decision_reason="near_term_forecast" if remaining<=3 else "change_beyond_three_days")
    else:
        trusted=all(p.get("method")!="provisional" and p.get("confidence") is not None and p["confidence"]>=55 for _,p in future)
        result.update(action="No Change Expected" if trusted else "Monitor Prices",decision_reason="no_significant_change" if trusted else "unvalidated_or_low_confidence")
    return result

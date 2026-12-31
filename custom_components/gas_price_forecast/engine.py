"""Source availability and forecast orchestration, independent of Home Assistant."""
from .forecast import forecast, shift
from .const import HORIZONS

def build_forecasts(history, market, day, config, mode="market"):
    result = {}
    for fuel,series in history.items():
        if fuel in config["fuels"] and day in series:
            predictions=forecast(series,market,day,config["provider"],config["threshold"],fuel,force_provisional=mode!="market")
            for prediction in predictions.values():
                prediction["data_mode"]=mode
            result[fuel]=predictions
    return result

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
    return latest,active,states,mode



def expected_change(predictions):
    """Earliest significant direction, or No Change across every forecast horizon."""
    for horizon in HORIZONS:
        prediction = predictions.get(str(horizon), {})
        direction = prediction.get("trend")
        if direction in ("rising", "falling"):
            return ("Increase" if direction == "rising" else "Decrease", horizon, prediction)
        if direction != "stable":
            return None, None, {}
    horizon = HORIZONS[-1]
    return "No Change", horizon, predictions[str(horizon)]


def confidence_presentation(prediction):
    """Use numeric percentages when available, without a unit on text states."""
    confidence = prediction.get("confidence")
    if confidence is not None:
        return confidence, "%"
    if prediction.get("confidence_reason") == "insufficient_history":
        return "Collecting data", None
    return None, None

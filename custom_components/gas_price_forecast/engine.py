"""Source availability and forecast orchestration, independent of Home Assistant."""
from .forecast import forecast, shift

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


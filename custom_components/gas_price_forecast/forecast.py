"""Local, regularized direct-horizon forecaster; no external ML service."""
from datetime import date, timedelta
from statistics import mean, median
from math import sin, cos, pi

from .const import HORIZONS

def shift(day, delta):
    return (date.fromisoformat(day) + timedelta(days=delta)).isoformat()

def recent(series, day, max_age=7):
    for offset in range(max_age+1):
        v = series.get(shift(day,-offset))
        if v is not None:
            return v
    return None

def difference(series, day, lag, max_age=3):
    a, b = recent(series,day,max_age), recent(series,shift(day,-lag),max_age)
    return a-b if a is not None and b is not None else None

def clip(x, low, high):
    return max(low, min(high,x))

def features(local, market, day, provider, cycle=True):
    # Delay historical market inputs to approximate their actual publication.
    mday = shift(day, -3 if provider in ("eia","fred") else -1)
    oil, gas, supply = (market.get(k,{}) for k in ("oil","wholesale","supply"))
    retail = [difference(local,day,n,0) for n in (1,3,7,14,30)]
    oil_d = [difference(oil,mday,n,4) for n in (1,3,7,14,30)]
    wholesale = [difference(gas,mday,n,4) for n in (3,7,14)]
    stockday = shift(day,-6)
    stocks = difference(supply,stockday,7,8)
    d = date.fromisoformat(day)
    last_jump = next((n for n in range(21) if (difference(local,shift(day,-n),1,0) or 0) >= .08),None)
    return [clip((v or 0)*5,-4,4) for v in retail] + [clip((v or 0)/10,-4,4) for v in oil_d] + [clip((v or 0)*5,-4,4) for v in wholesale] + [
        clip((stocks or 0)/5000,-4,4),
        sin(2*pi*d.weekday()/7),cos(2*pi*d.weekday()/7),
        sin(2*pi*d.timetuple().tm_yday/365.25),cos(2*pi*d.timetuple().tm_yday/365.25),
        (min(last_jump,21)/21 if last_jump is not None and cycle else 0),
        1.0 if last_jump is not None and cycle else 0,
    ] + [float(v is not None) for v in retail+oil_d+wholesale+[stocks]]

def fit(rows, ridge=3.0):
    # Ridge normal equations, partial-pivot Gaussian elimination.
    n=len(rows[0][0])+1
    a=[[0.0]*(n+1) for _ in range(n)]
    for x,y in rows:
        x=[1.0]+x
        for i in range(n):
            a[i][-1]+=x[i]*y
            for j in range(n):
                a[i][j]+=x[i]*x[j]
    for i in range(1,n):
        a[i][i]+=ridge
    for i in range(n):
        pivot=max(range(i,n),key=lambda j:abs(a[j][i]))
        a[i],a[pivot]=a[pivot],a[i]
        p=a[i][i]
        if abs(p)<1e-10:
            return [0.0]*n
        a[i]=[v/p for v in a[i]]
        for j in range(n):
            if i==j: continue
            factor=a[j][i]
            if factor:
                a[j]=[u-factor*v for u,v in zip(a[j],a[i])]
    return [r[-1] for r in a]

def predict(coef,x):
    return sum(a*b for a,b in zip(coef,[1.0]+x))

def heuristic(local, market, day, h, provider):
    retail=difference(local,day,7,0)
    if retail is None:
        retail=difference(local,day,1,0)
        retail=(retail or 0)*3
    md=shift(day,-3 if provider in ("eia","fred") else -1)
    oil=difference(market.get("oil",{}),md,14,4)
    wholesale=difference(market.get("wholesale",{}),md,7,4)
    # Prior: crude per gallon conversion, partial transmission and retail momentum.
    pressure=(oil or 0)/42*.35
    if wholesale is not None:
        pressure=.35*pressure+.65*wholesale*.5
    return clip((.45*retail+pressure)*min(h/7,1.5),-.6,.6)

def quantile(values, q):
    values=sorted(values)
    index=(len(values)-1)*q
    lo=int(index)
    return values[lo]+(values[min(lo+1,len(values)-1)]-values[lo])*(index-lo)

def forecast(local, market, day, provider, threshold, fuel="regular", force_provisional=False):
    current=local[day]
    dates=sorted(d for d in local if shift(day,-400)<=d<=day)
    # Precompute the feature vectors once per data refresh.
    xs={d:features(local,market,d,provider,fuel!="diesel") for d in dates}
    output={}
    for h in HORIZONS:
        samples=[(d,xs[d],local[shift(d,h)]-local[d]) for d in dates
                 if shift(d,h) in local and shift(d,h)<=day and difference(local,d,7,0) is not None]
        residuals=[]
        baseline_errors=[]
        model_errors=[]
        delta=heuristic(local,market,day,h,provider)
        method="provisional"
        confidence_reason="insufficient_history"
        if len(samples)>=35:
            # Chronological holdout, purged to ensure targets are known at the cutoff.
            cut=max(25,int(len(samples)*.75))
            cutoff=samples[cut][0]
            train=[(x,y) for d,x,y in samples[:cut] if shift(d,h)<=cutoff]
            test=samples[cut:]
            if len(train)>=20 and len(test)>=8:
                confidence_reason="market_data_unavailable" if force_provisional else "unvalidated"
                if not force_provisional:
                    coef=fit(train)
                    for d,x,y in test:
                        error=y-predict(coef,x)
                        residuals.append(error)
                        model_errors.append(abs(error))
                        baseline_errors.append(abs(y))
                    if mean(model_errors)<=mean(baseline_errors):
                        delta=clip(predict(fit([(x,y) for d,x,y in samples]),xs[day]),-1,1)
                        method="adaptive_ridge"
                    else:
                        delta=0.0
                        residuals=[y for d,x,y in test]
                        method="persistence"
        delta=round(max(-current,delta),4)
        # Never attach numeric confidence to the unvalidated startup estimate.
        probability=None
        low=high=None
        if residuals and method!="provisional":
            low=round(max(0,current+delta+quantile(residuals,.1)),4)
            high=round(max(0,current+delta+quantile(residuals,.9)),4)
            outcomes=[delta+e for e in residuals]
            direction="rising" if delta>=threshold else "falling" if delta<=-threshold else "stable"
            probability=round(100*sum((v>=threshold if direction=="rising" else v<=-threshold if direction=="falling" else abs(v)<threshold) for v in outcomes)/len(outcomes),1)
        else:
            direction="rising" if delta>=threshold else "falling" if delta<=-threshold else "stable"
        output[str(h)]={"date":shift(day,h),"price":round(current+delta,4),"change":delta,"trend":direction,
                        "confidence":probability,"confidence_reason":None if probability is not None else confidence_reason,"low":low,"high":high,"method":method,
                        "training_samples":len(samples),"validation_samples":len(residuals),
                        "validation_mae":round(mean(model_errors),4) if residuals and method=="adaptive_ridge" else (round(mean(baseline_errors),4) if residuals else None)}
    return output

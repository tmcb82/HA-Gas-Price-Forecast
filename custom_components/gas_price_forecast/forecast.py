"""Local, regularized direct-horizon forecaster; no external ML service."""
from datetime import date, timedelta
from statistics import mean
from math import sin, cos, pi
from functools import lru_cache

from .const import HORIZONS
from .learning import shift,cycle_profile,cycle_probability,cycle_delta,blend,choose_weights,reconcile_weights

def recent(series, day, max_age=7):
    if not series:
        return None
    for offset in range(max_age+1):
        v = series.get(shift(day,-offset))
        if v is not None:
            return v
    return None

def difference(series, day, lag, max_age=3):
    a = recent(series,day,max_age)
    if a is None:
        return None
    b = recent(series,shift(day,-lag),max_age)
    return a-b if b is not None else None

def clip(x, low, high):
    return max(low, min(high,x))

@lru_cache(maxsize=2048)
def _near_holiday(d):
    # Calendar features capture recurring seasonal/holiday demand, not future prices.
    holidays=[date(y,7,4) for y in (d.year-1,d.year,d.year+1)]+[date(y,12,25) for y in (d.year-1,d.year,d.year+1)]
    for y in (d.year-1,d.year,d.year+1):
        may=date(y,5,31);sept=date(y,9,1);nov=date(y,11,1)
        holidays.extend([may-timedelta(days=may.weekday()),sept+timedelta(days=(-sept.weekday())%7),nov+timedelta(days=(3-nov.weekday())%7+21),date(y,1,1)])
    return min(abs((d-h).days) for h in holidays)<=3

def features(local, market, day, provider, profile=None):
    # Conservative availability lags prevent same-day/future observations entering training.
    mday = shift(day, -3 if provider in ("eia","fred") else -1)
    oil, gas, supply = (market.get(k,{}) for k in ("oil","wholesale","supply"))
    retail = [difference(local,day,n,0) for n in (1,3,7,14,30)]
    oil_d = [difference(oil,mday,n,4) for n in (1,3,7,14,30)]
    wholesale = [difference(gas,mday,n,4) for n in (3,7,14)]
    stockday = shift(day,-8)
    stocks = difference(supply,stockday,7,8)
    regional = market.get("regional_price",{})
    utilization = market.get("refinery_utilization",{})
    production = market.get("gasoline_production",{})
    demand = market.get("gasoline_demand",{})
    # National product supplied is a demand proxy, not local consumption.
    regday=shift(day,-3)
    regional_d=difference(regional,regday,7,9)
    util_d=difference(utilization,stockday,7,9)
    prod_d=difference(production,stockday,7,9)
    demand_d=difference(demand,stockday,7,9)
    current=local.get(day)
    g=recent(gas,mday,7);o=recent(oil,mday,7);r=recent(regional,regday,9)
    spreads=[current-g if current is not None and g is not None else None,
             g-o/42 if g is not None and o is not None else None,
             current-r if current is not None and r is not None else None]
    extras=[regional_d,util_d,prod_d,demand_d,*spreads]
    d=date.fromisoformat(day)
    # Calendar features are identical across locations, grades and refreshes.
    holiday=_near_holiday(d)
    last_jump=next((n for n in range(21) if (difference(local,shift(day,-n),1,0) or 0)>=.08),None)
    cyc_prob=cycle_probability(profile,3)
    return [clip((v or 0)*5,-4,4) for v in retail]+[clip((v or 0)/10,-4,4) for v in oil_d]+[clip((v or 0)*5,-4,4) for v in wholesale]+[
        clip((stocks or 0)/5000,-4,4),sin(2*pi*d.weekday()/7),cos(2*pi*d.weekday()/7),
        sin(2*pi*d.timetuple().tm_yday/365.25),cos(2*pi*d.timetuple().tm_yday/365.25),
        min(last_jump,21)/21 if last_jump is not None else 0,
        float(last_jump is not None),
        float(holiday),clip((regional_d or 0)*5,-4,4),clip((util_d or 0)/5,-4,4),
        clip((prod_d or 0)/300,-4,4),clip((demand_d or 0)/1000,-4,4),
        *[clip((v or 0)*2,-4,4) for v in spreads],
        clip((profile["age"]/max(profile["typical_interval"],1)) if profile else 0,0,4),
        cyc_prob if cyc_prob is not None else 0,float(cyc_prob is not None),
    ]+[float(v is not None) for v in retail+oil_d+wholesale+[stocks]+extras]

class _PrefixRidge:
    """Reuse normal equations for nested chronological training prefixes."""

    def __init__(self,n):
        self.n=n
        self.matrix=[[0.0]*(n+1) for _ in range(n)]
        self.count=0

    def fit(self,rows,ridge=3.0):
        n=self.n
        if len(rows)<self.count:
            raise ValueError("Ridge training prefixes must be nondecreasing")
        # All rolling folds are prefixes of the same ordered sample stream.
        # Accumulate each new row once in the original floating-point order.
        for x,y in rows[self.count:]:
            x=[1.0]+x
            for i,xi in enumerate(x):
                if not xi:
                    continue
                row=self.matrix[i]
                row[-1]+=xi*y
                for j in range(i,n):
                    row[j]+=xi*x[j]
        self.count=len(rows)
        # Mirror and solve a copy: regularization and elimination must not
        # modify the accumulated sufficient statistics for later folds.
        a=[row[:] for row in self.matrix]
        for i in range(n):
            for j in range(i):
                a[i][j]=a[j][i]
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


def fit(rows,ridge=3.0):
    return _PrefixRidge(len(rows[0][0])+1).fit(rows,ridge)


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

def forecast(local, market, day, provider, threshold, force_provisional=False, live=None):
    current=local[day]
    cutoff=shift(day,-400)
    dates=sorted(d for d in local if cutoff<=d<=day)
    # A provisional model never fits regression coefficients. Only its current
    # cycle profile is used; historical dates still supply validation counts.
    profiles={d:cycle_profile(local,d,threshold) for d in ([day] if force_provisional else dates)}
    xs={} if force_provisional else {d:features(local,market,d,provider,profiles[d]) for d in dates}
    eligible_dates=[d for d in dates if difference(local,d,7,0) is not None]
    output={}
    def candidates(origin,h,coef=None):
        result={"persistence":0.0,"momentum":heuristic(local,market,origin,h,provider)}
        c=cycle_delta(profiles[origin],h)
        if c is not None:
            result["cycle"]=c
        if coef is not None:
            result["ridge"]=clip(predict(coef,xs[origin]),-1,1)
        return result
    for h in HORIZONS:
        samples=[]
        for d in eligible_dates:
            target=shift(d,h)
            if target<=day and target in local:
                samples.append((d,xs.get(d),local[target]-local[d]))
        n=len(samples)
        method="provisional"
        confidence_reason="insufficient_history"
        holdout=[]
        baseline_mae=None
        validation_mae=None
        holdout_weights=None
        current_candidates=candidates(day,h)
        weights={"momentum":.65,"cycle":.35} if "cycle" in current_candidates else {"momentum":1.0}
        # The untouched terminal holdout is never used to select model weights.
        # Two rolling-origin development folds select weights before the holdout.
        cut=max(25,int(n*.75))
        first=max(25,int(n*.50))
        middle=(first+cut)//2
        scored=[]
        if n>=35 and cut<n and first<cut:
            validation_samples=samples[cut:]
            cutoff=validation_samples[0][0]
            train=[(x,y) for d,x,y in samples[:cut] if shift(d,h)<=cutoff]
            if len(train)>=20 and len(validation_samples)>=8:
                folds=[]
                for a,b in ((first,middle),(middle,cut)):
                    if b<=a or a>=n:
                        continue
                    fold_cutoff=samples[a][0]
                    fold_train=[(x,y) for d,x,y in samples[:a] if shift(d,h)<=fold_cutoff]
                    if len(fold_train)>=20:
                        folds.append((fold_train,samples[a:b]))
                if sum(len(test) for _,test in folds)>=6:
                    confidence_reason="market_data_unavailable" if force_provisional else "unvalidated"
                if not force_provisional:
                    ridge_fit=_PrefixRidge(len(xs[day])+1)
                    for fold_train,test in folds:
                        coef=ridge_fit.fit(fold_train)
                        scored.extend((candidates(d,h,coef),y) for d,x,y in test)
                    if len(scored)>=6:
                        confidence_reason=None
                        weights=choose_weights(scored)
                        holdout_weights=dict(weights)
                        # Validate frozen weights on the independent terminal holdout.
                        holdout_coef=ridge_fit.fit(train)
                        holdout=[(candidates(d,h,holdout_coef),y) for d,x,y in validation_samples]
                        base_errors=[y-blend(c,weights) for c,y in holdout]
                        baseline_mae=mean(abs(y) for c,y in holdout)
                        validation_mae=mean(abs(e) for e in base_errors)
                        current_candidates=candidates(day,h,ridge_fit.fit([(x,y) for d,x,y in samples]))
                        # Keep baseline when the selected model has no demonstrated lift.
                        if validation_mae>baseline_mae:
                            weights={"persistence":1.0}
                            method="provisional"
                            confidence_reason="unvalidated"
                        else:
                            method="persistence" if list(weights)==["persistence"] else ("adaptive_ridge" if list(weights)==["ridge"] else "ensemble")
                            # Live completed forecasts can adjust weights only after sufficient evidence.
                            performance=(live or {}).get(str(h),{})
                            if performance.get("validated_count",0)>=12:
                                weights=reconcile_weights(weights,{**performance,"count":performance["validated_count"]})
                                weights={k:v for k,v in weights.items() if k in current_candidates}
                                total=sum(weights.values())
                                weights={k:v/total for k,v in weights.items()} if total else {"persistence":1.0}
                                method="persistence" if list(weights)==["persistence"] else "ensemble"
        # Report only weights actually used at the current origin. Preserve the frozen
        # development weights for historical residual calculation.
        weights={k:v for k,v in weights.items() if k in current_candidates}
        total=sum(weights.values())
        weights={k:v/total for k,v in weights.items()} if total else {"persistence":1.0}
        delta=round(max(-current,clip(blend(current_candidates,weights),-1,1)),4)
        direction="rising" if delta>=threshold else "falling" if delta<=-threshold else "stable"
        probability=None;low=high=None;residuals=[];calibration=None;direction_probs=None
        if method!="provisional" and holdout:
            # Use frozen weights for holdout residuals; a live-retuned blend is calibrated using issued forecasts.
            perf=(live or {}).get(str(h),{})
            if perf.get("validated_count",0)>=12 and len(perf.get("validated_residuals",[]))>=12:
                residuals=perf["validated_residuals"];calibration="live"
            else:
                residuals=[y-blend(c,holdout_weights or weights) for c,y in holdout];calibration="holdout"
            low=round(max(0,current+delta+quantile(residuals,.1)),4)
            high=round(max(0,current+delta+quantile(residuals,.9)),4)
            outcomes=[delta+e for e in residuals]
            counts={"rising":sum(v>=threshold for v in outcomes),"falling":sum(v<=-threshold for v in outcomes),"stable":sum(abs(v)<threshold for v in outcomes)}
            direction_probs={k:round(100*v/len(outcomes),1) for k,v in counts.items()}
            probability=direction_probs[direction]
        profile=profiles[day]
        cycle_probs={str(k):round(100*p,1) if (p:=cycle_probability(profile,k)) is not None else None for k in (1,2,3)} if profile else {}
        output[str(h)]={"date":shift(day,h),"price":round(current+delta,4),"change":delta,"trend":direction,
                        "confidence":probability,"confidence_reason":None if probability is not None else confidence_reason,
                        "low":low,"high":high,"method":method,"training_samples":n,
                        "development_samples":len(scored),"holdout_samples":len(holdout),
                        "validation_samples":len(residuals),"validation_mae":round(validation_mae,4) if validation_mae is not None else None,
                        "baseline_mae":round(baseline_mae,4) if baseline_mae is not None else None,
                        "calibration_source":calibration,"direction_probabilities":direction_probs,
                        "candidate_changes":{k:round(max(-current,v),4) for k,v in current_candidates.items()},
                        "model_weights":{k:round(v,4) for k,v in weights.items()},
                        "cycle":{**{k:v for k,v in profile.items() if k not in ("intervals","at_risk")},"at_risk_samples":len(profile["at_risk"])} if profile else None,
                        "cycle_increase_probability":cycle_probs}
    return output

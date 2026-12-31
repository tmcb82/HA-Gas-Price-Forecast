"""Coordinated polling, isolated source failures, and persistent daily observations."""
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import logging
import asyncio
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from .const import DOMAIN, DEFAULTS
from .sources import aaa, markets, SourceError
from .forecast import forecast, shift

_LOGGER=logging.getLogger(__name__)

def build_forecasts(history, market, day, config):
    return {fuel:forecast(series,market,day,config["provider"],config["threshold"],fuel)
            for fuel,series in history.items() if fuel in config["fuels"] and day in series}

class GasCoordinator(DataUpdateCoordinator):
    def __init__(self,hass,entry):
        self.config={**DEFAULTS,**entry.data,**entry.options}
        self.entry=entry
        self.session=async_get_clientsession(hass)
        self.store=Store(hass,1,f"{DOMAIN}.{entry.entry_id}")
        self.history={}
        self.market={}
        self.cached=None
        self.market_error=None
        super().__init__(hass,_LOGGER,name=f"{DOMAIN} {entry.title}",update_interval=timedelta(hours=self.config["refresh_hours"]))

    async def async_load(self):
        saved=await self.store.async_load() or {}
        self.history=saved.get("history",{})
        self.cached=saved.get("cached")
        if saved.get("provider")==self.config["provider"]:
            self.market=saved.get("market",{})

    async def _async_update_data(self):
        cfg=self.config
        now=datetime.now(ZoneInfo("America/New_York")).date().isoformat()
        cutoff=shift(now,-450)
        aaa_error=None
        async def get_aaa():
            return await aaa(self.session,cfg["state"],self.hass.async_add_executor_job)
        async def get_market():
            return await markets(self.session,cfg,self.hass.async_add_executor_job) if cfg["forecast"] else {}
        local_result, market_result=await asyncio.gather(get_aaa(),get_market(),return_exceptions=True)
        if isinstance(local_result,Exception):
            aaa_error="AAA unavailable; last observation retained"
        else:
            day,areas=local_result
            prices=areas.get(cfg["metro"])
            if not prices or day>now:
                aaa_error="Selected area or valid observation missing"
            elif not self.cached or day>=self.cached["day"]:
                self.cached={"day":day,"prices":prices}
                for fuel,values in prices.items():
                    series=self.history.setdefault(fuel,{})
                    # AAA comparison values are approximate snapshots, not interpolated.
                    for label,lag in (("yesterday",-1),("week_ago",-7)):
                        if label in values:
                            series.setdefault(shift(day,lag),values[label])
                    if "current" in values:
                        series[day]=values["current"]
            else:
                aaa_error="AAA returned an older publication"
        if not self.cached:
            raise UpdateFailed(aaa_error or "AAA price data missing")
        day=self.cached["day"]
        if isinstance(market_result,Exception):
            self.market_error="Market provider unavailable; cached market history retained"
        else:
            self.market_error=None
            for kind,series in market_result.items():
                self.market.setdefault(kind,{}).update(series)
            if cfg["forecast"] and any(cfg[option] and not market_result.get(kind) for option,kind in (("wholesale","wholesale"),("regional","supply"))):
                self.market_error="Optional market series unavailable or delayed"
        self.history={fuel:{d:v for d,v in series.items() if cutoff<=d<=now} for fuel,series in self.history.items()}
        self.market={kind:{d:v for d,v in series.items() if cutoff<=d<=now} for kind,series in self.market.items()}
        active={k:v for k,v in self.market.items() if k=="oil" or (k=="wholesale" and cfg["wholesale"]) or (k=="supply" and cfg["regional"])}
        latest={kind:{"date":max(series),"value":series[max(series)]} for kind,series in active.items() if series}
        local_stale=day<shift(now,-1)
        market_stale=not latest.get("oil") or latest["oil"]["date"]<shift(now,-10)
        forecasts={}
        if cfg["forecast"] and not local_stale and not market_stale:
            forecasts=await self.hass.async_add_executor_job(build_forecasts,self.history,active,day,cfg)
        await self.store.async_save({"history":self.history,"market":self.market,"cached":self.cached,"provider":cfg["provider"]})
        return {"day":day,"prices":self.cached["prices"],"forecasts":forecasts,"latest":latest,
                "aaa_error":aaa_error,"market_error":self.market_error,"local_stale":local_stale,
                "market_stale":market_stale,"updated_at":datetime.now(timezone.utc).isoformat(),"history_days":{f:len(s) for f,s in self.history.items()}}

"""Coordinated polling, isolated source failures, and persistent daily observations."""
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import logging
import asyncio
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from .const import DOMAIN, DEFAULTS
from .sources import aaa, markets, error_message, probe_eia_api
from .forecast import shift
from .engine import build_forecasts, active_market

_LOGGER=logging.getLogger(__name__)

class GasCoordinator(DataUpdateCoordinator):
    def __init__(self,hass,entry):
        self.config={**DEFAULTS,**entry.data,**entry.options}
        self.entry=entry
        self.session=async_get_clientsession(hass)
        self.store=Store(hass,1,f"{DOMAIN}.{entry.entry_id}")
        self.history={}
        self.market={}
        self.market_sources={}
        self.cached=None
        self.market_error=None
        self.eia_test=None
        self.eia_test_lock=asyncio.Lock()
        super().__init__(hass,_LOGGER,name=f"{DOMAIN} {entry.title}",update_interval=timedelta(hours=self.config["refresh_hours"]))

    async def async_test_eia(self):
        if self.eia_test_lock.locked():
            return
        async with self.eia_test_lock:
            now=datetime.now(ZoneInfo("America/New_York")).date()
            key=(self.config.get("eia_api_key") or "").strip()
            self.eia_test=await probe_eia_api(self.session,self.hass.async_add_executor_job,key,self.config["eia_route"],now)
            self.eia_test["checked_at"]=datetime.now(timezone.utc).isoformat()
            self.async_update_listeners()

    async def async_load(self):
        saved=await self.store.async_load() or {}
        self.history=saved.get("history",{})
        self.cached=saved.get("cached")
        if saved.get("provider")==self.config["provider"]:
            self.market=saved.get("market",{})
            self.market_sources=saved.get("market_sources",{})

    async def _async_update_data(self):
        cfg=self.config
        now=datetime.now(ZoneInfo("America/New_York")).date().isoformat()
        cutoff=shift(now,-450)
        aaa_error=None
        async def get_aaa():
            return await aaa(self.session,cfg["state"],self.hass.async_add_executor_job)
        async def get_market():
            return await markets(self.session,cfg,self.hass.async_add_executor_job,date.fromisoformat(now)) if cfg["forecast"] else {"series":{},"sources":{},"errors":{}}
        local_result, market_result=await asyncio.gather(get_aaa(),get_market(),return_exceptions=True)
        if isinstance(local_result,Exception):
            aaa_error=f"AAA unavailable: {error_message(local_result)}"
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
            errors={"oil":error_message(market_result)}
        else:
            errors=market_result["errors"]
            for kind,series in market_result["series"].items():
                self.market.setdefault(kind,{}).update(series)
            self.market_sources.update(market_result["sources"])
        self.history={fuel:{d:v for d,v in series.items() if cutoff<=d<=now} for fuel,series in self.history.items()}
        self.market={kind:{d:v for d,v in series.items() if cutoff<=d<=now} for kind,series in self.market.items()}
        latest,active,states,mode=active_market(self.market,cfg,now,self.market_sources)
        if not cfg["forecast"]:
            mode="disabled"
            states={}
        local_stale=day<shift(now,-1)
        market_stale=states.get("oil")!="available"
        for kind,status in states.items():
            if status!="available":
                errors.setdefault(kind,f"{kind} data {status}")
        warning="; ".join(f"{kind}: {value}" for kind,value in errors.items()) or None
        if warning and warning!=self.market_error:
            _LOGGER.warning("Gas Price Forecast source status: %s", warning)
        elif self.market_error and not warning:
            _LOGGER.info("Gas Price Forecast market data recovered")
        self.market_error=warning
        forecasts={}
        if cfg["forecast"] and not local_stale:
            forecasts=await self.hass.async_add_executor_job(build_forecasts,self.history,active,day,cfg,mode)
        # A temporary feed failure must not require waiting the full normal polling interval.
        self.update_interval=timedelta(hours=1 if cfg["forecast"] and any(v!="available" for v in states.values()) else cfg["refresh_hours"])
        await self.store.async_save({"history":self.history,"market":self.market,"cached":self.cached,"provider":cfg["provider"],"market_sources":self.market_sources})
        return {"day":day,"prices":self.cached["prices"],"forecasts":forecasts,"latest":latest,
                "aaa_error":aaa_error,"market_error":self.market_error,"local_stale":local_stale,
                "market_stale":market_stale,"market_states":states,"market_errors":errors,"forecast_mode":mode,"market_sources":self.market_sources,"updated_at":datetime.now(timezone.utc).isoformat(),"history_days":{f:len(s) for f,s in self.history.items()}}

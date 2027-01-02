"""Coordinated polling, isolated source failures, and persistent daily observations."""
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import logging
import asyncio
import sqlite3
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from .const import DOMAIN, DEFAULTS, PADD, GASOLINE_FUELS, selected_fuels
from .sources import aaa, markets, error_message, probe_eia_api, advanced_markets, advanced_series, WeeklyReport
from .forecast import shift
from .engine import ForecastCache, active_market, refueling_recommendation, merge_market_observations, fuel_modes
from .learning import record_forecasts, evaluate_ledger
from .database import HistoryDatabase, DATABASE_DIRECTORY, DATABASE_FILENAME, WORKING_DAYS, successful_ai_timestamp
from .ai import daily_assistance, manual_research, scheduled_research, next_run

_LOGGER=logging.getLogger(__name__)

class GasCoordinator(DataUpdateCoordinator):
    def __init__(self,hass,entry):
        self.config={**DEFAULTS,**entry.data,**entry.options}
        self.entry=entry
        self.session=async_get_clientsession(hass)
        self.store=Store(hass,1,f"{DOMAIN}.{entry.entry_id}")
        self.database=HistoryDatabase(hass.config.path(DATABASE_DIRECTORY,DATABASE_FILENAME))
        self.history={}
        self.observed={}
        self.forecast_ledger={}
        self.forecast_cache=ForecastCache()
        self.advanced_checked=None
        self.advanced_errors={}
        self.market={}
        self.market_sources={}
        self.cached=None
        self.market_error=None
        self.storage_error=None
        self.eia_test=None
        self.last_successful_ai_update=None
        self.eia_test_lock=asyncio.Lock()
        self._ai_lock=asyncio.Lock()
        self._manual_ai_task=None
        self._scheduled_ai_task=None
        self._ai_unsub=None
        self._ai_stopping=False
        super().__init__(hass,_LOGGER,name=f"{DOMAIN} {entry.title}",update_interval=timedelta(hours=self.config["refresh_hours"]))

    def start_ai_schedule(self):
        if self._ai_stopping or not self.config.get("forecast") or not self.config.get("ai_enabled"):
            return
        from homeassistant.helpers.event import async_track_point_in_utc_time
        if self._ai_unsub:
            self._ai_unsub()
        self._ai_unsub=async_track_point_in_utc_time(self.hass,self._async_ai_scheduled,
            next_run(datetime.now(timezone.utc)))

    async def _async_ai_scheduled(self, _now):
        self._ai_unsub=None
        if self._ai_stopping:
            return
        self.start_ai_schedule()
        self._scheduled_ai_task=asyncio.current_task()
        try:
            # Research independently of a successful AAA/market refresh. A
            # normal refresh uses the already claimed report for every grade.
            async with self._ai_lock:
                if self._ai_stopping:
                    return
                try:
                    result=await scheduled_research(self.hass,self.database,self.entry.entry_id,
                        self.config,datetime.now(timezone.utc))
                    stamp=successful_ai_timestamp(result)
                    if stamp and (not self.last_successful_ai_update or stamp>self.last_successful_ai_update):
                        self.last_successful_ai_update=stamp
                except Exception as exc:
                    _LOGGER.debug("Scheduled Tavily research unavailable: %s",type(exc).__name__)
            if not self._ai_stopping:
                await self.async_request_refresh()
        finally:
            self._scheduled_ai_task=None

    async def async_shutdown(self):
        self._ai_stopping=True
        if self._ai_unsub:
            self._ai_unsub()
            self._ai_unsub=None
        tasks=[t for t in (self._manual_ai_task,self._scheduled_ai_task)
               if t is not None and t is not asyncio.current_task()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks,return_exceptions=True)
        await super().async_shutdown()

    @property
    def ai_request_available(self):
        return bool(self.config.get("forecast") and self.config.get("ai_enabled") and not self._ai_stopping)

    async def async_request_ai(self):
        """Run one explicit request and refresh all fuel forecasts and diagnostics."""
        from homeassistant.exceptions import HomeAssistantError
        if not self.ai_request_available:
            raise HomeAssistantError("AI-Assisted Predictions are disabled or the integration is stopping")
        if self._manual_ai_task is not None or self._ai_lock.locked():
            raise HomeAssistantError("An AI update is already in progress")
        self._manual_ai_task=self.hass.async_create_task(self._async_manual_ai_update())
        try:
            await self._manual_ai_task
        finally:
            self._manual_ai_task=None

    async def _async_manual_ai_update(self):
        from homeassistant.exceptions import HomeAssistantError
        async with self._ai_lock:
            if not self.ai_request_available:
                raise HomeAssistantError("AI-Assisted Predictions are disabled or the integration is stopping")
            try:
                result=await manual_research(self.hass,self.database,self.entry.entry_id,
                    self.config,datetime.now(timezone.utc))
            except Exception:
                raise HomeAssistantError("AI update could not be saved or requested; check the integration diagnostics") from None
            stamp=successful_ai_timestamp(result)
            if stamp and (not self.last_successful_ai_update or stamp>self.last_successful_ai_update):
                self.last_successful_ai_update=stamp
        if not self._ai_stopping:
            # Use the coordinator's serialized refresh, outside the AI lock.
            # Its current window check reuses the just-saved report for every fuel.
            await self.async_refresh()
        if result.get("status") not in ("complete","no_evidence"):
            raise HomeAssistantError(result.get("error_detail") or result.get("error") or
                "AI update unsuccessful; check the Tavily API key and news search diagnostics")

    async def async_test_eia(self):
        if self._ai_stopping or self.eia_test_lock.locked():
            return
        async with self.eia_test_lock:
            now=datetime.now(ZoneInfo("America/New_York")).date()
            key=(self.config.get("eia_api_key") or "").strip()
            self.eia_test=await probe_eia_api(self.session,self.hass.async_add_executor_job,key,self.config["eia_route"],now)
            self.eia_test["checked_at"]=datetime.now(timezone.utc).isoformat()
            if not self._ai_stopping:
                self.async_update_listeners()

    async def async_load(self):
        previous=await self.store.async_load()
        today=datetime.now(ZoneInfo("America/New_York")).date()
        saved=await self.hass.async_add_executor_job(self.database.load_or_migrate,self.entry.entry_id,self.config["provider"],previous,today)
        # The import commits before the legacy store is removed. A failed import
        # leaves the previous file untouched for a retry.
        if previous is not None:
            await self.store.async_remove()
        self.history=saved.get("history",{})
        self.cached=saved.get("cached")
        self.observed=saved.get("observed",{})
        self.forecast_ledger=saved.get("forecast_ledger",{})
        self.last_successful_ai_update=saved.get("last_successful_ai_update")
        if self.cached and self.cached.get("day"):
            fuels=selected_fuels(self.config)
            prices={f:v for f,v in self.cached.get("prices",{}).items() if f in fuels and "current" in v}
            cached_day=self.cached["day"]
            self.cached={**self.cached,"prices":prices} if prices else None
            for fuel,values in prices.items():
                self.observed.setdefault(fuel,{}).setdefault(cached_day,values["current"])
        if saved.get("provider")==self.config["provider"]:
            self.market=saved.get("market",{})
            self.market_sources=saved.get("market_sources",{})
            self.advanced_checked=saved.get("advanced_checked")
            self.advanced_errors=saved.get("advanced_errors",{})

    async def _async_update_data(self):
        cfg=self.config
        fuels=selected_fuels(cfg)
        now=datetime.now(ZoneInfo("America/New_York")).date().isoformat()
        cutoff=shift(now,-WORKING_DAYS)
        aaa_error=None
        weekly_report=WeeklyReport()
        async def get_aaa():
            return await aaa(self.session,cfg["state"],self.hass.async_add_executor_job)
        async def get_market():
            return await markets(self.session,cfg,self.hass.async_add_executor_job,date.fromisoformat(now),weekly_report=weekly_report) if cfg["forecast"] else {"series":{},"sources":{},"errors":{}}
        local_result, market_result=await asyncio.gather(get_aaa(),get_market(),return_exceptions=True)
        for result in (local_result,market_result):
            if isinstance(result,asyncio.CancelledError):
                raise result
        if isinstance(local_result,Exception):
            aaa_error=f"AAA unavailable: {error_message(local_result)}"
        else:
            day,areas=local_result
            prices={f:values for f,values in areas.get(cfg["metro"],{}).items() if f in fuels and "current" in values}
            if not prices or day>now:
                aaa_error="Selected area or valid observation missing"
            elif not self.cached or day>=self.cached["day"]:
                # Report partial grade coverage without labeling a cached
                # grade as newly published or inventing a missing quote.
                missing=set(fuels)-prices.keys()
                if missing:
                    aaa_error="AAA current price missing for: "+", ".join(sorted(missing))
                self.cached={"day":day,"prices":prices}
                for fuel,values in prices.items():
                    series=self.history.setdefault(fuel,{})
                    # AAA comparisons are approximate snapshots, not interpolated.
                    for label,lag in (("yesterday",-1),("week_ago",-7)):
                        if label in values:
                            series.setdefault(shift(day,lag),values[label])
                    series[day]=values["current"]
                    self.observed.setdefault(fuel,{})[day]=values["current"]
            else:
                aaa_error="AAA returned an older publication"
        if not self.cached:
            raise UpdateFailed(aaa_error or "AAA price data missing")
        day=self.cached["day"]
        if isinstance(market_result,Exception):
            errors={"oil":error_message(market_result)}
        else:
            errors=market_result["errors"]
            merge_market_observations(self.market,self.market_sources,market_result)
        # Supplemental weekly data has a bounded timeout and independent errors.
        # Once per local calendar day, and no second EIA API request after a denial.
        if cfg["forecast"] and cfg.get("advanced_market",True) and self.advanced_checked!=now:
            self.advanced_checked=now
            try:
                extra=await asyncio.wait_for(advanced_markets(self.session,cfg,self.hass.async_add_executor_job,date.fromisoformat(now),self.market,errors,weekly_report=weekly_report),timeout=22)
                self.advanced_errors=extra["errors"]
                merge_market_observations(self.market,self.market_sources,extra)
            except Exception as exc:
                self.advanced_errors={"advanced_market":error_message(exc)}
        self.observed={f:{d:v for d,v in self.observed.get(f,{}).items() if cutoff<=d<=now} for f in fuels}
        self.history={f:{d:v for d,v in self.history.get(f,{}).items() if cutoff<=d<=now} for f in fuels}
        archive_market=self.market
        self.market={kind:{d:v for d,v in series.items() if cutoff<=d<=now} for kind,series in self.market.items()}
        latest,active,states,mode=active_market(self.market,cfg,now,self.market_sources)
        modes=fuel_modes(active,cfg)
        if not cfg["forecast"]:
            mode="disabled"
            modes={f:"disabled" for f in fuels}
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
        # Score previously issued forecasts only against the same fuel's actual price.
        self.forecast_ledger=await self.hass.async_add_executor_job(record_forecasts,self.forecast_ledger,{},self.observed,day,modes,cfg["threshold"],now,cfg["provider"])
        performance=await self.hass.async_add_executor_job(evaluate_ledger,self.forecast_ledger,now,cfg["provider"],modes,cfg["threshold"])
        if cfg["forecast"] and not local_stale:
            current={f:self.history.get(f,{}) for f in fuels if f in self.cached["prices"]}
            forecasts=await self.hass.async_add_executor_job(self.forecast_cache.build,current,active,day,cfg,modes,performance)
            self.forecast_ledger=await self.hass.async_add_executor_job(record_forecasts,self.forecast_ledger,forecasts,self.observed,day,modes,cfg["threshold"],now,cfg["provider"],False)
        ai_by_fuel={f:{"status":"disabled"} for f in fuels}
        if cfg["forecast"] and cfg.get("ai_enabled"):
            async with self._ai_lock:
                if not self._ai_stopping:
                    checked_at=datetime.now(timezone.utc)
                    try:
                        analysis=await scheduled_research(self.hass,self.database,self.entry.entry_id,cfg,checked_at)
                    except Exception as exc:
                        ai_by_fuel={f:{"status":"ai_error","error":type(exc).__name__} for f in fuels}
                    else:
                        # One archive lookup/claim for all selected fuels.
                        stamp=successful_ai_timestamp(analysis)
                        if stamp and (not self.last_successful_ai_update or stamp>self.last_successful_ai_update):
                            self.last_successful_ai_update=stamp
                        for fuel in fuels:
                            adjusted,info=await daily_assistance(self.hass,self.database,self.entry.entry_id,cfg,
                                forecasts.get(fuel,{}),self.observed.get(fuel,{}),day,modes[fuel],checked_at,fuel,analysis=analysis)
                            ai_by_fuel[fuel]=info
                            if fuel in forecasts:
                                forecasts[fuel]=adjusted
        recommendations={f:refueling_recommendation(forecasts.get(f,{}),now) for f in fuels}
        ai_news=ai_by_fuel.get("regular",next(iter(ai_by_fuel.values())))
        recommendation=recommendations.get("regular",{})
        indicator_specs=advanced_series(PADD[cfg["state"]])
        if not any(f in GASOLINE_FUELS for f in fuels):
            indicator_specs={k:v for k,v in indicator_specs.items() if k=="refinery_utilization"}
        advanced_observations={kind:{"date":max(self.market[kind]),"value":self.market[kind][max(self.market[kind])],
                                     "unit":indicator_specs[kind][1],"scope":"U.S." if kind=="gasoline_demand" else f"PADD {PADD[cfg['state']]}",
                                     "source":self.market_sources.get(kind),"status":"available" if kind in active else "stale"}
                              for kind in indicator_specs if cfg.get("advanced_market",True) and self.market.get(kind)}
        advanced_status={kind:advanced_observations.get(kind,{}).get("status","missing") for kind in indicator_specs} if cfg.get("advanced_market",True) else {}
        # A temporary feed failure must not require waiting the full normal polling interval.
        self.update_interval=timedelta(hours=1 if cfg["forecast"] and any(v!="available" for v in states.values()) else cfg["refresh_hours"])
        try:
            storage_counts=await self.hass.async_add_executor_job(self.database.save,self.entry.entry_id,cfg["provider"],
                {"history":self.history,"market":archive_market,"cached":self.cached,"market_sources":self.market_sources,"observed":self.observed,"forecast_ledger":self.forecast_ledger,"advanced_checked":self.advanced_checked,"advanced_errors":self.advanced_errors},date.fromisoformat(now))
        except (sqlite3.Error,OSError) as exc:
            # A temporary disk failure must not make successfully fetched prices
            # or calculated forecasts unavailable. The next poll retries the save.
            warning=type(exc).__name__
            if getattr(self,"storage_error",None)!=warning:
                _LOGGER.warning("Gas Price Forecast history save failed: %s",warning)
            self.storage_error=warning
            storage_counts={"warning":warning}
        else:
            if getattr(self,"storage_error",None):
                _LOGGER.info("Gas Price Forecast history storage recovered")
            self.storage_error=None
        return {"day":day,"prices":self.cached["prices"],"forecasts":forecasts,"latest":latest,
                "aaa_error":aaa_error,"market_error":self.market_error,"local_stale":local_stale,
                "market_stale":market_stale,"market_states":states,"market_errors":errors,"forecast_mode":mode,"forecast_modes":modes,"market_sources":self.market_sources,"updated_at":datetime.now(timezone.utc).isoformat(),"storage_counts":storage_counts,"ai_news":ai_news,"ai_news_by_fuel":ai_by_fuel,"history_days":{f:len(v) for f,v in self.history.items()},"performance":performance,"recommendation":recommendation,"recommendations":recommendations,"recommendation_fuel":"regular","advanced_observations":advanced_observations,"advanced_status":advanced_status,"advanced_errors":self.advanced_errors if cfg.get("advanced_market",True) else {},"advanced_checked":self.advanced_checked}

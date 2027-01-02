"""Native configuration and options."""
import asyncio
from datetime import datetime, timezone
import logging
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from .const import DOMAIN, DEFAULTS, STATES, FUELS, selected_fuels
from .sources import aaa, markets, SourceError
from .news import valid_tavily_key
from .gemini import discover_gemini_agents, selected_agent, NONE

_LOGGER = logging.getLogger(__name__)

def select(options,multiple=False):
    return selector.SelectSelector(selector.SelectSelectorConfig(options=[selector.SelectOptionDict(value=k,label=v) for k,v in options.items()],mode=selector.SelectSelectorMode.LIST if multiple else selector.SelectSelectorMode.DROPDOWN,multiple=multiple))

def settings_schema(values,hass):
    agents={NONE:"Disabled — Tavily local analysis only"}
    agents.update({key:item["label"] for key,item in discover_gemini_agents(hass).items()})
    selected=selected_agent(values)
    if selected not in agents:
        agents[selected]="Previously selected Gemini agent (not currently eligible)"
    return vol.Schema({
        vol.Required("fuels",default=list(selected_fuels(values))):select(FUELS,multiple=True),
        vol.Required("forecast",default=values["forecast"]):bool,
        vol.Required("provider",default=values["provider"]):select({"eia":"EIA (free; optional API key)","fred":"FRED (free API key)","trading_economics":"Trading Economics (API subscription)"}),
        vol.Optional("api_key",default=values.get("api_key","")):selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)),
        vol.Optional("eia_api_key",default=values.get("eia_api_key","")):selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)),
        vol.Required("eia_route",default=values.get("eia_route","native")):select({"native":"EIA v2 data API (recommended)","legacy":"EIA v2 series ID adapter (legacy format)"}),
        vol.Optional("fred_api_key",default=values.get("fred_api_key","")):selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)),
        vol.Required("wholesale",default=values["wholesale"]):bool,
        vol.Required("regional",default=values["regional"]):bool,
        vol.Required("advanced_market",default=values.get("advanced_market",True)):bool,
        vol.Required("threshold",default=values["threshold"]):selector.NumberSelector(selector.NumberSelectorConfig(min=.01,max=.5,step=.01,mode=selector.NumberSelectorMode.BOX,unit_of_measurement="USD/gal")),
        vol.Required("refresh_hours",default=values["refresh_hours"]):selector.NumberSelector(selector.NumberSelectorConfig(min=3,max=24,step=1,mode=selector.NumberSelectorMode.BOX,unit_of_measurement="h")),
        vol.Required("ai_enabled",default=values.get("ai_enabled",False)):bool,
        vol.Optional("tavily_api_key",default=values.get("tavily_api_key","")):selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)),
        vol.Required("gemini_agent",default=selected):select(agents),
    })

async def validate_settings(hass, state, data):
    fuels=data.get("fuels",["regular"])
    if not isinstance(fuels,list) or not fuels or any(not isinstance(f,str) or f not in FUELS for f in fuels):
        return {"fuels":"fuel_required"}
    data["fuels"]=list(selected_fuels(data))
    if data.get("ai_enabled") and data["forecast"] and not valid_tavily_key(data.get("tavily_api_key")):
        return {"tavily_api_key":"tavily_key_required"}
    agent=data.get("gemini_agent",NONE)
    if data.get("ai_enabled") and data["forecast"] and agent!=NONE and (not isinstance(agent,str) or agent not in discover_gemini_agents(hass)):
        return {"gemini_agent":"gemini_agent_required"}
    if data["forecast"] and data["provider"]=="fred" and not data.get("fred_api_key","").strip():
        return {"fred_api_key":"fred_key_required"}
    if data["forecast"] and data["provider"]=="trading_economics" and not data.get("api_key","").strip():
        return {"api_key":"api_key_required"}
    if data["forecast"] and data["provider"]=="trading_economics":
        try:
            report = await markets(async_get_clientsession(hass), {**data,"state":state,"regional":False,"wholesale":False}, hass.async_add_executor_job)
            if not report["series"].get("oil"):
                return {"base":"market_connection"}
        except SourceError:
            return {"base":"market_connection"}
    return {}

class GasPriceForecastConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION=4
    def __init__(self):
        self.state=None
        self.metro=None
        self.areas={}

    async def async_step_user(self,user_input=None):
        errors={}
        if user_input:
            self.state=user_input["state"]
            try:
                _,self.areas=await aaa(async_get_clientsession(self.hass),self.state,self.hass.async_add_executor_job)
                return await self.async_step_metro()
            except SourceError:
                errors["base"]="aaa_connection"
        return self.async_show_form(step_id="user",data_schema=vol.Schema({vol.Required("state",default=self.state or "OH"):select(STATES)}),errors=errors)

    async def async_step_metro(self,user_input=None):
        if user_input:
            self.metro=user_input["metro"]
            await self.async_set_unique_id(f"{self.state}:{self.metro.casefold()}")
            self._abort_if_unique_id_configured()
            return await self.async_step_settings()
        return self.async_show_form(step_id="metro",data_schema=vol.Schema({vol.Required("metro"):select({a:a for a in self.areas})}))

    async def async_step_settings(self,user_input=None):
        errors={}
        if user_input is not None:
            errors=await validate_settings(self.hass,self.state,user_input)
            if not errors:
                return self.async_create_entry(title=f"{self.metro}, {STATES[self.state]}",data={"state":self.state,"metro":self.metro,**user_input})
        return self.async_show_form(step_id="settings",data_schema=settings_schema({**DEFAULTS,**(user_input or {})},self.hass),errors=errors)

    @staticmethod
    def async_get_options_flow(config_entry):
        return GasOptionsFlow()

def _display_size(value):
    if value is None:
        return "Unknown"
    if value < 1024 * 1024:
        return f"{value / 1024:,.1f} KiB"
    return f"{value / (1024 * 1024):,.2f} MiB"


def _repack_placeholders(result):
    return {"before":_display_size(result.get("before_bytes")),
            "after":_display_size(result.get("after_bytes")),
            "reclaimed":_display_size(result.get("recovered_bytes")),
            "estimate":_display_size(result.get("estimated_reclaimable_bytes")),
            "required":_display_size(result.get("required_free_bytes")),
            "available":_display_size(result.get("free_disk_bytes"))}


class GasOptionsFlow(config_entries.OptionsFlow):
    _repack_prepared=False
    _repack_task=None
    _progress_task=None

    async def async_step_init(self,user_input=None):
        return self.async_show_menu(step_id="init",menu_options=["settings","repack"])

    async def async_step_settings(self,user_input=None):
        errors={}
        if user_input is not None:
            errors=await validate_settings(self.hass,self.config_entry.data["state"],user_input)
            if not errors:
                return self.async_create_entry(title="",data=user_input)
        values={**DEFAULTS,**self.config_entry.data,**self.config_entry.options,**(user_input or {})}
        return self.async_show_form(step_id="settings",data_schema=settings_schema(values,self.hass),errors=errors)

    def _coordinator(self):
        return self.hass.data.get(DOMAIN,{}).get(self.config_entry.entry_id)

    def _repack_summary(self,result):
        status=result.get("status","failed")
        if status not in ("completed","skipped","insufficient_space","busy","unavailable","recovery_pending",
                          "recovered","recovery_required","cleanup_pending","failed"):
            status="failed"
        # This is a maintenance flow, not a settings update. An informational
        # terminal message deliberately leaves entry options unchanged.
        return self.async_abort(reason="repack_"+status,description_placeholders=_repack_placeholders(result))

    async def async_step_repack(self,user_input=None):
        self._repack_prepared=False
        coordinator=self._coordinator()
        if coordinator is None:
            return self._repack_summary({"status":"unavailable"})
        result=await self.hass.async_add_executor_job(coordinator.database.repack_estimate)
        if result["status"]!="ready":
            return self._repack_summary(result)
        self._repack_prepared=True
        # Native menu choices are actual Yes and No buttons. No custom frontend
        # or dashboard card is required, and previewing never starts a write.
        return self.async_show_menu(step_id="repack",menu_options=["repack_no","repack_yes"],
            description_placeholders=_repack_placeholders(result))

    async def async_step_repack_no(self,user_input=None):
        self._repack_prepared=False
        return self.async_abort(reason="repack_cancelled")

    async def _async_run_repack(self,coordinator):
        try:
            result=await self.hass.async_add_executor_job(coordinator.database.repack)
        except Exception as exc:
            _LOGGER.error("Gas Price Forecast database maintenance failed: %s",type(exc).__name__)
            result={"status":"failed"}
        result={**result,"checked_at":datetime.now(timezone.utc).isoformat()}
        # Every configured location uses the same file. Update the size and
        # diagnostics directly, without extra AAA/Tavily/Gemini requests.
        for current in tuple(self.hass.data.get(DOMAIN,{}).values()):
            if current.database.path!=coordinator.database.path:
                continue
            current.last_repack_result=result
            if current.data is not None and result.get("after_bytes") is not None:
                current.data={**current.data,"storage_counts":{
                    **current.data.get("storage_counts",{}),"database_size_bytes":result["after_bytes"]}}
            current.async_update_listeners()
        return result

    async def _async_wait_repack(self):
        # Closing the options dialog after confirming must not interrupt a
        # running SQLite operation or prevent updating the diagnostic sensors.
        return await asyncio.shield(self._repack_task)

    async def async_step_repack_yes(self,user_input=None):
        if self._repack_task is None:
            if not self._repack_prepared:
                return self.async_abort(reason="repack_cancelled")
            coordinator=self._coordinator()
            if coordinator is None:
                return self._repack_summary({"status":"unavailable"})
            self._repack_prepared=False
            self._repack_task=self.hass.async_create_task(self._async_run_repack(coordinator))
        if not self._repack_task.done():
            if self._progress_task is None or self._progress_task.cancelled():
                self._progress_task=self.hass.async_create_task(self._async_wait_repack())
            return self.async_show_progress(step_id="repack_yes",progress_action="repacking",
                progress_task=self._progress_task)
        return self.async_show_progress_done(next_step_id="repack_result")

    async def async_step_repack_result(self,user_input=None):
        if self._repack_task is None:
            return self.async_abort(reason="repack_cancelled")
        if not self._repack_task.done():
            return await self.async_step_repack_yes()
        if self._repack_task.cancelled():
            return self._repack_summary({"status":"failed"})
        return self._repack_summary(self._repack_task.result())

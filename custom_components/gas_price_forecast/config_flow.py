"""Native configuration and options."""
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from .const import DOMAIN, DEFAULTS, STATES, FUELS, selected_fuels
from .sources import aaa, markets, SourceError
from .ai import discover_agents, search_method, SEARCH_METHODS
from .news import valid_tavily_key
from datetime import time

def select(options,multiple=False):
    return selector.SelectSelector(selector.SelectSelectorConfig(options=[selector.SelectOptionDict(value=k,label=v) for k,v in options.items()],mode=selector.SelectSelectorMode.LIST if multiple else selector.SelectSelectorMode.DROPDOWN,multiple=multiple))

def settings_schema(values,hass):
    compatible=discover_agents(hass,method="any")
    agents={"none":"Select an AI news analysis agent" if compatible else "No compatible read-only AI agent configured"}
    agents.update({key:item["label"] for key,item in compatible.items()})
    selected=values.get("ai_agent","none")
    if selected not in agents:
        agents[selected]="Previously selected agent (not currently eligible)"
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
        vol.Required("ai_search_method",default=search_method(values)):select(SEARCH_METHODS),
        vol.Optional("tavily_api_key",default=values.get("tavily_api_key","")):selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)),
        vol.Required("ai_agent",default=selected):select(agents),
        vol.Required("ai_time",default=values.get("ai_time","12:30:00")):selector.TimeSelector(),
    })

async def validate_settings(hass, state, data):
    fuels=data.get("fuels",["regular"])
    if not isinstance(fuels,list) or not fuels or any(not isinstance(f,str) or f not in FUELS for f in fuels):
        return {"fuels":"fuel_required"}
    data["fuels"]=list(selected_fuels(data))
    if data.get("ai_enabled") and data["forecast"]:
        method=search_method(data)
        if not isinstance(method,str) or method not in SEARCH_METHODS:
            return {"ai_search_method":"ai_invalid_search_method"}
        if method=="tavily" and not valid_tavily_key(data.get("tavily_api_key")):
            return {"tavily_api_key":"tavily_key_required"}
        if data.get("ai_agent") not in discover_agents(hass,method=method):
            return {"ai_agent":"ai_analyzer_required" if method=="tavily" else "ai_agent_required"}
        try:
            if time.fromisoformat(data.get("ai_time","")).tzinfo is not None:
                raise ValueError
        except (TypeError,ValueError):
            return {"ai_time":"ai_invalid_time"}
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
    VERSION=3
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

class GasOptionsFlow(config_entries.OptionsFlow):
    async def async_step_init(self,user_input=None):
        errors={}
        if user_input is not None:
            errors=await validate_settings(self.hass,self.config_entry.data["state"],user_input)
            if not errors:
                return self.async_create_entry(title="",data=user_input)
        values={**DEFAULTS,**self.config_entry.data,**self.config_entry.options,**(user_input or {})}
        return self.async_show_form(step_id="init",data_schema=settings_schema(values,self.hass),errors=errors)

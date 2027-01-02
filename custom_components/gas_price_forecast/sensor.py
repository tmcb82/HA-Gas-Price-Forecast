from datetime import datetime, timezone
from homeassistant.core import callback
from homeassistant.components.sensor import SensorEntity, SensorDeviceClass, SensorStateClass
from homeassistant.const import UnitOfInformation
from homeassistant.helpers.entity import EntityCategory
from .const import DOMAIN,HORIZONS,PADD,TREND_STATES,SOURCE_STATUS_STATES,FUELS,GASOLINE_FUELS,selected_fuels
from .entity import GasEntity
from .ai import PROVIDERS
from .engine import expected_change,confidence_presentation,next_change_presentation,missing_value_presentation,COLLECTING_DATA

AI_SOURCE_LABELS = {platform: ("OpenAI ChatGPT" if platform=="openai_conversation" else provider)
                    for platform,(provider,_) in PROVIDERS.items()}
COLLECTING_ICON = "mdi:progress-clock"
UNKNOWN_ICON = "mdi:help-circle-outline"
DIRECTION_ICONS = {
    "rising": "mdi:trending-up", "Increase": "mdi:trending-up",
    "falling": "mdi:trending-down", "Decrease": "mdi:trending-down",
    "stable": "mdi:trending-neutral", "No Change": "mdi:trending-neutral",
    "collecting_data": COLLECTING_ICON, COLLECTING_DATA: COLLECTING_ICON,
}
FORECAST_ICONS = {
    "trend": "mdi:trending-neutral", "change": "mdi:swap-vertical",
    "change_date": "mdi:calendar-clock", "confidence": "mdi:gauge",
    "forecast": "mdi:chart-timeline-variant", "price": "mdi:calendar-range-outline",
}
ACTION_ICONS = {
    "Fill Up Now": "mdi:gas-station-outline", "Wait": "mdi:clock-outline",
    "Monitor Prices": "mdi:eye-outline", "No Change Expected": "mdi:check-circle-outline",
    COLLECTING_DATA: COLLECTING_ICON,
}
MARKET_ICONS = {
    "oil": "mdi:oil", "wholesale": "mdi:cash-multiple", "diesel_wholesale": "mdi:cash-multiple",
    "supply": "mdi:storage-tank-outline", "diesel_supply": "mdi:storage-tank-outline",
}
SOURCE_ICONS = {
    "initializing": "mdi:cloud-sync-outline", "connected": "mdi:cloud-check-outline",
    "partial": "mdi:cloud-alert-outline", "market_data_unavailable": "mdi:cloud-off-outline",
}


def grade_name(fuel,name):
    return name if fuel=="regular" else f"{FUELS[fuel]} {name}"


def grade_mode(data,fuel):
    return data.get("forecast_modes",{}).get(fuel,data.get("forecast_mode"))


async def async_setup_entry(hass,entry,async_add_entities):
    c=hass.data[DOMAIN][entry.entry_id]
    fuels=selected_fuels(c.config)
    entities=[PriceSensor(c,f) for f in fuels]+[DatabaseSizeSensor(c),AIAssistedPredictionsSensor(c),AISourceSensor(c),LastSuccessfulAIUpdateSensor(c)]
    if c.config["forecast"]:
        for fuel in fuels:
            entities.extend([ExpectedChangeSensor(c,fuel),NextChangeDateSensor(c,fuel),ConfidenceSensor(c,fuel)])
            entities.extend(ForecastSensor(c,kind,fuel=fuel) for kind in ("trend","change","forecast"))
            entities.extend(ForecastSensor(c,"price",h,fuel) for h in HORIZONS)
            entities.extend(RecommendationSensor(c,kind,fuel) for kind in ("action","days_until_increase","expected_increase"))
        entities.append(SourceStatusSensor(c))
        entities.append(MarketSensor(c,"oil","Crude oil price","USD/bbl"))
        if any(f in GASOLINE_FUELS for f in fuels):
            if c.config["wholesale"]:
                entities.append(MarketSensor(c,"wholesale","Wholesale gasoline price","USD/gal"))
            if c.config["regional"]:
                entities.append(MarketSensor(c,"supply","Regional gasoline stocks","kbbl"))
        if "diesel" in fuels:
            if c.config["wholesale"]:
                entities.append(MarketSensor(c,"diesel_wholesale","Wholesale diesel price","USD/gal"))
            if c.config["regional"]:
                entities.append(MarketSensor(c,"diesel_supply","Regional distillate stocks","kbbl"))
    async_add_entities(entities)


class PriceSensor(GasEntity,SensorEntity):
    _attr_native_unit_of_measurement="USD/gal"
    _attr_state_class=SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision=3
    def __init__(self,c,fuel="regular"):
        self.fuel=fuel
        super().__init__(c,f"{fuel}_price",grade_name(fuel,"Fuel price" if fuel=="diesel" else "Gas price"),"mdi:gas-station-outline")
    @property
    def available(self):
        return super().available and not self.data.get("local_stale") and self.native_value is not None
    @property
    def native_value(self):
        return self.data.get("prices",{}).get(self.fuel,{}).get("current")
    @property
    def extra_state_attributes(self):
        values=self.data.get("prices",{}).get(self.fuel,{})
        attrs={**values,"fuel":self.fuel,"source":"AAA","price_date":self.data.get("day"),"last_checked":self.data.get("updated_at"),"source_warning":self.data.get("aaa_error"),"history_observations":self.data.get("history_days",{}).get(self.fuel,0),"market_warning":self.data.get("market_error"),"forecast_mode":grade_mode(self.data,self.fuel)}
        if self.native_value is not None:
            for k in ("yesterday","week_ago","month_ago","year_ago"):
                if k in values:
                    attrs[k+"_change"]=round(self.native_value-values[k],4)
        return attrs

class HistoryAwareNumericMetadata:
    """Do not declare a numeric unit or precision while presenting text."""

    @property
    def native_unit_of_measurement(self):
        return None if self.native_value == COLLECTING_DATA else getattr(self, "_attr_native_unit_of_measurement", None)

    @property
    def suggested_display_precision(self):
        return None if self.native_value == COLLECTING_DATA else getattr(self, "_attr_suggested_display_precision", None)


class ForecastSensor(HistoryAwareNumericMetadata,GasEntity,SensorEntity):
    def __init__(self,c,kind,horizon=7,fuel="regular"):
        suffix={"trend":"price trend","change":"predicted price change","change_date":"next significant change date","confidence":"forecast confidence","forecast":"price forecast","price":f"{horizon}-day price forecast"}[kind]
        self.fuel=fuel
        super().__init__(c,f"{fuel}_{kind}_{horizon}",grade_name(fuel,suffix[:1].upper()+suffix[1:]),FORECAST_ICONS[kind])
        self.kind=kind; self.horizon=horizon
        if kind in ("price","change","forecast"):
            self._attr_native_unit_of_measurement="USD/gal"
            self._attr_suggested_display_precision=3
        if kind=="trend":
            self._attr_device_class=SensorDeviceClass.ENUM
            self._attr_options=list(TREND_STATES)
            self._attr_translation_key="price_trend"
    @property
    def icon(self):
        if self.kind=="trend":
            return DIRECTION_ICONS.get(self.native_value, UNKNOWN_ICON)
        if self.native_value==COLLECTING_DATA:
            return COLLECTING_ICON
        return self._attr_icon

    @property
    def predictions(self):
        return self.data.get("forecasts",{}).get(self.fuel,{})
    @property
    def available(self):
        return super().available and (self.kind in ("confidence","change_date") or bool(self.predictions))
    @property
    def native_value(self):
        p=self.predictions.get(str(self.horizon),{})
        if self.kind=="change_date":
            return next_change_presentation(self.predictions)
        value=p.get({"forecast":"price","price":"price","change":"change","trend":"trend","confidence":"confidence"}[self.kind])
        presented=missing_value_presentation(value,p.get("confidence_reason"))
        if self.kind=="trend" and presented==COLLECTING_DATA:
            return "collecting_data"
        return presented
    @property
    def extra_state_attributes(self):
        p=self.predictions.get(str(self.horizon),{})
        attrs={**p,"fuel":self.fuel,"source_date":self.data.get("day"),"market_provider":self.coordinator.config["provider"],"forecast_mode":grade_mode(self.data,self.fuel),"market_warning":self.data.get("market_error"),"threshold":self.coordinator.config["threshold"]}
        if self.kind in ("forecast","confidence"):
            performance=self.data.get("performance",{}).get(self.fuel,{}).get(str(self.horizon),{})
            attrs["live_evaluation"]={k:performance[k] for k in ("count","validated_count","mae","direction_accuracy") if k in performance}
        if self.kind in ("forecast","change_date"):
            attrs["forecasts"]=self.predictions
            if self.kind=="forecast" and self.coordinator.config.get("ai_enabled"):
                attrs["ai_news"]=self.data.get("ai_news_by_fuel",{}).get(self.fuel,self.data.get("ai_news",{}) if self.fuel=="regular" else {})
            attrs["timing_note"]="First modeled horizon crossing the selected threshold; not an exact event date."
        return attrs

class NextChangeDateSensor(ForecastSensor):
    """A real date when predicted, or a data-collection status when needed."""

    def __init__(self, coordinator,fuel="regular"):
        super().__init__(coordinator, "change_date",fuel=fuel)

    @property
    def device_class(self):
        # Home Assistant date sensors cannot expose arbitrary text as date values.
        return None if isinstance(self.native_value, str) else SensorDeviceClass.DATE


class ConfidenceSensor(ForecastSensor):
    """A validated percentage or an explicit data-collection status."""

    def __init__(self, coordinator,fuel="regular"):
        super().__init__(coordinator, "confidence",fuel=fuel)

    @property
    def presentation(self):
        return confidence_presentation(self.predictions.get(str(self.horizon), {}))

    @property
    def native_value(self):
        return self.presentation[0]

    @property
    def native_unit_of_measurement(self):
        return self.presentation[1]

class ExpectedChangeSensor(GasEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["Increase", "Decrease", "No Change", COLLECTING_DATA]

    def __init__(self, coordinator,fuel="regular"):
        self.fuel=fuel
        super().__init__(coordinator, f"{fuel}_expected_change", grade_name(fuel,"Expected Change"), "mdi:trending-neutral")

    @property
    def result(self):
        return expected_change(self.data.get("forecasts", {}).get(self.fuel, {}))

    @property
    def available(self):
        return super().available and self.native_value is not None

    @property
    def native_value(self):
        return self.result[0]

    @property
    def icon(self):
        return DIRECTION_ICONS.get(self.native_value, UNKNOWN_ICON)

    @property
    def extra_state_attributes(self):
        state, horizon, prediction = self.result
        return {**prediction, "fuel":self.fuel, "horizon_days": horizon,
                "expected_change_date": prediction.get("date") if state in ("Increase", "Decrease") else None,
                "source_date": self.data.get("day"),
                "forecast_mode": grade_mode(self.data,self.fuel),
                "threshold": self.coordinator.config["threshold"],
                "provisional": prediction.get("method") == "provisional" if state else None}

class RecommendationSensor(HistoryAwareNumericMetadata,GasEntity,SensorEntity):
    def __init__(self,c,kind,fuel="regular"):
        self.fuel=fuel
        names={"action":("Recommended Action","mdi:gas-station-outline"),
               "days_until_increase":("Days Until Expected Increase","mdi:calendar-arrow-right"),
               "expected_increase":("Expected Price Increase","mdi:cash-plus")}
        name,icon=names[kind]
        super().__init__(c,kind if fuel=="regular" else f"{fuel}_{kind}",grade_name(fuel,name),icon)
        self.kind=kind
        if kind=="action":
            self._attr_device_class=SensorDeviceClass.ENUM
            self._attr_options=["Fill Up Now","Wait","Monitor Prices","No Change Expected",COLLECTING_DATA]
        elif kind=="days_until_increase":
            self._attr_native_unit_of_measurement="d"
            self._attr_device_class=SensorDeviceClass.DURATION
        else:
            self._attr_native_unit_of_measurement="USD/gal"
            self._attr_suggested_display_precision=3

    @property
    def native_value(self):
        result=self.data.get("recommendations",{}).get(self.fuel,self.data.get("recommendation",{}) if self.fuel=="regular" else {})
        reason=result.get("decision_reason" if self.kind=="action" else "increase_reason")
        return missing_value_presentation(result.get(self.kind),reason)

    @property
    def icon(self):
        if self.kind=="action":
            return ACTION_ICONS.get(self.native_value, UNKNOWN_ICON)
        if self.native_value==COLLECTING_DATA:
            return COLLECTING_ICON
        return self._attr_icon

    @property
    def device_class(self):
        if self.kind=="days_until_increase" and self.native_value==COLLECTING_DATA:
            return None
        return getattr(self,"_attr_device_class",None)

    @property
    def extra_state_attributes(self):
        result=self.data.get("recommendations",{}).get(self.fuel,self.data.get("recommendation",{}) if self.fuel=="regular" else {})
        return {**result,"fuel":self.fuel,
                "source_date":self.data.get("day"),"forecast_mode":grade_mode(self.data,self.fuel),
                "threshold":self.coordinator.config["threshold"],
                "timing_note":"Earliest modeled net increase, not a guaranteed event date."}


class MarketSensor(GasEntity,SensorEntity):
    _attr_state_class=SensorStateClass.MEASUREMENT
    def __init__(self,c,kind,name,unit):
        super().__init__(c,kind,name,MARKET_ICONS[kind])
        self.kind=kind
        self._attr_native_unit_of_measurement=unit
        self._attr_suggested_display_precision=2
    @property
    def observation(self):
        return self.data.get("latest",{}).get(self.kind,{})
    @property
    def native_value(self):
        return self.observation.get("value")
    @property
    def available(self):
        if not super().available or self.native_value is None:
            return False
        return self.data.get("market_states",{}).get(self.kind)=="available"
    @property
    def extra_state_attributes(self):
        return {"observation_date":self.observation.get("date"),"source":self.observation.get("source") or ("EIA" if self.kind in ("supply","diesel_supply") else self.coordinator.config["provider"]),"region":f"PADD {PADD[self.coordinator.config['state']]}" if self.kind in ("supply","diesel_supply") else None,"source_warning":self.data.get("market_errors",{}).get(self.kind)}

class DatabaseSizeSensor(GasEntity,SensorEntity):
    _attr_entity_category=EntityCategory.DIAGNOSTIC
    _attr_device_class=SensorDeviceClass.DATA_SIZE
    _attr_state_class=SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement=UnitOfInformation.BYTES
    _attr_suggested_unit_of_measurement=UnitOfInformation.MEBIBYTES
    _attr_suggested_display_precision=2

    def __init__(self,c):
        super().__init__(c,"database_size","Database size","mdi:database-outline")

    @property
    def native_value(self):
        return self.data.get("storage_counts",{}).get("database_size_bytes")


def ai_predictions_enabled(config):
    return bool(config.get("forecast") and config.get("ai_enabled"))


def elapsed_presentation(stamp, now):
    """Return human-readable elapsed time and seconds until the next state change."""
    try:
        previous=datetime.fromisoformat(stamp)
        if previous.tzinfo is None:
            return None,None
        elapsed=(now-previous).total_seconds()
    except (TypeError,ValueError,OverflowError):
        return None,None
    if elapsed<0:
        return "0 seconds",1-elapsed
    for unit,label in ((86400,"day"),(3600,"hour"),(60,"minute"),(1,"second")):
        if elapsed>=unit or unit==1:
            count=int(elapsed//unit)
            return f"{count} {label}{'' if count==1 else 's'}",max(.05,unit-elapsed%unit)


class AIAssistedPredictionsSensor(GasEntity,SensorEntity):
    _attr_entity_category=EntityCategory.DIAGNOSTIC
    _attr_device_class=SensorDeviceClass.ENUM
    _attr_options=["Enabled","Disabled"]

    def __init__(self,c):
        super().__init__(c,"ai_assisted_predictions","AI-Assisted Predictions","mdi:brain")

    @property
    def available(self):
        # This state describes local configuration, not market/API connectivity.
        return True

    @property
    def native_value(self):
        return "Enabled" if ai_predictions_enabled(self.coordinator.config) else "Disabled"


class AISourceSensor(GasEntity,SensorEntity):
    _attr_entity_category=EntityCategory.DIAGNOSTIC
    _attr_device_class=SensorDeviceClass.ENUM
    _attr_options=["None",*AI_SOURCE_LABELS.values()]

    def __init__(self,c):
        super().__init__(c,"ai_source","AI Source","mdi:robot-outline")

    @property
    def available(self):
        return True

    @property
    def native_value(self):
        if not ai_predictions_enabled(self.coordinator.config):
            return "None"
        # Look up the configured agent's actual integration platform, not its
        # customizable entity ID, display name, availability or past results.
        from homeassistant.helpers import entity_registry as er
        agent=self.coordinator.config.get("ai_agent")
        if not agent or self.hass is None:
            return None
        item=er.async_get(self.hass).entities.get(agent)
        return AI_SOURCE_LABELS.get(item.platform) if item else None


class LastSuccessfulAIUpdateSensor(GasEntity,SensorEntity):
    _attr_entity_category=EntityCategory.DIAGNOSTIC

    def __init__(self,c):
        super().__init__(c,"last_successful_ai_assisted_update","Last Successful AI-Assisted Update","mdi:clock-outline")
        self._age_unsub=None

    @property
    def available(self):
        return True

    @property
    def last_success(self):
        return getattr(self.coordinator,"last_successful_ai_update",None)

    @property
    def native_value(self):
        if not ai_predictions_enabled(self.coordinator.config):
            return "Disabled"
        value,_=elapsed_presentation(self.last_success,datetime.now(timezone.utc))
        return COLLECTING_DATA if value is None else value

    @property
    def extra_state_attributes(self):
        return {"last_successful_update":self.last_success}

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.async_on_remove(self._cancel_age_update)
        self._schedule_age_update()

    @callback
    def _cancel_age_update(self):
        if self._age_unsub is not None:
            self._age_unsub()
            self._age_unsub=None

    @callback
    def _schedule_age_update(self):
        self._cancel_age_update()
        if not ai_predictions_enabled(self.coordinator.config):
            return
        _,delay=elapsed_presentation(self.last_success,datetime.now(timezone.utc))
        if delay is not None:
            from homeassistant.helpers.event import async_call_later
            self._age_unsub=async_call_later(self.hass,delay,self._async_age_tick)

    @callback
    def _async_age_tick(self,_now):
        self._age_unsub=None
        self.async_write_ha_state()
        self._schedule_age_update()

    @callback
    def _handle_coordinator_update(self):
        super()._handle_coordinator_update()
        self._schedule_age_update()


class SourceStatusSensor(GasEntity,SensorEntity):
    _attr_device_class=SensorDeviceClass.ENUM
    _attr_options=list(SOURCE_STATUS_STATES)
    _attr_translation_key="source_status"
    def __init__(self,c):
        super().__init__(c,"source_status","Data source status",SOURCE_ICONS["initializing"])
    @property
    def icon(self):
        return SOURCE_ICONS.get(self.native_value, UNKNOWN_ICON)

    @property
    def native_value(self):
        states=self.data.get("market_states",{})
        if not states:
            return "initializing"
        if all(v=="available" for v in states.values()):
            return "connected"
        if any(v=="available" for v in states.values()):
            return "partial"
        return "market_data_unavailable"
    @property
    def extra_state_attributes(self):
        return {"retail_source":"AAA","retail_date":self.data.get("day"),
                "retail_warning":self.data.get("aaa_error"),
                "market_provider":self.coordinator.config["provider"],
                "fred_api_key_configured":bool((self.coordinator.config.get("fred_api_key") or "").strip()),
                "eia_request_format":self.coordinator.config["eia_route"],
                "eia_connection_test":self.coordinator.eia_test,
                "eia_api_key_configured":bool((self.coordinator.config.get("eia_api_key") or "").strip()),
                "market_sources":self.data.get("market_sources",{}),
                "market_states":self.data.get("market_states",{}),
                "market_errors":self.data.get("market_errors",{}),
                "market_observations":{k:v["date"] for k,v in self.data.get("latest",{}).items()},
                "advanced_market_observations":self.data.get("advanced_observations",{}),
                "advanced_market_status":self.data.get("advanced_status",{}),
                "advanced_market_errors":self.data.get("advanced_errors",{}),
                "advanced_market_checked":self.data.get("advanced_checked"),
                "forecast_mode":self.data.get("forecast_mode"),
                "forecast_modes":self.data.get("forecast_modes",{}),
                "last_checked":self.data.get("updated_at"),
                "history_storage":self.data.get("storage_counts",{}),
                "ai_news_search_method":self.coordinator.config.get("ai_search_method","tavily"),
                "tavily_api_key_configured":bool((self.coordinator.config.get("tavily_api_key") or "").strip()),
                "ai_news":self.data.get("ai_news",{"status":"disabled"}),"ai_news_by_fuel":self.data.get("ai_news_by_fuel",{})}

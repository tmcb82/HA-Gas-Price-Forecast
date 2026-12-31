from homeassistant.components.binary_sensor import BinarySensorEntity
from .const import DOMAIN,FUELS,HORIZONS
from .entity import GasEntity

async def async_setup_entry(hass,entry,async_add_entities):
    c=hass.data[DOMAIN][entry.entry_id]
    if c.config["forecast"]:
        async_add_entities([PriceAlert(c,fuel,trend) for fuel in c.config["fuels"] if fuel != "regular" for trend in ("rising","falling")])

class PriceAlert(GasEntity,BinarySensorEntity):
    def __init__(self,c,fuel,trend):
        super().__init__(c,f"{fuel}_alert_{trend}",f"{FUELS[fuel]} price {'increase' if trend=='rising' else 'decrease'} expected","mdi:trending-up" if trend=="rising" else "mdi:trending-down")
        self.fuel=fuel;self.trend=trend
    @property
    def predictions(self):
        return self.data.get("forecasts",{}).get(self.fuel,{})
    @property
    def available(self):
        return super().available and bool(self.predictions)
    @property
    def match(self):
        return next((self.predictions[str(h)] for h in HORIZONS if self.predictions.get(str(h),{}).get("trend")==self.trend),None)
    @property
    def is_on(self):
        return self.match is not None
    @property
    def extra_state_attributes(self):
        return {**(self.match or {}),"source_date":self.data.get("day"),"forecast_mode":self.data.get("forecast_mode"),"provisional":bool(self.match and self.match["method"]=="provisional")}

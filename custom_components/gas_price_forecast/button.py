"""On-demand diagnostics for the EIA connection."""
from homeassistant.components.button import ButtonEntity
from homeassistant.helpers.entity import EntityCategory
from .const import DOMAIN
from .entity import GasEntity

async def async_setup_entry(hass,entry,async_add_entities):
    coordinator=hass.data[DOMAIN][entry.entry_id]
    if coordinator.config["forecast"]:
        async_add_entities([EiaTestButton(coordinator)])

class EiaTestButton(GasEntity,ButtonEntity):
    _attr_entity_category=EntityCategory.DIAGNOSTIC

    def __init__(self,coordinator):
        super().__init__(coordinator,"eia_test","Test EIA connection","mdi:lan-connect")

    async def async_press(self):
        await self.coordinator.async_test_eia()

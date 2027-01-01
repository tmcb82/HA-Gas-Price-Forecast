"""On-demand diagnostics for EIA and AI research."""
from homeassistant.components.button import ButtonEntity
from homeassistant.helpers.entity import EntityCategory
from .const import DOMAIN
from .entity import GasEntity

async def async_setup_entry(hass,entry,async_add_entities):
    coordinator=hass.data[DOMAIN][entry.entry_id]
    if coordinator.config["forecast"]:
        async_add_entities([EiaTestButton(coordinator),AIRequestButton(coordinator)])

class EiaTestButton(GasEntity,ButtonEntity):
    _attr_entity_category=EntityCategory.DIAGNOSTIC

    def __init__(self,coordinator):
        super().__init__(coordinator,"eia_test","Test EIA connection","mdi:lan-connect")

    async def async_press(self):
        await self.coordinator.async_test_eia()


class AIRequestButton(GasEntity,ButtonEntity):
    _attr_entity_category=EntityCategory.DIAGNOSTIC

    def __init__(self,coordinator):
        super().__init__(coordinator,"ai_request","Request AI-Assisted Update","mdi:refresh")

    @property
    def available(self):
        return self.coordinator.ai_request_available

    async def async_press(self):
        await self.coordinator.async_request_ai()

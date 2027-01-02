"""On-demand AI research diagnostic."""
from homeassistant.components.button import ButtonEntity
from homeassistant.helpers.entity import EntityCategory
from .const import DOMAIN
from .entity import GasEntity

async def async_setup_entry(hass,entry,async_add_entities):
    coordinator=hass.data[DOMAIN][entry.entry_id]
    if coordinator.config["forecast"]:
        async_add_entities([AIRequestButton(coordinator)])

class AIRequestButton(GasEntity,ButtonEntity):
    _attr_entity_category=EntityCategory.DIAGNOSTIC

    def __init__(self,coordinator):
        super().__init__(coordinator,"ai_request","Request AI-Assisted Update","mdi:refresh")

    @property
    def available(self):
        return self.coordinator.ai_request_available

    async def async_press(self):
        await self.coordinator.async_request_ai()

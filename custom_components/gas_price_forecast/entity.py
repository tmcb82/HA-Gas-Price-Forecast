from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.helpers.device_registry import DeviceInfo, DeviceEntryType
from .const import DOMAIN,selected_fuels

class GasEntity(CoordinatorEntity):
    _attr_has_entity_name=True
    def __init__(self,coordinator,key,name,icon):
        super().__init__(coordinator)
        self._attr_unique_id=f"{coordinator.entry.entry_id}_{key}"
        self._attr_name=name
        self._attr_icon=icon
        cfg=coordinator.config
        self._attr_device_info=DeviceInfo(identifiers={(DOMAIN,coordinator.entry.entry_id)},name=coordinator.entry.title,manufacturer="Gas Price Forecast",model="Regular Grade Fuel Price Monitor" if selected_fuels(cfg)==("regular",) else "Fuel Grade Price Monitor",configuration_url=f"https://gasprices.aaa.com/?state={cfg['state']}",entry_type=DeviceEntryType.SERVICE)
    @property
    def data(self):
        return self.coordinator.data or {}

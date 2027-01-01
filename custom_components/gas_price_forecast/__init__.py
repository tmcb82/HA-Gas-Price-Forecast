"""Gas Price Forecast integration."""
from homeassistant.const import Platform
from homeassistant.helpers import entity_registry as er
from .const import DOMAIN
from .coordinator import GasCoordinator
from .database import HistoryDatabase, DATABASE_DIRECTORY, DATABASE_FILENAME

PLATFORMS=[Platform.SENSOR,Platform.BUTTON]
SHARED_ENTITY_KEYS={"action","days_until_increase","expected_increase","source_status","oil","wholesale","supply","eia_test","database_size"}

async def async_migrate_entry(hass,entry):
    if entry.version>2:
        return False
    if entry.version==1:
        hass.config_entries.async_update_entry(entry,version=2,
            data={k:v for k,v in entry.data.items() if k!="fuels"},
            options={k:v for k,v in entry.options.items() if k!="fuels"})
    return True

async def async_setup_entry(hass,entry):
    coordinator=GasCoordinator(hass,entry)
    await coordinator.async_load()
    await coordinator.async_config_entry_first_refresh()
    hass.data.setdefault(DOMAIN,{})[entry.entry_id]=coordinator
    await hass.config_entries.async_forward_entry_setups(entry,PLATFORMS)
    registry=er.async_get(hass)
    # Remove obsolete entities from this entry, without changing regular or shared IDs.
    prefix=f"{entry.entry_id}_"
    for entity in er.async_entries_for_config_entry(registry,entry.entry_id):
        if entity.platform!=DOMAIN or not entity.unique_id.startswith(prefix):
            continue
        key=entity.unique_id[len(prefix):]
        if entity.domain=="binary_sensor" or (not key.startswith("regular_") and key not in SHARED_ENTITY_KEYS):
            registry.async_remove(entity.entity_id)
    entry.async_on_unload(entry.add_update_listener(async_reload_entry))
    coordinator.start_ai_schedule()
    return True

async def async_reload_entry(hass,entry):
    await hass.config_entries.async_reload(entry.entry_id)

async def async_unload_entry(hass,entry):
    if await hass.config_entries.async_unload_platforms(entry,PLATFORMS):
        coordinator=hass.data[DOMAIN].pop(entry.entry_id)
        await coordinator.async_shutdown()
        await hass.async_add_executor_job(coordinator.database.close)
        return True
    return False

async def async_remove_entry(hass,entry):
    from homeassistant.helpers.storage import Store
    coordinator=hass.data.get(DOMAIN,{}).get(entry.entry_id)
    if coordinator:
        await coordinator.async_shutdown()
        await hass.async_add_executor_job(coordinator.database.close)
    database=HistoryDatabase(hass.config.path(DATABASE_DIRECTORY,DATABASE_FILENAME))
    def other_entries():
        return any(e.entry_id!=entry.entry_id for e in hass.config_entries.async_entries(DOMAIN))
    await hass.async_add_executor_job(database.remove,entry.entry_id,other_entries())
    # Recheck after the executor returns in case another location was removed
    # concurrently while this operation was pending.
    if not other_entries():
        await hass.async_add_executor_job(database.remove,entry.entry_id,False)
    await Store(hass,1,f"{DOMAIN}.{entry.entry_id}").async_remove()

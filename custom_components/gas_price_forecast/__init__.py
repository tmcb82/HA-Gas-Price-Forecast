"""Gas Price Forecast integration."""
from homeassistant.const import Platform
from homeassistant.helpers import entity_registry as er
from .const import DOMAIN,DEFAULTS,HORIZONS,GASOLINE_FUELS,selected_fuels
from .coordinator import GasCoordinator
from .database import HistoryDatabase, DATABASE_DIRECTORY, DATABASE_FILENAME

PLATFORMS=[Platform.SENSOR,Platform.BUTTON]
def desired_entity_keys(config):
    """Keep stable regular IDs and create only selected fuel entities."""
    fuels=selected_fuels(config)
    keys={"database_size","ai_assisted_predictions","ai_source","last_successful_ai_assisted_update",*(f"{f}_price" for f in fuels)}
    if not config["forecast"]:
        return keys
    keys.update(("source_status","oil","eia_test","ai_request"))
    for fuel in fuels:
        keys.update(f"{fuel}_{kind}_7" for kind in ("trend","change","change_date","confidence","forecast"))
        keys.update(f"{fuel}_price_{h}" for h in HORIZONS)
        keys.add(f"{fuel}_expected_change")
        keys.update(k if fuel=="regular" else f"{fuel}_{k}" for k in ("action","days_until_increase","expected_increase"))
    if any(f in GASOLINE_FUELS for f in fuels):
        if config["wholesale"]:
            keys.add("wholesale")
        if config["regional"]:
            keys.add("supply")
    if "diesel" in fuels:
        if config["wholesale"]:
            keys.add("diesel_wholesale")
        if config["regional"]:
            keys.add("diesel_supply")
    return keys


async def async_migrate_entry(hass,entry):
    if entry.version>4:
        return False
    if entry.version<4:
        data=dict(entry.data); options=dict(entry.options)
        if entry.version<3:
            data["fuels"]=list(selected_fuels(data))
            if "fuels" in options:
                options["fuels"]=list(selected_fuels(options))
        # Keep the existing enable setting and Tavily key, but remove all
        # obsolete provider/agent/time options from legacy config entries.
        for values in (data,options):
            for key in ("ai_agent","ai_search_method","ai_time"):
                values.pop(key,None)
        hass.config_entries.async_update_entry(entry,version=4,data=data,options=options)
    return True

async def async_setup_entry(hass,entry):
    coordinator=GasCoordinator(hass,entry)
    try:
        await coordinator.async_load()
        await coordinator.async_config_entry_first_refresh()
        hass.data.setdefault(DOMAIN,{})[entry.entry_id]=coordinator
        await hass.config_entries.async_forward_entry_setups(entry,PLATFORMS)
    except BaseException:
        # Also clean up cancelled or deferred setup, without removing history.
        hass.data.get(DOMAIN,{}).pop(entry.entry_id,None)
        try:
            await coordinator.async_shutdown()
        finally:
            await hass.async_add_executor_job(coordinator.database.close)
        raise
    registry=er.async_get(hass)
    # Remove obsolete or deselected entities, without changing retained IDs.
    # Keep registry IDs when forecasting or optional market sensors are
    # temporarily disabled, as in previous releases. Remove deselected grades.
    desired=desired_entity_keys({**DEFAULTS,**entry.data,**entry.options,"forecast":True,"wholesale":True,"regional":True})
    prefix=f"{entry.entry_id}_"
    for entity in er.async_entries_for_config_entry(registry,entry.entry_id):
        if entity.platform!=DOMAIN or not entity.unique_id.startswith(prefix):
            continue
        key=entity.unique_id[len(prefix):]
        if entity.domain=="binary_sensor" or key not in desired:
            registry.async_remove(entity.entity_id)
    entry.async_on_unload(entry.add_update_listener(async_reload_entry))
    coordinator.start_ai_schedule()
    return True

async def async_reload_entry(hass,entry):
    await hass.config_entries.async_reload(entry.entry_id)

async def async_unload_entry(hass,entry):
    if await hass.config_entries.async_unload_platforms(entry,PLATFORMS):
        coordinator=hass.data.get(DOMAIN,{}).pop(entry.entry_id,None)
        if coordinator:
            try:
                await coordinator.async_shutdown()
            finally:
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

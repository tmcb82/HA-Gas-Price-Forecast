"""SQLite history archive, migration, retention and removal regression tests."""
import asyncio
import importlib.util
import pathlib
import sqlite3
import sys
import tempfile
import types
import unittest
from datetime import date, datetime, timezone
from unittest.mock import AsyncMock, Mock, patch
from concurrent.futures import ThreadPoolExecutor

root=pathlib.Path(__file__).resolve().parents[1]
if "gas_price_forecast" not in sys.modules:
    pkg=types.ModuleType("gas_price_forecast")
    pkg.__path__=[str(root/"custom_components/gas_price_forecast")]
    sys.modules[pkg.__name__]=pkg
from gas_price_forecast.database import HistoryDatabase
from gas_price_forecast.learning import record_forecasts

TODAY=date(2027,1,1)


def legacy():
    return {
        "provider":"eia",
        "history":{"regular":{"2024-01-01":3.10,"2026-12-30":3.02,"2026-12-31":3.18}},
        "observed":{"regular":{"2024-01-01":3.10,"2026-12-30":3.02,"2026-12-31":3.18}},
        "cached":{"day":"2026-12-31","prices":{"regular":{"current":3.18}}},
        "market":{"oil":{"2020-12-31":53,"2022-01-01":76,"2026-12-31":81}},
        "market_sources":{"oil":"EIA API"},"advanced_checked":"2026-12-31","advanced_errors":{},
        "forecast_ledger":{
            "regular:2024-01-01:1":{"fuel":"regular","origin":"2024-01-01","target":"2024-01-02","horizon":"1","actual_change":.12},
            "regular:2026-12-31:1":{"fuel":"regular","origin":"2026-12-31","target":"2027-01-01","horizon":"1","actual_change":None},
        },
    }


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=pathlib.Path(self.tmp.name)/"gas_price_forecast"/"gas_price_forecast.db"
        self.db=HistoryDatabase(self.path)

    def query(self,sql,params=()):
        with sqlite3.connect(self.path) as con:
            return con.execute(sql,params).fetchall()

    def test_incremental_saves_keep_mutations_and_next_day_rows(self):
        state=self.db.load_or_migrate("columbus","eia",legacy(),TODAY)
        self.db.save("columbus","eia",state,TODAY)
        delta,_=self.db._delta(state,("columbus","eia",TODAY))
        self.assertEqual(delta["forecast_ledger"],{})
        self.assertEqual(delta["history"]["regular"],{})
        self.assertEqual(delta["market"]["oil"],{})
        key="regular:2026-12-31:1"
        state["forecast_ledger"][key]["actual_change"]=.09
        state["observed"]["regular"]["2026-12-31"]=3.19
        state["market"]["oil"]["2026-12-31"]=81.1
        state["history"]["regular"]["2027-01-02"]=3.25
        self.db.save("columbus","eia",state,TODAY)
        self.assertEqual(self.query("SELECT observed_price FROM prices WHERE day='2026-12-31'"),[(3.19,)])
        self.assertEqual(self.query("SELECT value FROM market WHERE day='2026-12-31'"),[(81.1,)])
        import json
        self.assertEqual(json.loads(self.query("SELECT record FROM forecasts WHERE forecast_key=?",(key,))[0][0])["actual_change"],.09)
        self.assertEqual(self.query("SELECT training_price FROM prices WHERE day='2027-01-02'"),[])
        state["market"]["oil"]["2027-01-02"]=81.5
        delta,_=self.db._delta(state,("columbus","eia",date(2027,1,2)))
        self.assertEqual(delta["forecast_ledger"],{})
        self.assertEqual(delta["history"]["regular"],{"2027-01-02":3.25})
        self.assertEqual(delta["market"]["oil"],{"2027-01-02":81.5})
        self.db.save("columbus","eia",state,date(2027,1,2))
        self.assertEqual(self.query("SELECT training_price FROM prices WHERE day='2027-01-02'"),[(3.25,)])
        self.assertEqual(self.query("SELECT value FROM market WHERE day='2027-01-02'"),[(81.5,)])

    @unittest.skipUnless(sys.platform.startswith("linux"),"POSIX file permissions")
    def test_new_database_permissions_and_existing_modes_preserved(self):
        import stat
        self.db.load_or_migrate("columbus","eia",legacy(),TODAY)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode)&0o077,0)
        self.assertEqual(stat.S_IMODE(self.path.parent.stat().st_mode)&0o077,0)
        self.path.chmod(0o640)
        self.db.load_or_migrate("columbus","eia",None,TODAY)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode),0o640)

    def test_multi_fuel_archive_and_daily_changes_do_not_mix(self):
        data=legacy()
        data["history"]["premium"]={"2026-12-30":4.0,"2026-12-31":3.9}
        data["observed"]["premium"]=dict(data["history"]["premium"])
        data["history"]["diesel"]={"2026-12-30":3.5,"2026-12-31":3.8}
        data["observed"]["diesel"]=dict(data["history"]["diesel"])
        result=self.db.load_or_migrate("columbus","eia",data,TODAY)
        self.assertEqual(result["observed"]["premium"],data["observed"]["premium"])
        self.assertEqual(self.query("SELECT fuel,change FROM daily_price_changes ORDER BY fuel"),[("diesel",.3),("premium",-.1),("regular",.16)])
        self.db.save("columbus","eia",result,TODAY)
        result["observed"]["diesel"]["2026-12-31"]=3.81
        self.db.save("columbus","eia",result,TODAY)
        result["history"].pop("diesel")
        result["observed"].pop("diesel")
        self.db.save("columbus","eia",result,TODAY)
        reopened=HistoryDatabase(self.path).load_or_migrate("columbus","eia",None,TODAY)
        self.assertEqual(reopened["observed"]["diesel"]["2026-12-31"],3.81)

    def test_failed_save_does_not_advance_snapshot(self):
        state=self.db.load_or_migrate("columbus","eia",legacy(),TODAY)
        self.db.save("columbus","eia",state,TODAY)
        state["history"]["regular"]["2027-01-01"]=3.23
        with patch.object(self.db,"_write",side_effect=sqlite3.OperationalError("test")):
            with self.assertRaises(sqlite3.OperationalError):
                self.db.save("columbus","eia",state,TODAY)
        self.db.save("columbus","eia",state,TODAY)
        self.assertEqual(self.query("SELECT training_price FROM prices WHERE day='2027-01-01'"),[(3.23,)])

    def test_migration_preserves_archive_and_bounded_working_data(self):
        result=self.db.load_or_migrate("columbus","eia",legacy(),TODAY)
        self.assertEqual(result["history"],{"regular":{"2026-12-30":3.02,"2026-12-31":3.18}})
        self.assertEqual(result["observed"],result["history"])
        self.assertEqual(result["cached"],legacy()["cached"])
        self.assertEqual(result["market"],{"oil":{"2026-12-31":81}})
        self.assertEqual(result["market_sources"],{"oil":"EIA API"})
        self.assertEqual(set(result["forecast_ledger"]),{"regular:2026-12-31:1"})
        self.assertEqual(self.query("SELECT COUNT(*) FROM prices"),[(3,)])
        self.assertEqual(self.query("SELECT COUNT(*) FROM forecasts"),[(2,)])
        self.assertEqual(self.query("SELECT day FROM market ORDER BY day"),[("2022-01-01",),("2026-12-31",)])
        self.assertEqual(self.query("SELECT day,change FROM daily_price_changes"),[("2026-12-31",.16)])
        # Repeated setup or stale leftover HA storage must never overwrite SQLite.
        stale=legacy()
        stale["history"]["regular"]["2026-12-31"]=9
        self.assertEqual(self.db.load_or_migrate("columbus","eia",stale,TODAY),result)

    def test_saving_working_window_keeps_old_prices_and_learning(self):
        state=self.db.load_or_migrate("columbus","eia",legacy(),TODAY)
        state["history"]["regular"]["2027-01-01"]=3.25
        state["observed"]["regular"]["2027-01-01"]=3.25
        state["forecast_ledger"]["regular:2026-12-31:1"]["actual_change"]=.07
        counts=self.db.save("columbus","eia",state,TODAY)
        self.assertEqual({k:v for k,v in counts.items() if k!="database_size_bytes"},{"price_days":4,"observed_days":4,"forecast_records":2,"market_observations":2})
        self.assertEqual(counts["database_size_bytes"],self.path.stat().st_size)
        self.assertEqual(self.db.save("columbus","eia",state,TODAY),counts)
        # Advance the clock; only recent rows are loaded, not the full archive.
        later=date(2030,1,1)
        new=self.db.load_or_migrate("columbus","eia",None,later)
        self.assertEqual(new["history"],{"regular":{}})
        self.assertEqual(new["forecast_ledger"],{})
        self.db.save("columbus","eia",new,later)
        self.assertEqual(self.query("SELECT COUNT(*) FROM prices"),[(4,)])
        self.assertEqual(self.query("SELECT COUNT(*) FROM forecasts"),[(2,)])
        self.assertEqual(self.query("SELECT day FROM market"),[("2026-12-31",)])
        self.assertEqual(self.query("SELECT day,change FROM daily_price_changes ORDER BY day"),[("2026-12-31",.16),("2027-01-01",.07)])

    def test_size_is_shared_and_includes_sidecars(self):
        self.assertIsNone(self.db.size_bytes())
        self.assertFalse(self.path.exists())
        self.db.load_or_migrate("columbus","eia",legacy(),TODAY)
        self.db.load_or_migrate("cleveland","eia",legacy(),TODAY)
        size=self.db.size_bytes()
        self.assertEqual(size,self.path.stat().st_size)
        for suffix,n in (("-journal",17),("-wal",23),("-shm",33)):
            pathlib.Path(str(self.path)+suffix).write_bytes(b"x"*n)
        self.assertEqual(self.db.size_bytes(),size+73)
        self.assertEqual(HistoryDatabase(self.path).size_bytes(),size+73)
        for suffix in ("-journal","-wal","-shm"):
            pathlib.Path(str(self.path)+suffix).unlink()

    def test_market_provider_isolated_and_locations_independent(self):
        self.db.load_or_migrate("columbus","eia",legacy(),TODAY)
        switched=self.db.load_or_migrate("columbus","fred",None,TODAY)
        self.assertEqual(switched["market"],{})
        switched["market"]={"oil":{"2026-12-31":82}}
        switched["market_sources"]={"oil":"FRED API"}
        self.db.save("columbus","fred",switched,TODAY)
        self.assertEqual(self.db.load_or_migrate("columbus","eia",None,TODAY)["market"],{"oil":{"2026-12-31":81}})
        self.assertEqual(self.db.load_or_migrate("columbus","fred",None,TODAY)["market_sources"],{"oil":"FRED API"})
        other=self.db.load_or_migrate("cleveland","fred",None,TODAY)
        self.assertEqual(other["history"],{"regular":{}})
        self.assertEqual(other["market"],{})

    def test_location_removal_cascades_and_last_removes_database(self):
        for location in ("columbus","cleveland"):
            self.db.load_or_migrate(location,"eia",legacy(),TODAY)
        self.db.remove("columbus",True)
        self.assertTrue(self.path.exists())
        for table in ("locations","prices","market","provider_state","forecasts"):
            self.assertEqual(self.query(f"SELECT DISTINCT entry_id FROM {table}"),[("cleveland",)])
        unrelated=self.path.parent/"leave_me.txt"
        unrelated.write_text("not integration data")
        self.db.remove("cleveland",False)
        self.assertFalse(self.path.exists())
        self.assertTrue(unrelated.exists())
        self.assertFalse(any(pathlib.Path(str(self.path)+s).exists() for s in ("-journal","-wal","-shm")))
        self.db.remove("cleveland",False)    # Idempotent

    def test_unmigrated_other_entry_keeps_database_until_removed(self):
        self.db.load_or_migrate("columbus","eia",legacy(),TODAY)
        self.db.remove("columbus",True)
        self.assertTrue(self.path.exists())
        self.db.remove("cleveland",False)
        self.assertFalse(self.path.exists())
        self.assertFalse(self.path.parent.exists())

    def test_unloaded_writer_cannot_recreate_deleted_database(self):
        self.db.load_or_migrate("columbus","eia",legacy(),TODAY)
        self.db.close()
        HistoryDatabase(self.path).remove("columbus",False)
        self.assertEqual(self.db.save("columbus","eia",legacy(),TODAY),{})
        self.assertFalse(self.path.exists())

    def test_failed_import_rolls_back_and_can_be_retried(self):
        broken=legacy()
        broken["forecast_ledger"]["broken"]={"fuel":"regular"}
        with self.assertRaises(KeyError):
            self.db.load_or_migrate("columbus","eia",broken,TODAY)
        self.assertEqual(self.query("SELECT COUNT(*) FROM locations"),[(0,)])
        self.assertEqual(self.query("SELECT COUNT(*) FROM prices"),[(0,)])
        self.db.load_or_migrate("columbus","eia",legacy(),TODAY)
        self.assertEqual(self.query("SELECT COUNT(*) FROM prices"),[(3,)])

    def test_concurrent_location_writes(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda i:HistoryDatabase(self.path).load_or_migrate(str(i),"eia",legacy(),TODAY),range(4)))
        self.assertEqual(self.query("SELECT COUNT(*) FROM locations"),[(4,)])
        self.assertEqual(self.query("SELECT COUNT(*) FROM forecasts"),[(8,)])

    def test_new_ledger_keeps_complete_prediction(self):
        pred={"date":"2027-01-02","change":.1,"method":"ensemble","confidence":80,"model_weights":{"ridge":1.0}}
        actual={"regular":{"2027-01-01":3.2}}
        ledger=record_forecasts({},{"regular":{"1":pred}},actual,"2027-01-01","market",.05,"2027-01-01","eia")
        saved=ledger["regular:2027-01-01:1"]["prediction"]
        self.assertEqual(saved,pred)
        pred["model_weights"]["ridge"]=0
        self.assertEqual(saved["model_weights"]["ridge"],1.0)


class HomeAssistantStorageHooksTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=pathlib.Path(self.tmp.name)/"gas_price_forecast"/"gas_price_forecast.db"

    async def test_coordinator_migration_only_deletes_legacy_after_commit(self):
        coordinator_base=types.ModuleType("homeassistant.helpers.update_coordinator")
        coordinator_base.DataUpdateCoordinator=object
        coordinator_base.UpdateFailed=RuntimeError
        http=types.ModuleType("homeassistant.helpers.aiohttp_client")
        http.async_get_clientsession=Mock()
        store=types.ModuleType("homeassistant.helpers.storage")
        store.Store=Mock()
        with patch.dict(sys.modules,{"homeassistant.helpers.update_coordinator":coordinator_base,
            "homeassistant.helpers.aiohttp_client":http,"homeassistant.helpers.storage":store}):
            spec=importlib.util.spec_from_file_location("gas_price_forecast.coordinator_sqlite_test",root/"custom_components/gas_price_forecast/coordinator.py")
            module=importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            c=module.GasCoordinator.__new__(module.GasCoordinator)
            c.hass=types.SimpleNamespace(async_add_executor_job=asyncio.to_thread)
            c.entry=types.SimpleNamespace(entry_id="columbus")
            c.config={"provider":"eia"}
            c.database=HistoryDatabase(self.path)
            broken=legacy()
            broken["forecast_ledger"]["broken"]={"fuel":"regular"}
            c.store=types.SimpleNamespace(async_load=AsyncMock(return_value=broken),async_remove=AsyncMock())
            with patch.object(module,"datetime",wraps=datetime) as clock:
                clock.now.return_value=datetime(2027,1,1,tzinfo=timezone.utc)
                with self.assertRaises(KeyError):
                    await c.async_load()
                c.store.async_remove.assert_not_called()
                c.store.async_load.return_value=legacy()
                await c.async_load()
            c.store.async_remove.assert_awaited_once()
            self.assertEqual(c.history["regular"]["2026-12-31"],3.18)
            self.assertEqual(c.market_sources,{"oil":"EIA API"})

    async def test_multi_fuel_coordinator_refresh_and_missing_grade(self):
        from gas_price_forecast.const import DEFAULTS
        from gas_price_forecast.engine import ForecastCache
        base=types.ModuleType("homeassistant.helpers.update_coordinator")
        base.DataUpdateCoordinator=object
        base.UpdateFailed=RuntimeError
        http=types.ModuleType("homeassistant.helpers.aiohttp_client")
        http.async_get_clientsession=Mock()
        store=types.ModuleType("homeassistant.helpers.storage")
        store.Store=Mock()
        with patch.dict(sys.modules,{"homeassistant.helpers.update_coordinator":base,
            "homeassistant.helpers.aiohttp_client":http,"homeassistant.helpers.storage":store}):
            spec=importlib.util.spec_from_file_location("gas_price_forecast.multifuel_coordinator_test",root/"custom_components/gas_price_forecast/coordinator.py")
            module=importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            c=module.GasCoordinator.__new__(module.GasCoordinator)
            c.hass=types.SimpleNamespace(async_add_executor_job=asyncio.to_thread)
            c.entry=types.SimpleNamespace(entry_id="columbus")
            c.config={**DEFAULTS,"state":"OH","metro":"Columbus","fuels":["regular","midgrade","premium","diesel"],"advanced_market":False}
            c._ai_lock=asyncio.Lock()
            c._ai_stopping=False
            c.database=HistoryDatabase(self.path)
            c.store=types.SimpleNamespace(async_load=AsyncMock(return_value=None),async_remove=AsyncMock())
            c.session=None
            c.forecast_cache=ForecastCache()
            c.market_error=None
            c.cached=None
            c.market={}
            c.market_sources={}
            prices={f:{"current":p,"yesterday":p-.03} for f,p in (("regular",3),("midgrade",3.5),("premium",4),("diesel",4.5))}
            day="2027-01-01"
            market={"series":{"oil":{day:80},"wholesale":{day:2.1},"diesel_wholesale":{day:3.1}},"sources":{},"errors":{}}
            with patch.object(module,"datetime",wraps=datetime) as clock,patch.object(module,"aaa",new=AsyncMock(return_value=(day,{"Columbus":prices}))) as aaa_fetch,patch.object(module,"markets",new=AsyncMock(return_value=market)):
                clock.now.return_value=datetime(2027,1,1,18,tzinfo=timezone.utc)
                await c.async_load()
                result=await c._async_update_data()
                self.assertEqual(set(result["forecasts"]),set(prices))
                self.assertEqual(set(result["recommendations"]),set(prices))
                self.assertEqual(result["prices"]["diesel"]["current"],4.5)
                self.assertEqual(result["storage_counts"]["forecast_records"],16)
                # A missing grade must not suppress the remaining fuel prices or invent a diesel quote.
                aaa_fetch.return_value=(day,{"Columbus":{k:v for k,v in prices.items() if k!="diesel"}})
                result=await c._async_update_data()
                self.assertNotIn("diesel",result["prices"])
                self.assertNotIn("diesel",result["forecasts"])
                self.assertIn("premium",result["forecasts"])
                self.assertEqual(c.observed["diesel"][day],4.5)
                archived=c.database.load_or_migrate("columbus","eia",None,TODAY)
                self.assertEqual(archived["observed"]["diesel"][day],4.5)
                # A temporary SQLite failure should not take down price/forecast sensors.
                with patch.object(c.database,"save",side_effect=sqlite3.OperationalError("private file path")):
                    result=await c._async_update_data()
                    self.assertEqual(result["storage_counts"],{"warning":"OperationalError"})
                    self.assertEqual(result["prices"]["premium"]["current"],4)
                    self.assertIn("premium",result["forecasts"])
                result=await c._async_update_data()
                self.assertIn("database_size_bytes",result["storage_counts"])
                # Unselected valid grades are not a valid publication for this entry.
                aaa_fetch.return_value=(day,{"Columbus":{"midgrade":{"current":3.5}}})
                c.config["fuels"]=["premium"]
                await c.async_load()
                result=await c._async_update_data()
                self.assertEqual(set(result["prices"]),{"premium"})
                self.assertIsNotNone(result["aaa_error"])

                # A successful research report updates the coordinator diagnostic,
                # and an unavailable agent or reload must retain that timestamp.
                c.config.update(ai_enabled=True,ai_agent="ai_task.openai",ai_search_method="agent_search")
                with patch("gas_price_forecast.ai.discover_agents",return_value={"ai_task.openai":{"provider":"OpenAI","available":True}}) as agents,patch("gas_price_forecast.ai.research",new=AsyncMock(return_value={"status":"no_evidence","events":[]})) as research,patch("gas_price_forecast.ai.datetime",wraps=datetime) as ai_clock:
                    ai_clock.now.return_value=datetime(2027,1,1,18,tzinfo=timezone.utc)
                    await c._async_update_data()
                    self.assertEqual(c.last_successful_ai_update,"2027-01-01T18:00:00+00:00")
                    agents.return_value={}
                    await c._async_update_data()
                    self.assertEqual(c.last_successful_ai_update,"2027-01-01T18:00:00+00:00")
                    research.assert_awaited_once()
                await c.async_load()
                self.assertEqual(c.last_successful_ai_update,"2027-01-01T18:00:00+00:00")


    async def test_remove_hook_and_reload_leave_correct_database(self):
        home=types.ModuleType("homeassistant")
        ha_const=types.ModuleType("homeassistant.const")
        ha_const.Platform=types.SimpleNamespace(SENSOR="sensor",BUTTON="button")
        helpers=types.ModuleType("homeassistant.helpers")
        helpers.entity_registry=Mock()
        storage=types.ModuleType("homeassistant.helpers.storage")
        storage.Store=Mock(return_value=types.SimpleNamespace(async_remove=AsyncMock()))
        coordinator=types.ModuleType("gas_price_forecast.coordinator")
        coordinator.GasCoordinator=Mock()
        with patch.dict(sys.modules,{"homeassistant":home,"homeassistant.const":ha_const,"homeassistant.helpers":helpers,
            "homeassistant.helpers.storage":storage,"gas_price_forecast.coordinator":coordinator}):
            spec=importlib.util.spec_from_file_location("gas_price_forecast.integration_sqlite_test",root/"custom_components/gas_price_forecast/__init__.py")
            spec.submodule_search_locations=None
            module=importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            # A setup retry must release the coordinator and database.
            c_failed=types.SimpleNamespace(database=Mock(),async_shutdown=AsyncMock(),
                async_load=AsyncMock(),async_config_entry_first_refresh=AsyncMock(side_effect=RuntimeError("retry")))
            module.GasCoordinator.return_value=c_failed
            failed_hass=types.SimpleNamespace(data={},async_add_executor_job=asyncio.to_thread)
            with self.assertRaisesRegex(RuntimeError,"retry"):
                await module.async_setup_entry(failed_hass,types.SimpleNamespace(entry_id="failed"))
            c_failed.async_shutdown.assert_awaited_once()
            c_failed.database.close.assert_called_once()
            self.assertNotIn("failed",failed_hass.data.get("gas_price_forecast",{}))
            db=HistoryDatabase(self.path)
            for loc in ("columbus","cleveland"):
                db.load_or_migrate(loc,"eia",legacy(),TODAY)
            e1=types.SimpleNamespace(entry_id="columbus")
            e2=types.SimpleNamespace(entry_id="cleveland")
            c=types.SimpleNamespace(database=db,async_shutdown=AsyncMock())
            config_entries=types.SimpleNamespace(async_entries=Mock(return_value=[e1,e2]),async_unload_platforms=AsyncMock(return_value=True))
            hass=types.SimpleNamespace(config=types.SimpleNamespace(path=lambda *p:str(pathlib.Path(self.tmp.name).joinpath(*p))),
                config_entries=config_entries,data={"gas_price_forecast":{"columbus":c}},async_add_executor_job=asyncio.to_thread)
            self.assertTrue(await module.async_unload_entry(hass,e1))
            self.assertTrue(self.path.exists())
            c.async_shutdown.assert_awaited_once()
            config_entries.async_entries.return_value=[e2]
            await module.async_remove_entry(hass,e1)
            self.assertTrue(self.path.exists())
            config_entries.async_entries.return_value=[]
            await module.async_remove_entry(hass,e2)
            self.assertFalse(self.path.exists())
            self.assertEqual(db.save("columbus","eia",legacy(),TODAY),{})
            self.assertEqual(storage.Store.return_value.async_remove.await_count,2)


if __name__=="__main__":
    unittest.main()

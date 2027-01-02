"""Real SQLite backup/repack/recovery and native maintenance-flow tests."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from threading import Event
import types
import unittest
from unittest.mock import AsyncMock, Mock, patch

root=Path(__file__).resolve().parents[1]
if "gas_price_forecast" not in sys.modules:
    pkg=types.ModuleType("gas_price_forecast")
    pkg.__path__=[str(root/"custom_components/gas_price_forecast")]
    sys.modules[pkg.__name__]=pkg

from gas_price_forecast import maintenance
from gas_price_forecast.database import HistoryDatabase

TODAY=date(2027,1,1)
DAY=TODAY.isoformat()


class RepackTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"archive"/"gas_price_forecast.db"
        self.db=HistoryDatabase(self.path)
        for entry in ("columbus","cleveland"):
            self.db.load_or_migrate(entry,"eia",None,TODAY)
            state={"history":{"regular":{DAY:3.1},"diesel":{DAY:4.3}},
                   "observed":{"regular":{DAY:3.1},"diesel":{DAY:4.3}},
                   "market":{"oil":{DAY:80.9}},"cached":{"day":DAY,"prices":{"regular":{"current":3.1}}},
                   "forecast_ledger":{"regular:2027-01-01:1":{"fuel":"regular","origin":DAY,
                       "target":"2027-01-02","horizon":"1","actual_change":None}}}
            self.db.save(entry,"eia",state,TODAY)
            report=self.db.claim_ai_update(entry,DAY,"local",0)
            self.db.complete_ai_update(entry,report,"local",{"status":"complete","events":[]})
            self.db.record_ai_trials(entry,DAY,"local","eia","market",.05,{"1":{
                "target":"2027-01-02","origin_price":3.1,"baseline_change":0.,
                "candidate_change":.10,"applied_change":0.,"weight":0.}},"regular",report)

    def copy(self,suffix):
        return Path(str(self.path)+suffix)

    def bloat(self):
        # Realistic free pages from removing a large former location, rather
        # than mocking page counts or deleting any live location's history.
        self.db.load_or_migrate("removed","eia",None,TODAY)
        with closing(sqlite3.connect(self.path)) as con, con:
            con.executemany("INSERT INTO ai_updates(entry_id,day,agent,record) VALUES(?,?,?,?)",
                (("removed",DAY,"local",json.dumps({"status":"complete","payload":"x"*65536,"i":i})) for i in range(40)))
        self.db.remove("removed",True)

    def snapshot(self,path=None):
        with closing(sqlite3.connect(path or self.path)) as con:
            tables=[r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
            return {table:sorted(con.execute('SELECT * FROM "'+table+'"').fetchall(),key=repr) for table in tables}

    def assert_no_pending(self):
        for suffix in (maintenance.BACKUP_SUFFIX,maintenance.PARTIAL_SUFFIX):
            self.assertFalse(self.copy(suffix).exists())

    def test_small_database_skips_without_making_backup(self):
        self.assertEqual(self.db.repack_estimate()["status"],"skipped")
        with patch.object(maintenance,"_make_backup") as backup:
            result=self.db.repack()
        backup.assert_not_called()
        self.assertEqual(result["status"],"skipped")
        self.assert_no_pending()

    def test_real_repack_preserves_every_row_and_reduces_size(self):
        self.bloat()
        before=self.snapshot()
        estimate=self.db.repack_estimate()
        self.assertEqual(estimate["status"],"ready")
        self.assertGreater(estimate["estimated_reclaimable_bytes"],1024*1024)
        with patch.object(maintenance,"_make_backup",wraps=maintenance._make_backup) as make,patch.object(
                maintenance,"_verify_pair",wraps=maintenance._verify_pair) as verify:
            result=self.db.repack()
        self.assertEqual(result["status"],"completed")
        self.assertGreater(result["recovered_bytes"],1024*1024)
        self.assertEqual(result["after_bytes"],self.db.size_bytes())
        self.assertEqual(self.snapshot(),before)
        self.assertEqual(result["backup_bytes"],0)
        make.assert_called_once()
        verify.assert_called_once()
        self.assert_no_pending()
        self.assertFalse(self.copy(maintenance.RETAINED_SUFFIX).exists())
        self.assertEqual(self.db.load_or_migrate("columbus","eia",None,TODAY)["observed"]["diesel"][DAY],4.3)
        with closing(sqlite3.connect(self.path)) as con:
            self.assertEqual(con.execute("PRAGMA integrity_check").fetchall(),[("ok",)])
            self.assertEqual(con.execute("PRAGMA foreign_key_check").fetchall(),[])
            self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0],6)

    def test_low_disk_space_skips_before_backup(self):
        self.bloat()
        before=self.path.stat().st_size
        with patch.object(maintenance.shutil,"disk_usage",return_value=types.SimpleNamespace(free=0)),patch.object(
                maintenance,"_make_backup") as backup:
            self.assertEqual(self.db.repack_estimate()["status"],"insufficient_space")
            self.assertEqual(self.db.repack()["status"],"insufficient_space")
        backup.assert_not_called()
        self.assertEqual(self.path.stat().st_size,before)
        self.assert_no_pending()

    def test_backup_failure_never_vacuums_live_file(self):
        self.bloat()
        before=self.snapshot()
        def bad_copy(path,partial,backup):
            partial.write_bytes(b"incomplete")
            raise OSError("private filesystem details")
        with patch.object(maintenance,"_make_backup",side_effect=bad_copy),patch.object(maintenance,"_vacuum") as vacuum:
            result=self.db.repack()
        self.assertEqual(result["status"],"failed")
        self.assertNotIn("private",str(result))
        vacuum.assert_not_called()
        self.assertEqual(self.snapshot(),before)
        self.assert_no_pending()

    def test_changed_data_fails_verification_and_is_restored(self):
        self.bloat()
        before=self.snapshot()
        def damaged_data(path):
            # Simulate a structurally valid but incorrect output from repacking.
            with closing(sqlite3.connect(path)) as con, con:
                con.execute("UPDATE prices SET observed_price=0.01 WHERE fuel='regular'")
        with patch.object(maintenance,"_vacuum",side_effect=damaged_data):
            result=self.db.repack()
        self.assertEqual(result["status"],"recovered")
        self.assertTrue(result["backup_retained"])
        retained=self.copy(maintenance.RETAINED_SUFFIX)
        self.assertTrue(retained.exists())
        self.assertEqual(self.snapshot(),before)
        self.assertEqual(self.snapshot(retained),before)
        self.assert_no_pending()
        if sys.platform.startswith("linux"):
            self.assertEqual(retained.stat().st_mode & 0o077,0)
        # A retained snapshot cannot roll back a later valid observation.
        state=self.db.load_or_migrate("columbus","eia",None,TODAY)
        state["observed"]["regular"][DAY]=3.35
        self.db.save("columbus","eia",state,TODAY)
        self.assertEqual(self.db.load_or_migrate("columbus","eia",None,TODAY)["observed"]["regular"][DAY],3.35)
        self.db.remove("cleveland",True)
        self.assertFalse(retained.exists())

    def test_physically_corrupt_repack_output_is_restored(self):
        self.bloat()
        before=self.snapshot()
        def corrupt_file(path):
            path.write_bytes(b"not a database"*1024)
        with patch.object(maintenance,"_vacuum",side_effect=corrupt_file):
            result=self.db.repack()
        self.assertEqual(result["status"],"recovered")
        self.assertEqual(self.snapshot(),before)
        self.assertEqual(self.snapshot(self.copy(maintenance.RETAINED_SUFFIX)),before)
        self.assert_no_pending()

    def test_wal_mode_backup_is_self_contained(self):
        self.bloat()
        with closing(sqlite3.connect(self.path)) as con:
            self.assertEqual(con.execute("PRAGMA journal_mode=WAL").fetchone()[0],"wal")
        before=self.snapshot()
        result=self.db.repack()
        self.assertEqual(result["status"],"completed")
        self.assertEqual(self.snapshot(),before)
        self.assert_no_pending()

    def test_cleanup_failure_preserves_verified_pending_backup(self):
        self.bloat()
        before=self.snapshot()
        original=maintenance.remove_copy
        def fail_cleanup(path):
            if path==self.copy(maintenance.BACKUP_SUFFIX):
                raise OSError("permission denied")
            original(path)
        with patch.object(maintenance,"remove_copy",side_effect=fail_cleanup):
            result=self.db.repack()
        self.assertEqual(result["status"],"cleanup_pending")
        self.assertEqual(self.snapshot(),before)
        self.assertEqual(self.snapshot(self.copy(maintenance.BACKUP_SUFFIX)),before)
        self.db.load_or_migrate("columbus","eia",None,TODAY)
        self.assert_no_pending()
        self.assertTrue(self.copy(maintenance.RETAINED_SUFFIX).exists())

    def test_interrupted_repack_retains_verified_snapshot_and_allows_writes(self):
        self.bloat()
        before=self.snapshot()
        maintenance._make_backup(self.path,self.copy(maintenance.PARTIAL_SUFFIX),self.copy(maintenance.BACKUP_SUFFIX))
        maintenance._vacuum(self.path)
        reopened=HistoryDatabase(self.path)
        reopened.load_or_migrate("columbus","eia",None,TODAY)
        self.assert_no_pending()
        self.assertEqual(self.snapshot(),before)
        self.assertEqual(self.snapshot(self.copy(maintenance.RETAINED_SUFFIX)),before)

    def test_interrupted_missing_live_file_is_restored(self):
        self.bloat()
        before=self.snapshot()
        maintenance._make_backup(self.path,self.copy(maintenance.PARTIAL_SUFFIX),self.copy(maintenance.BACKUP_SUFFIX))
        self.path.unlink()
        HistoryDatabase(self.path).load_or_migrate("columbus","eia",None,TODAY)
        self.assertEqual(self.snapshot(),before)
        self.assert_no_pending()
        self.assertTrue(self.copy(maintenance.RETAINED_SUFFIX).exists())

    def test_interrupted_corrupt_live_file_is_restored(self):
        self.bloat()
        before=self.snapshot()
        maintenance._make_backup(self.path,self.copy(maintenance.PARTIAL_SUFFIX),self.copy(maintenance.BACKUP_SUFFIX))
        self.path.write_bytes(b"destroyed header"*1024)
        HistoryDatabase(self.path).load_or_migrate("columbus","eia",None,TODAY)
        self.assertEqual(self.snapshot(),before)
        self.assert_no_pending()
        self.assertTrue(self.copy(maintenance.RETAINED_SUFFIX).exists())

    def test_interrupted_different_healthy_database_is_never_overwritten(self):
        self.bloat()
        maintenance._make_backup(self.path,self.copy(maintenance.PARTIAL_SUFFIX),self.copy(maintenance.BACKUP_SUFFIX))
        with closing(sqlite3.connect(self.path)) as con, con:
            con.execute("UPDATE prices SET observed_price=3.43 WHERE fuel='regular'")
        current=self.snapshot()
        with self.assertRaisesRegex(sqlite3.DatabaseError,"live data differs"):
            HistoryDatabase(self.path).load_or_migrate("columbus","eia",None,TODAY)
        self.assertEqual(self.snapshot(),current)
        self.assertTrue(self.copy(maintenance.BACKUP_SUFFIX).exists())

    def test_failed_recovery_keeps_pending_backup_and_blocks_writes(self):
        self.bloat()
        before=self.snapshot()
        def changed(path):
            with closing(sqlite3.connect(path)) as con, con:
                con.execute("UPDATE prices SET observed_price=0.01")
        with patch.object(maintenance,"_vacuum",side_effect=changed),patch.object(
                maintenance,"_restore",side_effect=sqlite3.OperationalError("private")):
            result=self.db.repack()
        self.assertEqual(result["status"],"recovery_required")
        self.assertEqual(self.snapshot(self.copy(maintenance.BACKUP_SUFFIX)),before)
        with self.assertRaises(sqlite3.DatabaseError):
            self.db.load_or_migrate("columbus","eia",None,TODAY)

    def test_concurrent_repack_is_rejected_and_other_location_write_waits(self):
        self.bloat()
        started,release=Event(),Event()
        vacuum=maintenance._vacuum
        def paused(path):
            started.set()
            if not release.wait(5):
                raise RuntimeError("test timed out")
            vacuum(path)
        with patch.object(maintenance,"_vacuum",side_effect=paused),ThreadPoolExecutor(max_workers=3) as workers:
            active=workers.submit(self.db.repack)
            try:
                self.assertTrue(started.wait(5))
                other=HistoryDatabase(self.path)
                self.assertEqual(other.repack()["status"],"busy")
                self.assertEqual(other.repack_estimate()["status"],"busy")
                writing=Event()
                def save():
                    writing.set()
                    return other.save("cleveland","eia",{"observed":{"regular":{DAY:3.66}}},TODAY)
                queued=workers.submit(save)
                self.assertTrue(writing.wait(5))
                self.assertFalse(queued.done())
            finally:
                release.set()
            self.assertEqual(active.result(timeout=5)["status"],"completed")
            queued.result(timeout=5)
        self.assertEqual(HistoryDatabase(self.path).load_or_migrate("cleveland","eia",None,TODAY)["observed"]["regular"][DAY],3.66)

    def test_last_location_removal_deletes_retained_copy(self):
        self.bloat()
        maintenance._make_backup(self.path,self.copy(maintenance.PARTIAL_SUFFIX),self.copy(maintenance.BACKUP_SUFFIX))
        self.db.load_or_migrate("columbus","eia",None,TODAY)
        self.assertTrue(self.copy(maintenance.RETAINED_SUFFIX).exists())
        self.db.remove("columbus",True)
        self.db.remove("cleveland",False)
        self.assertFalse(self.path.exists())
        self.assertFalse(self.copy(maintenance.RETAINED_SUFFIX).exists())


class MaintenanceFlowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # Exercise the real options-flow methods with lightweight HA stubs.
        class ConfigFlow:
            def __init_subclass__(cls,**kwargs):
                super().__init_subclass__()
        class OptionsFlow:
            def async_show_menu(self,**kwargs):
                return {"type":"menu",**kwargs}
            def async_abort(self,**kwargs):
                return {"type":"abort",**kwargs}
            def async_show_progress(self,**kwargs):
                return {"type":"progress",**kwargs}
            def async_show_progress_done(self,**kwargs):
                return {"type":"progress_done",**kwargs}
        ha=types.ModuleType("homeassistant")
        ha.config_entries=types.SimpleNamespace(ConfigFlow=ConfigFlow,OptionsFlow=OptionsFlow)
        helpers=types.ModuleType("homeassistant.helpers")
        helpers.selector=types.SimpleNamespace()
        aio=types.ModuleType("homeassistant.helpers.aiohttp_client")
        aio.async_get_clientsession=Mock()
        vol=types.ModuleType("voluptuous")
        spec=importlib.util.spec_from_file_location("gas_price_forecast.maintenance_flow_test",root/"custom_components/gas_price_forecast/config_flow.py")
        self.module=importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules,{"homeassistant":ha,"homeassistant.helpers":helpers,
                "homeassistant.helpers.aiohttp_client":aio,"voluptuous":vol}):
            spec.loader.exec_module(self.module)
        self.flow=self.module.GasOptionsFlow()
        self.flow.config_entry=types.SimpleNamespace(entry_id="one",options={"threshold":.05})
        estimate={"status":"ready","before_bytes":2*1024*1024,"estimated_reclaimable_bytes":1024*1024,
                  "required_free_bytes":8000000,"free_disk_bytes":10000000}
        result={**estimate,"status":"completed","after_bytes":1024*1024,"recovered_bytes":1024*1024,"backup_retained":False}
        self.db=types.SimpleNamespace(path=Path("/private/archive.db"),repack_estimate=Mock(return_value=estimate),repack=Mock(return_value=result))
        self.a=types.SimpleNamespace(database=self.db,data={"storage_counts":{"database_size_bytes":2*1024*1024}},async_update_listeners=Mock())
        self.b=types.SimpleNamespace(database=types.SimpleNamespace(path=self.db.path),data={"storage_counts":{"price_days":4}},async_update_listeners=Mock())
        self.flow.hass=types.SimpleNamespace(data={"gas_price_forecast":{"one":self.a,"two":self.b}},
            async_add_executor_job=asyncio.to_thread,async_create_task=asyncio.create_task)

    async def test_preview_and_no_do_not_modify_database(self):
        result=await self.flow.async_step_init()
        self.assertEqual(result["menu_options"],["settings","repack"])
        result=await self.flow.async_step_repack()
        self.assertEqual(result["menu_options"],["repack_no","repack_yes"])
        self.assertEqual(result["description_placeholders"]["estimate"],"1.00 MiB")
        self.assertEqual((await self.flow.async_step_repack_no())["reason"],"repack_cancelled")
        self.db.repack.assert_not_called()
        self.assertEqual(self.flow.config_entry.options,{"threshold":.05})

    async def test_yes_rechecks_database_and_updates_all_locations(self):
        await self.flow.async_step_repack()
        progress=await self.flow.async_step_repack_yes()
        self.assertEqual(progress["type"],"progress")
        await progress["progress_task"]
        self.assertEqual((await self.flow.async_step_repack_yes())["next_step_id"],"repack_result")
        result=await self.flow.async_step_repack_result()
        self.assertEqual(result["reason"],"repack_completed")
        self.assertEqual(result["description_placeholders"]["reclaimed"],"1.00 MiB")
        for c in (self.a,self.b):
            self.assertEqual(c.data["storage_counts"]["database_size_bytes"],1024*1024)
            self.assertEqual(c.last_repack_result["status"],"completed")
            c.async_update_listeners.assert_called_once()
        self.assertEqual(self.b.data["storage_counts"]["price_days"],4)
        self.db.repack.assert_called_once()
        self.assertEqual(self.flow.config_entry.options,{"threshold":.05})

    async def test_no_confirmation_cannot_start_repack(self):
        self.assertEqual((await self.flow.async_step_repack_yes())["reason"],"repack_cancelled")
        self.db.repack.assert_not_called()

    async def test_skip_preview_has_no_confirm_option(self):
        self.db.repack_estimate.return_value={"status":"skipped","before_bytes":65536,"estimated_reclaimable_bytes":0}
        result=await self.flow.async_step_repack()
        self.assertEqual(result["reason"],"repack_skipped")
        self.db.repack.assert_not_called()

    async def test_closing_progress_does_not_cancel_maintenance(self):
        started=asyncio.Event()
        release=asyncio.Event()
        async def executor(func):
            if func is self.db.repack:
                started.set()
                await release.wait()
            return func()
        self.flow.hass.async_add_executor_job=executor
        await self.flow.async_step_repack()
        progress=await self.flow.async_step_repack_yes()
        await started.wait()
        progress["progress_task"].cancel()
        with self.assertRaises(asyncio.CancelledError):
            await progress["progress_task"]
        release.set()
        await self.flow._repack_task
        self.assertEqual(self.a.last_repack_result["status"],"completed")
        self.db.repack.assert_called_once()

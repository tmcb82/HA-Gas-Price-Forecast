"""Tavily research windows, durable claims, migration and forecast learning."""
import asyncio
from datetime import date, datetime, timedelta, timezone
import importlib.util
import json
import pathlib
import sqlite3
import sys
import tempfile
import types
import unittest
from unittest.mock import AsyncMock, Mock, patch

root=pathlib.Path(__file__).resolve().parents[1]
if "gas_price_forecast" not in sys.modules:
    package=types.ModuleType("gas_price_forecast")
    package.__path__=[str(root/"custom_components/gas_price_forecast")]
    sys.modules[package.__name__]=package

from gas_price_forecast.ai import (EASTERN, ANALYZER, scheduled_at, next_run, current_slot,
    signals, learn_weights, overlay, daily_assistance, scheduled_research, manual_research)
from gas_price_forecast.database import HistoryDatabase, _SCHEMA, _AI_SCHEMA, _FUEL_MIGRATION, _MANUAL_AI_MIGRATION
from gas_price_forecast.const import DEFAULTS
from gas_price_forecast.news import NewsSearchError

DAY="2027-01-01"
CFG={**DEFAULTS,"state":"OH","metro":"Columbus","ai_enabled":True,"tavily_api_key":"dummy-key"}
BASE={"1":{"date":"2027-01-02","price":3.0,"change":0.0,"trend":"stable","method":"ensemble",
           "confidence":80,"confidence_reason":None,"low":2.9,"high":3.1,"direction_probabilities":{"stable":80}}}


def analysis_report(**kwargs):
    return {"status":"complete","events":[{"title":"Refinery outage","fuel_types":["gasoline"],
        "direction":"increase","strength":"high","scope":"regional","onset_days":0,"through_days":7,
        "sources":[{"url":"https://www.eia.gov/test-report","published":DAY,"publisher":"eia.gov"}],**kwargs}]}


def now(hour,minute=0,day=1):
    return datetime(2027,1,day,hour,minute,tzinfo=timezone.utc)


class AIForecastTests(unittest.TestCase):
    def test_three_eastern_windows_and_dst(self):
        self.assertEqual([t.astimezone(timezone.utc).hour for t in scheduled_at(now(12))],[11,17,22])
        self.assertEqual([t.astimezone(timezone.utc).hour for t in scheduled_at(datetime(2027,7,1,12,tzinfo=timezone.utc))],[10,16,21])
        self.assertIsNone(current_slot(now(11,29)))
        self.assertEqual(current_slot(now(11,30)),0)
        self.assertEqual(current_slot(now(17,30)),1)
        self.assertEqual(current_slot(now(22,30)),2)
        self.assertEqual(next_run(now(11,29)),now(11,30))
        self.assertEqual(next_run(now(11,30)),now(17,30))
        self.assertEqual(next_run(now(17,30)),now(22,30))
        self.assertEqual(next_run(now(22,30)),now(11,30,2))
        self.assertEqual(next_run(datetime(2027,3,13,23,tzinfo=timezone.utc)),datetime(2027,3,14,10,30,tzinfo=timezone.utc))

    def test_fuel_specific_signals_and_bounds(self):
        diesel={**analysis_report(fuel_types=["diesel"]),"day":DAY}
        self.assertEqual(signals(diesel,DAY,"diesel")["1"],.1)
        self.assertEqual(signals(diesel,DAY,"regular")["1"],0)
        gasoline={**analysis_report(),"day":DAY}
        self.assertEqual(signals(gasoline,DAY,"premium")["1"],.1)
        self.assertEqual(signals(gasoline,DAY,"diesel")["1"],0)
        self.assertEqual(signals(gasoline,DAY),{"1":.1,"3":.1,"7":.1,"14":0.0})
        self.assertEqual(signals(gasoline,"2027-01-02")["7"],0)
        self.assertEqual(signals(gasoline,"2027-01-03"),{})
        gasoline["events"]*=5
        self.assertEqual(signals(gasoline,DAY)["1"],.1)
        backwards={**analysis_report(direction="decrease",scope="global"),"day":DAY}
        self.assertEqual(signals(backwards,DAY)["1"],-.05)

    def test_learning_requires_both_halves_and_caps_weight(self):
        start=date(2026,10,1)
        good=[{"day":(start+timedelta(days=i)).isoformat(),"horizon":"1","target":(start+timedelta(days=i+1)).isoformat(),"baseline_change":0,
               "candidate_change":.1,"actual_change":.05} for i in range(24)]
        self.assertEqual(learn_weights(good[:11],.05)["1"]["weight"],0)
        self.assertEqual(learn_weights(good,.05)["1"]["weight"],.5)
        bad=[{**x,"actual_change":-.05} for x in good[12:]]
        self.assertEqual(learn_weights(good[:12]+bad,.05)["1"]["weight"],0)
        self.assertEqual(learn_weights(good[:12],.05)["1"]["weight"],.25)
        overlap=[{**r,"horizon":"14","target":(date.fromisoformat(r["day"])+timedelta(days=14)).isoformat()} for r in good]
        self.assertEqual(learn_weights(overlap,.05)["14"]["weight"],0)

    def test_shadow_and_adjusted_consistency(self):
        analysis={**analysis_report(),"day":DAY}
        shadow,trials=overlay(BASE,analysis,{},DAY,.05)
        self.assertEqual({k:v for k,v in shadow["1"].items() if k!="ai_assistance"},BASE["1"])
        self.assertEqual(trials["1"]["candidate_change"],.1)
        adjusted,trials=overlay(BASE,analysis,{"1":{"weight":.5}},DAY,.05)
        self.assertEqual(adjusted["1"]["price"],3.05)
        self.assertEqual(adjusted["1"]["change"],.05)
        self.assertEqual(adjusted["1"]["trend"],"rising")
        self.assertIsNone(adjusted["1"]["confidence"])
        self.assertEqual(adjusted["1"]["method"],"provisional")
        self.assertEqual(BASE["1"]["price"],3.0)



class AIDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=pathlib.Path(self.tmp.name)/"gas"/"gas.db"
        self.db=HistoryDatabase(self.path)
        self.db.load_or_migrate("columbus","eia",None,date.fromisoformat(DAY))

    def test_v1_migration_preserves_prices_and_cascade(self):
        path=self.path.parent/"old.db"
        with sqlite3.connect(path) as con:
            con.executescript(_SCHEMA)
            con.execute("PRAGMA user_version=1")
            con.execute("INSERT INTO locations VALUES('entry',NULL)")
            con.execute("INSERT INTO prices VALUES('entry',?,3.1,3.1)",(DAY,))
        old=HistoryDatabase(path)
        self.assertEqual(old.load_or_migrate("entry","eia",None,date.fromisoformat(DAY))["history"]["regular"][DAY],3.1)
        claim=old.claim_ai_update("entry",DAY,ANALYZER,0)
        self.assertIsNotNone(claim)
        old.complete_ai_update("entry",claim,ANALYZER,analysis_report())
        self.assertEqual(old.latest_ai("entry",DAY)["status"],"complete")
        old.load_or_migrate("other","eia",None,date.fromisoformat(DAY))
        old.remove("entry",True)
        with sqlite3.connect(path) as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM ai_updates").fetchone()[0],0)
        old.remove("other",False)
        self.assertFalse(path.exists())

    def test_v2_migration_preserves_regular_ai_trial_and_separates_new_fuels(self):
        path=self.path.parent/"v2.db"
        with sqlite3.connect(path) as con:
            con.executescript(_SCHEMA)
            con.executescript(_AI_SCHEMA)
            con.execute("PRAGMA user_version=2")
            con.execute("INSERT INTO locations VALUES('entry',NULL)")
            con.execute("INSERT INTO prices VALUES('entry',?,3.1,3.1)",(DAY,))
            con.execute("INSERT INTO ai_trials VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("entry",DAY,"1","legacy-agent","eia","market",.05,"2027-01-02",3.1,0,.1,0,0,None))
        db=HistoryDatabase(path)
        state=db.load_or_migrate("entry","eia",None,date.fromisoformat(DAY))
        self.assertEqual(state["observed"]["regular"][DAY],3.1)
        trial={"1":{"target":"2027-01-02","origin_price":4.0,"baseline_change":0,
                    "candidate_change":.1,"applied_change":0,"weight":0}}
        db.record_ai_trials("entry",DAY,ANALYZER,"eia","market",.05,trial,"diesel")
        self.assertEqual(db.ai_feedback("entry","2027-01-02",{"2027-01-02":4.2},ANALYZER,"eia","market",.05,"diesel")[0]["actual_change"],.2)
        self.assertEqual(db.ai_feedback("entry","2027-01-02",{"2027-01-02":3.05},"legacy-agent","eia","market",.05)[0]["actual_change"],-.05)
        self.assertEqual(db.ai_feedback("entry","2027-01-02",{},ANALYZER,"eia","market",.05),[])
        with sqlite3.connect(path) as con:
            self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0],6)
            self.assertEqual(con.execute("SELECT fuel,actual_change FROM ai_trials ORDER BY fuel").fetchall(),[("diesel",.2),("regular",-.05)])

    def test_v3_and_v4_report_migration_preserves_order_and_success(self):
        for version in (3,4):
            path=self.path.parent/f"v{version}.db"
            saved={"status":"complete","checked_at":"2027-01-01T11:30:01+00:00"}
            failed={"status":"failed","error":"previous error"}
            with sqlite3.connect(path) as con:
                con.executescript(_SCHEMA)
                con.executescript(_AI_SCHEMA)
                con.executescript(_FUEL_MIGRATION)
                con.execute("INSERT INTO locations VALUES('entry',NULL)")
                con.execute("INSERT INTO ai_daily VALUES(?,?,?,?)",("entry",DAY,"legacy",json.dumps(saved)))
                if version==4:
                    con.executescript(_MANUAL_AI_MIGRATION)
                    con.execute("INSERT INTO ai_manual(entry_id,day,agent,record) VALUES(?,?,?,?)",
                        ("entry",DAY,"legacy-manual",json.dumps(failed)))
            db=HistoryDatabase(path)
            self.assertEqual(db.load_or_migrate("entry","eia",None,date.fromisoformat(DAY))["last_successful_ai_update"],saved["checked_at"])
            self.assertEqual(db.latest_ai("entry",DAY)["status"],"failed" if version==4 else "complete")
            self.assertIsNone(db.latest_ai("entry",DAY)["slot"])
            self.assertIsNotNone(db.claim_ai_update("entry",DAY,ANALYZER,0))
            self.assertEqual(db.latest_ai("entry",DAY)["status"],"started")
            with sqlite3.connect(path) as con:
                self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0],6)
                self.assertEqual(con.execute("SELECT COUNT(*) FROM ai_updates").fetchone()[0],3 if version==4 else 2)

    def test_restart_keeps_windows_and_manual_attempts_and_success(self):
        first=self.db.claim_ai_update("columbus",DAY,ANALYZER,0)
        self.db.complete_ai_update("columbus",first,ANALYZER,{"status":"complete","checked_at":"2027-01-01T11:30:00+00:00"})
        other=HistoryDatabase(self.path)
        self.assertIsNone(other.claim_ai_update("columbus",DAY,ANALYZER,0))
        second=other.claim_ai_update("columbus",DAY,ANALYZER,1)
        other.complete_ai_update("columbus",second,ANALYZER,{"status":"failed"})
        self.assertIsNotNone(other.claim_ai_update("columbus",DAY,ANALYZER,None,"manual"))
        self.assertIsNotNone(other.claim_ai_update("columbus",DAY,ANALYZER,None,"manual"))
        self.assertEqual(other.latest_ai("columbus",DAY)["status"],"started")
        self.assertIsNotNone(other.claim_ai_update("columbus",DAY,ANALYZER,2))
        self.assertEqual(other.load_or_migrate("columbus","eia",None,date.fromisoformat(DAY))["last_successful_ai_update"],"2027-01-01T11:30:00+00:00")
        self.assertIsNone(other.load_or_migrate("cleveland","eia",None,date.fromisoformat(DAY))["last_successful_ai_update"])
        with self.assertRaises(ValueError):
            other.claim_ai_update("columbus",DAY,ANALYZER,3)

    def test_first_learning_trial_stays_immutable_across_windows(self):
        _,trial=overlay(BASE,{**analysis_report(),"day":DAY},{},DAY,.05)
        self.db.record_ai_trials("columbus",DAY,ANALYZER,"eia","market",.05,trial)
        trial["1"]["baseline_change"]=.9
        other=HistoryDatabase(self.path)
        other.record_ai_trials("columbus",DAY,ANALYZER,"eia","market",.05,trial)
        self.assertEqual(other.ai_feedback("columbus","2027-01-03",{"2027-01-03":3.2},ANALYZER,"eia","market",.05),[])
        result=other.ai_feedback("columbus","2027-01-03",{"2027-01-02":3.05},ANALYZER,"eia","market",.05)
        self.assertEqual(result[0]["baseline_change"],0)
        self.assertEqual(result[0]["actual_change"],.05)


class WindowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=pathlib.Path(self.tmp.name)/"gas"/"gas.db"
        self.db=HistoryDatabase(self.path)
        self.db.load_or_migrate("columbus","eia",None,date.fromisoformat(DAY))
        self.hass=types.SimpleNamespace(async_add_executor_job=asyncio.to_thread)

    async def call(self,at,cfg=CFG,fuel="regular",db=None):
        return await daily_assistance(self.hass,db or self.db,"columbus",cfg,BASE,{DAY:3.0},DAY,"market",at,fuel)

    async def test_three_windows_shared_by_four_fuels_and_restart(self):
        with patch("gas_price_forecast.ai.research",new=AsyncMock(return_value=analysis_report(fuel_types=["gasoline","diesel"]))) as ask:
            self.assertEqual((await self.call(now(11,29)))[1]["status"],"waiting_for_analysis")
            ask.assert_not_awaited()
            for slot,at in enumerate((now(11,30),now(17,30),now(22,30))):
                for fuel in ("regular","midgrade","premium","diesel"):
                    _,info=await self.call(at,fuel=fuel)
                    self.assertEqual(info["status"],"comparison_only")
                    self.assertEqual(info["analysis"]["slot"],slot)
                await self.call(at+timedelta(minutes=10),db=HistoryDatabase(self.path))
                self.assertEqual(ask.await_count,slot+1)
            with sqlite3.connect(self.path) as con:
                self.assertEqual(con.execute("SELECT slot FROM ai_updates ORDER BY slot").fetchall(),[(0,),(1,),(2,)])
                self.assertEqual(con.execute("SELECT COUNT(*) FROM ai_trials").fetchone()[0],4)

    async def test_irrelevant_or_expired_report_does_not_consume_learning_slot(self):
        cfg={**CFG,"fuels":["regular","diesel"]}
        morning=analysis_report(fuel_types=["gasoline"])
        later=analysis_report(fuel_types=["diesel"])
        with patch("gas_price_forecast.ai.research",new=AsyncMock(side_effect=[morning,later])) as ask:
            await self.call(now(12),cfg,"diesel")
            with sqlite3.connect(self.path) as con:
                self.assertEqual(con.execute("SELECT COUNT(*) FROM ai_trials").fetchone()[0],0)
            await self.call(now(18),cfg,"diesel")
            with sqlite3.connect(self.path) as con:
                self.assertEqual(con.execute("SELECT fuel,candidate_change FROM ai_trials").fetchall(),[("diesel",.1)])
            self.assertEqual(ask.await_count,2)

    async def test_missed_windows_only_latest_is_claimed(self):
        with patch("gas_price_forecast.ai.research",new=AsyncMock(return_value={"status":"no_evidence","events":[]})) as ask:
            for _ in range(3):
                _,info=await self.call(now(23))
                self.assertEqual(info["analysis"]["slot"],2)
            ask.assert_awaited_once()
            with sqlite3.connect(self.path) as con:
                self.assertEqual(con.execute("SELECT slot FROM ai_updates").fetchall(),[(2,)])

    async def test_manual_fulfills_elapsed_slot_but_does_not_cancel_later_windows(self):
        with patch("gas_price_forecast.ai.research",new=AsyncMock(return_value=analysis_report())) as ask:
            before=await manual_research(self.hass,self.db,"columbus",CFG,now(10))
            self.assertIsNone(before["slot"])
            first=await manual_research(self.hass,self.db,"columbus",CFG,now(12))
            self.assertEqual(first["slot"],0)
            extra=await manual_research(self.hass,self.db,"columbus",CFG,now(13))
            self.assertIsNone(extra["slot"])
            await self.call(now(13))
            self.assertEqual(ask.await_count,3)
            await self.call(now(18))
            await self.call(now(23))
            self.assertEqual(ask.await_count,5)

    async def test_failure_falls_back_and_next_window_recovers(self):
        with patch("gas_price_forecast.ai.research",new=AsyncMock(side_effect=NewsSearchError("Tavily API quota exceeded"))) as ask:
            for _ in range(2):
                forecast,info=await self.call(now(12))
                self.assertEqual(forecast,BASE)
                self.assertEqual(info["status"],"analysis_failed")
                self.assertIn("quota exceeded",info["analysis"]["error_detail"])
            ask.assert_awaited_once()
            ask.side_effect=None
            ask.return_value=analysis_report()
            self.assertEqual((await self.call(now(18)))[1]["status"],"comparison_only")
            self.assertEqual(ask.await_count,2)

    async def test_missing_key_and_disabled_never_request_or_claim(self):
        with patch("gas_price_forecast.ai.research",new=AsyncMock()) as ask:
            for cfg,status in (({**CFG,"ai_enabled":False},"disabled"),({**CFG,"tavily_api_key":""},"news_search_not_configured")):
                forecast,info=await self.call(now(12),cfg)
                self.assertEqual(forecast,BASE)
                self.assertEqual(info["status"],status)
                self.assertEqual((await manual_research(self.hass,self.db,"columbus",cfg,now(12)))["status"],status)
            self.assertIsNone(self.db.latest_ai("columbus",DAY))
            ask.assert_not_awaited()

    async def test_legacy_report_and_weights_not_reused(self):
        old=self.db.claim_ai_update("columbus",DAY,"old-agent",None,"manual")
        self.db.complete_ai_update("columbus",old,"old-agent",analysis_report())
        with patch("gas_price_forecast.ai.research",new=AsyncMock(return_value=analysis_report())) as ask:
            self.assertEqual((await self.call(now(10)))[1]["status"],"waiting_for_tavily_analysis")
            ask.assert_not_awaited()
            self.assertEqual((await self.call(now(12)))[1]["status"],"comparison_only")
            ask.assert_awaited_once()

    async def test_mature_local_weights_apply_but_legacy_weights_do_not(self):
        start=date(2026,11,1)
        observations={}
        for i in range(24):
            day=(start+timedelta(days=i)).isoformat()
            target=(start+timedelta(days=i+1)).isoformat()
            trial={"1":{"target":target,"origin_price":3.0,"baseline_change":0.0,
                        "candidate_change":.1,"applied_change":0.0,"weight":0.0}}
            self.db.record_ai_trials("columbus",day,"legacy-agent","eia","market",.05,trial)
            observations[target]=3.05
        # The old pipeline's calibrated weights must not leak into the new one.
        self.db.ai_feedback("columbus",DAY,observations,"legacy-agent","eia","market",.05)
        with patch("gas_price_forecast.ai.research",new=AsyncMock(return_value=analysis_report())):
            forecast,info=await self.call(now(12))
            self.assertEqual(info["status"],"comparison_only")
            self.assertEqual(forecast["1"]["ai_assistance"]["weight"],0)
            # Historical local-rule pairs, if later accumulated, can apply.
            with sqlite3.connect(self.path) as con:
                con.execute("UPDATE ai_trials SET agent=? WHERE agent='legacy-agent'",(ANALYZER,))
            forecast,info=await self.call(now(18))
            self.assertEqual(info["status"],"applied")
            self.assertEqual(forecast["1"]["price"],3.05)
            self.assertIsNone(forecast["1"]["confidence"])

    async def test_scheduled_research_independent_of_retail_data(self):
        with patch("gas_price_forecast.ai.research",new=AsyncMock(return_value={"status":"no_evidence","events":[]})) as ask:
            report=await scheduled_research(self.hass,self.db,"columbus",CFG,now(12))
            self.assertEqual(report["slot"],0)
            self.assertEqual(report["status"],"no_evidence")
            await self.call(now(12))
            ask.assert_awaited_once()


class AIButtonTests(unittest.IsolatedAsyncioTestCase):
    async def test_diagnostic_button_setup_and_press(self):
        class GasEntity:
            def __init__(self,coordinator,key,name,icon):
                self.coordinator=coordinator
                self.key=key
                self.name=name
        class ButtonEntity:
            pass
        button_module=types.ModuleType("homeassistant.components.button")
        button_module.ButtonEntity=ButtonEntity
        entity_module=types.ModuleType("homeassistant.helpers.entity")
        entity_module.EntityCategory=types.SimpleNamespace(DIAGNOSTIC="diagnostic")
        base=types.ModuleType("gas_price_forecast.entity")
        base.GasEntity=GasEntity
        with patch.dict(sys.modules,{"homeassistant.components.button":button_module,
                                   "homeassistant.helpers.entity":entity_module,
                                   "gas_price_forecast.entity":base}):
            spec=importlib.util.spec_from_file_location("gas_price_forecast.button_test",root/"custom_components/gas_price_forecast/button.py")
            module=importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            c=types.SimpleNamespace(config={"forecast":True},ai_request_available=True,async_request_ai=AsyncMock())
            hass=types.SimpleNamespace(data={"gas_price_forecast":{"entry":c}})
            add=Mock()
            await module.async_setup_entry(hass,types.SimpleNamespace(entry_id="entry"),add)
            eia,ai=add.call_args.args[0]
            self.assertEqual(eia.key,"eia_test")
            self.assertEqual(ai.key,"ai_request")
            self.assertEqual(ai.name,"Request AI-Assisted Update")
            self.assertEqual(ai._attr_entity_category,"diagnostic")
            self.assertTrue(ai.available)
            await ai.async_press()
            c.async_request_ai.assert_awaited_once()
            c.ai_request_available=False
            self.assertFalse(ai.available)

    async def test_scheduled_callback_runs_research_before_market_refresh(self):
        base=types.ModuleType("homeassistant.helpers.update_coordinator")
        base.DataUpdateCoordinator=object
        base.UpdateFailed=RuntimeError
        http=types.ModuleType("homeassistant.helpers.aiohttp_client")
        http.async_get_clientsession=Mock()
        storage=types.ModuleType("homeassistant.helpers.storage")
        storage.Store=Mock()
        with patch.dict(sys.modules,{"homeassistant.helpers.update_coordinator":base,
                "homeassistant.helpers.aiohttp_client":http,"homeassistant.helpers.storage":storage}):
            spec=importlib.util.spec_from_file_location("gas_price_forecast.window_coordinator_test",root/"custom_components/gas_price_forecast/coordinator.py")
            module=importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            c=module.GasCoordinator.__new__(module.GasCoordinator)
            c._ai_lock=asyncio.Lock()
            c._ai_stopping=False
            c.start_ai_schedule=Mock()
            c.entry=types.SimpleNamespace(entry_id="columbus")
            c.config=CFG
            c.hass=Mock()
            c.database=Mock()
            c.last_successful_ai_update=None
            c.async_request_refresh=AsyncMock(side_effect=RuntimeError("retail unavailable"))
            with patch.object(module,"scheduled_research",new=AsyncMock(return_value={
                    "status":"no_evidence","checked_at":"2027-01-01T11:30:00+00:00"})) as ask:
                with self.assertRaisesRegex(RuntimeError,"retail unavailable"):
                    await c._async_ai_scheduled(now(11,30))
                ask.assert_awaited_once()
                c.start_ai_schedule.assert_called_once()
                self.assertEqual(c.last_successful_ai_update,"2027-01-01T11:30:00+00:00")
                self.assertIsNone(c._scheduled_ai_task)

    async def test_coordinator_blocks_concurrent_and_disabled_requests_and_refreshes(self):
        base=types.ModuleType("homeassistant.helpers.update_coordinator")
        base.DataUpdateCoordinator=object
        base.UpdateFailed=RuntimeError
        http=types.ModuleType("homeassistant.helpers.aiohttp_client")
        http.async_get_clientsession=Mock()
        storage=types.ModuleType("homeassistant.helpers.storage")
        storage.Store=Mock()
        errors=types.ModuleType("homeassistant.exceptions")
        errors.HomeAssistantError=RuntimeError
        with patch.dict(sys.modules,{"homeassistant.helpers.update_coordinator":base,
                                   "homeassistant.helpers.aiohttp_client":http,
                                   "homeassistant.helpers.storage":storage,"homeassistant.exceptions":errors}):
            spec=importlib.util.spec_from_file_location("gas_price_forecast.ai_coordinator_test",root/"custom_components/gas_price_forecast/coordinator.py")
            module=importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            c=module.GasCoordinator.__new__(module.GasCoordinator)
            c.config={**CFG}
            c._ai_lock=asyncio.Lock()
            c._manual_ai_task=None
            c._ai_stopping=False
            c.entry=types.SimpleNamespace(entry_id="columbus")
            c.database=Mock()
            c.hass=types.SimpleNamespace(async_create_task=asyncio.create_task)
            c.async_refresh=AsyncMock()
            c.last_successful_ai_update=None
            started=asyncio.Event()
            finish=asyncio.Event()
            async def fake_research(*args):
                started.set()
                await finish.wait()
                return {"status":"complete","checked_at":"2027-01-01T18:00:00+00:00"}
            with patch.object(module,"manual_research",new=AsyncMock(side_effect=fake_research)) as ask:
                c.config["ai_enabled"]=False
                with self.assertRaisesRegex(RuntimeError,"disabled"):
                    await c.async_request_ai()
                c.config["ai_enabled"]=True
                async with c._ai_lock:
                    with self.assertRaisesRegex(RuntimeError,"already in progress"):
                        await c.async_request_ai()
                request=asyncio.create_task(c.async_request_ai())
                await started.wait()
                with self.assertRaisesRegex(RuntimeError,"already in progress"):
                    await c.async_request_ai()
                finish.set()
                await request
                self.assertIsNone(c._manual_ai_task)
                self.assertEqual(c.last_successful_ai_update,"2027-01-01T18:00:00+00:00")
                ask.assert_awaited_once()
                c.async_refresh.assert_awaited_once()
            with patch.object(module,"manual_research",new=AsyncMock(return_value={"status":"failed","error":"Invalid AI report"})):
                with self.assertRaisesRegex(RuntimeError,"Invalid AI report"):
                    await c.async_request_ai()
                self.assertEqual(c.last_successful_ai_update,"2027-01-01T18:00:00+00:00")
                self.assertEqual(c.async_refresh.await_count,2)


if __name__=="__main__":
    unittest.main()

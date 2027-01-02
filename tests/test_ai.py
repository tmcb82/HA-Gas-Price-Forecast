"""AI news research, timing, evidence limits, learning and SQLite integration."""
import asyncio
from datetime import date, datetime, timedelta, timezone
import json
import importlib.util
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

from gas_price_forecast.ai import (EASTERN, scheduled_at, next_run, parse_research,
    signals, learn_weights, overlay, daily_assistance, discover_agents, research, AIReportFormatError, manual_research)
from gas_price_forecast.database import HistoryDatabase, _SCHEMA, _AI_SCHEMA
from gas_price_forecast.const import DEFAULTS

DAY="2027-01-01"
AGENT="ai_task.openai"
CFG={**DEFAULTS,"state":"OH","metro":"Columbus","ai_enabled":True,"ai_agent":AGENT,"ai_search_method":"agent_search"}
BASE={"1":{"date":"2027-01-02","price":3.0,"change":0.0,"trend":"stable","method":"ensemble",
           "confidence":80,"confidence_reason":None,"low":2.9,"high":3.1,"direction_probabilities":{"stable":80}}}


def report(**kwargs):
    return {"search_performed":True,"summary":"Test event","events":[{
        "title":"Refinery outage","direction":"increase","strength":"high","scope":"regional",
        "onset_days":0,"through_days":7,
        "sources":[{"url":"https://www.eia.gov/test-report","published":DAY}],**kwargs}]}


class AIForecastTests(unittest.TestCase):
    def test_eastern_schedule_winter_summer_and_missed_time(self):
        winter=datetime(2027,1,1,12,tzinfo=timezone.utc)
        summer=datetime(2027,7,1,12,tzinfo=timezone.utc)
        self.assertEqual(next_run(winter,"12:30:00"),datetime(2027,1,1,17,30,tzinfo=timezone.utc))
        self.assertEqual(next_run(summer,"12:30:00"),datetime(2027,7,1,16,30,tzinfo=timezone.utc))
        self.assertEqual(next_run(datetime(2027,1,1,18,tzinfo=timezone.utc),"12:30:00"),datetime(2027,1,2,17,30,tzinfo=timezone.utc))
        self.assertEqual(scheduled_at(winter,"09:15").hour,9)
        # Noon Eastern remains noon across the spring daylight saving change.
        self.assertEqual(next_run(datetime(2027,3,13,20,tzinfo=timezone.utc),"12:30:00"),datetime(2027,3,14,16,30,tzinfo=timezone.utc))

    def test_fuel_specific_signals_and_legacy_reports(self):
        diesel={**parse_research(report(fuel_types=["diesel"]),DAY),"day":DAY}
        self.assertEqual(signals(diesel,DAY,"diesel")["1"],.1)
        self.assertEqual(signals(diesel,DAY,"regular")["1"],0)
        gasoline={**parse_research(report(fuel_types=["gasoline"]),DAY),"day":DAY}
        self.assertEqual(signals(gasoline,DAY,"premium")["1"],.1)
        self.assertEqual(signals(gasoline,DAY,"diesel")["1"],0)
        legacy={**parse_research(report(),DAY),"day":DAY}
        self.assertEqual(signals(legacy,DAY,"midgrade")["1"],0)

    def test_url_variants_cannot_amplify_a_report(self):
        original=report()
        original["events"].append({**original["events"][0],"title":"Duplicate outage",
            "sources":[{"url":"https://www.eia.gov/test-report?tracking=1#ref","published":DAY}]})
        self.assertEqual(len(parse_research(original,DAY)["events"]),1)
        for url in ("https://www.eia.gov/\narticle","https://www.eia.gov/ article","https://www.eia.gov/\\article"):
            self.assertEqual(parse_research(report(sources=[{"url":url,"published":DAY}]),DAY)["events"],[])

    def test_structured_response_limits_and_alias_deduplication(self):
        huge=report(title="x"*2049)
        self.assertEqual(parse_research(huge,DAY)["status"],"no_evidence")
        self.assertEqual(parse_research(report(fuel_types=["gasoline"]*10000),DAY)["events"],[])
        self.assertEqual(parse_research(report(title="Outage\x00"),DAY)["events"],[])
        self.assertEqual(parse_research(report(sources=[{"url":"https://@eia.gov/article","published":DAY}]),DAY)["events"],[])
        original=report()
        original["events"].append({**original["events"][0],"title":"Duplicate via alias",
            "sources":[{"url":"https://eia.gov/test-report","published":DAY}]})
        self.assertEqual(len(parse_research(original,DAY)["events"]),1)

    def test_source_screening_dates_domains_duplicates_and_search(self):
        valid=parse_research(json.dumps(report()),DAY)
        self.assertEqual(valid["status"],"complete")
        self.assertEqual(valid["events"][0]["sources"][0]["publisher"],"eia.gov")
        for url,published in (("https://eia.gov.evil.example/x",DAY),("http://eia.gov/x",DAY),
                              ("https://eia.gov@evil.example/x",DAY),("https://eia.gov/x","2027-01-02"),
                              ("https://eia.gov/x","2026-12-26"),("https://eia.gov:8080/x",DAY),
                              ("https://localhost/x",DAY)):
            bad=report(sources=[{"url":url,"published":published}])
            self.assertEqual(parse_research(bad,DAY)["status"],"no_evidence")
        single=report(sources=[{"url":"https://reuters.com/article","published":DAY}])
        self.assertEqual(parse_research(single,DAY)["events"],[])
        single["events"][0]["sources"].append({"url":"https://apnews.com/article","published":DAY})
        self.assertEqual(len(parse_research(single,DAY)["events"]),1)
        single["events"].append(dict(single["events"][0]))
        self.assertEqual(len(parse_research(single,DAY)["events"]),1)
        with self.assertRaises(ValueError):
            parse_research({"search_performed":False,"events":[]},DAY)

    def test_parse_valid_report_with_provider_wrappers(self):
        expected=parse_research(report(title='A "quoted" outage {update}'),DAY)
        encoded=json.dumps(report(title='A "quoted" outage {update}'))
        for text in (encoded,"\ufeff"+encoded,"```JSON\n"+encoded+"\n```",
                     "Here is the report:\n```json\n"+encoded+"\n```\nSources checked.",
                     "Research complete.\n"+encoded+"\nEnd of report."):
            with self.subTest(text=text[:40]):
                self.assertEqual(parse_research(text,DAY),expected)
        unsafe=report(sources=[{"url":"https://eia.gov.evil.example/article","published":DAY}])
        self.assertEqual(parse_research("Here is the report:\n"+json.dumps(unsafe),DAY)["status"],"no_evidence")

    def test_reject_incomplete_or_ambiguous_json_and_missing_live_search(self):
        encoded=json.dumps(report())
        for raw in (None, [], "", "Search unavailable", "Here is the report: "+encoded[:-1],
                    encoded+"\n"+encoded, encoded+"\n{", '{"events":'+encoded,
                    "["+encoded+"]", "[ "+encoded+" ] trailing prose",
                    'x'*24001, '{"search_performed":true,"events":['+'['*1200):
            with self.subTest(raw=str(raw)[:60]):
                with self.assertRaises(AIReportFormatError):
                    parse_research(raw,DAY)
        for raw in ({"search_performed":False,"events":[]},{"search_performed":"true","events":[]},
                    {"events":[]}):
            with self.assertRaisesRegex(AIReportFormatError,"live web search"):
                parse_research("Report: "+json.dumps(raw),DAY)

    def test_conversation_text_report_and_legacy_json_have_same_validated_result(self):
        value=report(fuel_types=["gasoline","diesel"])
        text="SEARCH|YES\nEVENT|gasoline,diesel|increase|high|regional|0|7|Refinery outage\nSOURCE|2027-01-01|https://www.eia.gov/test-report\nEND"
        expected=parse_research(value,DAY)
        for raw in (text,"\ufeff"+text,"Here is the result:\n```text\n"+text+"\n```\nDone."):
            self.assertEqual(parse_research(raw,DAY),expected)
        self.assertEqual(parse_research("SEARCH|YES\nEND",DAY)["status"],"no_evidence")
        with self.assertRaisesRegex(AIReportFormatError,"live web search"):
            parse_research("SEARCH|NO\nEND",DAY)
        self.assertEqual(parse_research(text.replace("www.eia.gov","eia.gov.evil.example"),DAY)["status"],"no_evidence")
        self.assertEqual(parse_research(text.replace("2027-01-01","2026-12-20"),DAY)["status"],"no_evidence")

    def test_text_report_rejects_incomplete_ambiguous_and_unexpected_records(self):
        header="SEARCH|YES\n"
        event="EVENT|gasoline|increase|high|regional|0|7|Refinery outage\n"
        source="SOURCE|2027-01-01|https://www.eia.gov/test-report\n"
        for raw in (header,header+event+source,header+event+"END",
                    header+source+"END",header+event+source+"unexpected line\nEND",
                    header+event.replace("|0|7|","|0|99|")+source+"END",
                    header+"END\n"+header+"END",header+"END\n"+event+source,
                    event+source+header+"END",header+event+source+"END\nEND"):
            with self.subTest(raw=raw):
                with self.assertRaises(AIReportFormatError):
                    parse_research(raw,DAY)

    def test_known_json_envelopes_and_specific_shape_errors(self):
        value=report()
        expected=parse_research(value,DAY)
        for raw in ({"report":value},{"market_news":json.dumps(value)},json.dumps(json.dumps(value)),
                    {"data":{"result":value}}):
            self.assertEqual(parse_research(raw,DAY),expected)
        for raw,message in (({"summary":"news"},"required search_performed and events"),
                            ({"search_performed":True},"missing the events"),
                            ({"search_performed":True,"events":{}},"was not a list"),
                            ({"report":value,"result":value},"required search_performed and events")):
            with self.assertRaisesRegex(AIReportFormatError,message):
                parse_research(raw,DAY)

    def test_signals_bounded_by_horizon_age_and_scope(self):
        data={**parse_research(report(),DAY),"day":DAY}
        self.assertEqual(signals(data,DAY),{"1":.1,"3":.1,"7":.1,"14":0.0})
        self.assertEqual(signals(data,"2027-01-02")["7"],0)
        self.assertEqual(signals(data,"2027-01-03"),{})
        data["events"]*=5
        self.assertEqual(signals(data,DAY)["1"],.1)
        backwards={**parse_research(report(direction="decrease",scope="global"),DAY),"day":DAY}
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
        analysis={**parse_research(report(),DAY),"day":DAY}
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


class AIDiscoveryTests(unittest.TestCase):
    def test_only_supported_search_agents_without_control(self):
        helper=types.ModuleType("homeassistant.helpers")
        registry=Mock()
        helper.entity_registry=types.SimpleNamespace(async_get=lambda hass:registry)
        def item(entity,provider,sub):
            return types.SimpleNamespace(entity_id=entity,platform=provider,disabled_by=None,config_entry_id=entity,
                                         config_subentry_id=sub,name=None,original_name=entity)
        entries=[item("ai_task.openai","openai_conversation","a"),item("conversation.gemini","google_generative_ai_conversation","b"),
                 item("conversation.control","anthropic","c"),item("ai_task.nosearch","anthropic","d"),
                 item("ai_task.other","ollama","e"),item("ai_task.image","openai_conversation","f"),
                 item("ai_task.tools","anthropic","g"),item("ai_task.badfeature","anthropic","h")]
        registry.entities={e.entity_id:e for e in entries}
        configs={}
        for e,data in zip(entries,[{"web_search":True},{"enable_google_search_tool":True},
            {"web_search":True,"llm_hass_api":["assist"]},{"web_search":False},{"web_search":True},{"web_search":True},{"web_search":True,"llm_hass_api":["assist"]},{"web_search":True}]):
            configs[e.entity_id]=types.SimpleNamespace(domain=e.platform,data={},options={},subentries={e.config_subentry_id:types.SimpleNamespace(data=data)})
        hass=types.SimpleNamespace(config_entries=types.SimpleNamespace(async_get_entry=configs.get),
            states=types.SimpleNamespace(get=lambda e:types.SimpleNamespace(state="unknown",attributes={"supported_features":4 if e.endswith("image") else "invalid" if e.endswith("badfeature") else 1})),
            services=types.SimpleNamespace(has_service=lambda *a:True))
        with patch.dict(sys.modules,{"homeassistant.helpers":helper}):
            self.assertEqual(set(discover_agents(hass,method="agent_search")),{"ai_task.openai","conversation.gemini"})
            self.assertEqual(set(discover_agents(hass)),{"ai_task.nosearch"})
            self.assertEqual(set(discover_agents(hass,method="any")),{"ai_task.openai","conversation.gemini","ai_task.nosearch"})
            configs["ai_task.nosearch"].options={"code_execution":True}
            self.assertEqual(discover_agents(hass),{})
            configs["ai_task.nosearch"].options={}
            configs["conversation.gemini"].subentries["b"].data["enable_google_search_tool"]=False
            self.assertEqual(set(discover_agents(hass)),{"conversation.gemini","ai_task.nosearch"})
            configs["conversation.gemini"].subentries["b"].data["enable_google_search_tool"]=True
            self.assertEqual(set(discover_agents(hass,"conversation.gemini",method="agent_search")),{"conversation.gemini"})
            self.assertEqual(discover_agents(hass,"conversation.missing"),{})
            # A read-only-looking subentry must not override parent tool permissions.
            configs["ai_task.openai"].options={"llm_hass_api":["assist"]}
            self.assertEqual(set(discover_agents(hass,method="agent_search")),{"conversation.gemini"})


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
        self.assertTrue(old.claim_ai("entry",DAY,AGENT))
        old.complete_ai("entry",DAY,AGENT,parse_research(report(),DAY))
        self.assertEqual(old.latest_ai("entry",DAY)["status"],"complete")
        old.load_or_migrate("other","eia",None,date.fromisoformat(DAY))
        old.remove("entry",True)
        with sqlite3.connect(path) as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM ai_daily").fetchone()[0],0)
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
                ("entry",DAY,"1",AGENT,"eia","market",.05,"2027-01-02",3.1,0,.1,0,0,None))
        db=HistoryDatabase(path)
        state=db.load_or_migrate("entry","eia",None,date.fromisoformat(DAY))
        self.assertEqual(state["observed"]["regular"][DAY],3.1)
        trial={"1":{"target":"2027-01-02","origin_price":4.0,"baseline_change":0,
                    "candidate_change":.1,"applied_change":0,"weight":0}}
        db.record_ai_trials("entry",DAY,AGENT,"eia","market",.05,trial,"diesel")
        self.assertEqual(db.ai_feedback("entry","2027-01-02",{"2027-01-02":4.2},AGENT,"eia","market",.05,"diesel")[0]["actual_change"],.2)
        self.assertEqual(db.ai_feedback("entry","2027-01-02",{},AGENT,"eia","market",.05),[])
        self.assertEqual(db.ai_feedback("entry","2027-01-02",{"2027-01-02":3.05},AGENT,"eia","market",.05)[0]["actual_change"],-.05)
        with sqlite3.connect(path) as con:
            self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0],4)
            self.assertEqual(con.execute("SELECT fuel,actual_change FROM ai_trials ORDER BY fuel").fetchall(),[("diesel",.2),("regular",-.05)])

    def test_last_successful_ai_update_survives_failure_and_restart(self):
        self.assertIsNone(self.db.load_or_migrate("columbus","eia",None,date.fromisoformat(DAY))["last_successful_ai_update"])
        days=("2026-12-27","2026-12-28","2026-12-29","2026-12-30",DAY)
        results=(
            {"status":"complete","checked_at":"2026-12-27T17:30:00+00:00"},
            {"status":"no_evidence","checked_at":"2026-12-28T12:30:00-05:00"},
            {"status":"failed","checked_at":"2026-12-29T17:30:00+00:00"},
            {"status":"complete","checked_at":"invalid"},
            {"status":"started"},
        )
        for day,result in zip(days,results):
            self.assertTrue(self.db.claim_ai("columbus",day,AGENT))
            self.db.complete_ai("columbus",day,AGENT,result)
        reopened=HistoryDatabase(self.path)
        saved=reopened.load_or_migrate("columbus","fred",None,date.fromisoformat(DAY))
        self.assertEqual(saved["last_successful_ai_update"],"2026-12-28T17:30:00+00:00")
        self.assertIsNone(reopened.load_or_migrate("cleveland","eia",None,date.fromisoformat(DAY))["last_successful_ai_update"])
        tomorrow=date(2027,1,2)
        self.assertTrue(reopened.claim_ai("columbus",tomorrow.isoformat(),"conversation.gemini"))
        reopened.complete_ai("columbus",tomorrow.isoformat(),"conversation.gemini",{"status":"complete","checked_at":"2027-01-02T18:00:00+00:00"})
        self.assertEqual(reopened.load_or_migrate("columbus","eia",None,tomorrow)["last_successful_ai_update"],"2027-01-02T18:00:00+00:00")

    def test_v3_upgrade_preserves_ai_records_and_manual_history(self):
        self.assertTrue(self.db.claim_ai("columbus",DAY,AGENT))
        saved={"status":"complete","checked_at":"2027-01-01T17:30:00+00:00"}
        self.db.complete_ai("columbus",DAY,AGENT,saved)
        with sqlite3.connect(self.path) as con:
            con.execute("DROP TABLE ai_manual")
            con.execute("PRAGMA user_version=3")
        reopened=HistoryDatabase(self.path)
        self.assertEqual(reopened.load_or_migrate("columbus","eia",None,date.fromisoformat(DAY))["last_successful_ai_update"],saved["checked_at"])
        self.assertEqual(reopened.latest_ai("columbus",DAY)["status"],"complete")
        self.assertFalse(reopened.claim_ai("columbus",DAY,AGENT))
        manual_id=reopened.claim_manual_ai("columbus",DAY,AGENT)
        reopened.complete_manual_ai("columbus",manual_id,AGENT,{"status":"failed","trigger":"manual"})
        self.assertEqual(reopened.latest_ai("columbus",DAY)["status"],"failed")
        self.assertEqual(reopened.load_or_migrate("columbus","eia",None,date.fromisoformat(DAY))["last_successful_ai_update"],saved["checked_at"])
        self.assertIsNotNone(reopened.claim_manual_ai("columbus",DAY,AGENT))
        self.assertEqual(reopened.latest_ai("columbus",DAY)["status"],"started")
        with sqlite3.connect(self.path) as con:
            self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0],4)

    def test_claim_and_trial_immutable_after_restart(self):
        self.assertTrue(self.db.claim_ai("columbus",DAY,AGENT))
        other=HistoryDatabase(self.path)
        self.assertFalse(other.claim_ai("columbus",DAY,"conversation.gemini"))
        analysis={**parse_research(report(),DAY),"day":DAY}
        _,trial=overlay(BASE,analysis,{},DAY,.05)
        self.db.record_ai_trials("columbus",DAY,AGENT,"eia","market",.05,trial)
        trial["1"]["baseline_change"]=.9
        other.record_ai_trials("columbus",DAY,AGENT,"eia","market",.05,trial)
        self.assertEqual(other.ai_feedback("columbus","2027-01-03",{"2027-01-03":3.2},AGENT,"eia","market",.05),[])
        result=other.ai_feedback("columbus","2027-01-03",{"2027-01-02":3.05},AGENT,"eia","market",.05)
        self.assertEqual(result[0]["baseline_change"],0)
        self.assertEqual(result[0]["actual_change"],.05)
        self.assertEqual(other.ai_feedback("columbus","2027-01-03",{},AGENT,"fred","market",.05),[])


class DailyAnalysisTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=pathlib.Path(self.tmp.name)/"gas"/"gas.db"
        self.db=HistoryDatabase(self.path)
        self.db.load_or_migrate("columbus","eia",None,date.fromisoformat(DAY))
        self.hass=types.SimpleNamespace(async_add_executor_job=asyncio.to_thread)

    async def call(self,now,config=CFG,db=None):
        return await daily_assistance(self.hass,db or self.db,"columbus",config,BASE,{DAY:3.0},DAY,"market",now)

    async def test_catchup_once_and_restart_comparison_mode(self):
        before=datetime(2027,1,1,16,tzinfo=timezone.utc)
        after=datetime(2027,1,1,18,tzinfo=timezone.utc)
        with patch("gas_price_forecast.ai.discover_agents",return_value={AGENT:{"available":True,"provider":"OpenAI"}}),patch("gas_price_forecast.ai.research",new=AsyncMock(return_value=parse_research(report(),DAY))) as ask:
            self.assertEqual((await self.call(before))[1]["status"],"waiting_for_analysis")
            ask.assert_not_awaited()
            forecast,info=await self.call(after)
            self.assertEqual(info["status"],"comparison_only")
            self.assertEqual(forecast["1"]["price"],3.0)
            await self.call(after+timedelta(hours=1),db=HistoryDatabase(self.path))
            ask.assert_awaited_once()
            with sqlite3.connect(self.path) as con:
                self.assertEqual(con.execute("SELECT COUNT(*) FROM ai_daily").fetchone()[0],1)
                self.assertEqual(con.execute("SELECT COUNT(*) FROM ai_trials").fetchone()[0],1)

    async def test_one_daily_ai_request_for_all_fuels(self):
        after=datetime(2027,1,1,18,tzinfo=timezone.utc)
        cfg={**CFG,"fuels":["regular","premium","diesel"]}
        with patch("gas_price_forecast.ai.discover_agents",return_value={AGENT:{"available":True,"provider":"OpenAI"}}),patch("gas_price_forecast.ai.research",new=AsyncMock(return_value=parse_research(report(fuel_types=["gasoline","diesel"]),DAY))) as ask:
            for fuel in cfg["fuels"]:
                await daily_assistance(self.hass,self.db,"columbus",cfg,BASE,{DAY:3.0},DAY,"market",after,fuel)
            ask.assert_awaited_once()
        with sqlite3.connect(self.path) as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM ai_daily").fetchone()[0],1)
            self.assertEqual(con.execute("SELECT DISTINCT fuel FROM ai_trials ORDER BY fuel").fetchall(),[("diesel",),("premium",),("regular",)])

    async def test_disabled_and_failure_fallback_and_no_duplicate(self):
        after=datetime(2027,1,1,18,tzinfo=timezone.utc)
        with patch("gas_price_forecast.ai.discover_agents",return_value={AGENT:{"available":True,"provider":"OpenAI"}}),patch("gas_price_forecast.ai.research",new=AsyncMock(side_effect=TimeoutError)) as ask:
            self.assertEqual(await self.call(after,config={**CFG,"ai_enabled":False}),(BASE,{"status":"disabled"}))
            ask.assert_not_awaited()
            forecast,info=await self.call(after)
            self.assertEqual(forecast,BASE)
            self.assertEqual(info["status"],"analysis_failed")
            await self.call(after)
            ask.assert_awaited_once()
        with patch("gas_price_forecast.ai.discover_agents",return_value={}):
            forecast,info=await self.call(after)
            self.assertEqual(forecast,BASE)
            self.assertEqual(info["status"],"agent_unavailable")

    async def test_invalid_report_keeps_base_and_recovers_next_day(self):
        after=datetime(2027,1,1,18,tzinfo=timezone.utc)
        self.hass.services=types.SimpleNamespace(async_call=AsyncMock(return_value={"data":"Incomplete AI response"}))
        with patch("gas_price_forecast.ai.discover_agents",return_value={AGENT:{"available":True,"provider":"OpenAI"}}):
            forecast,info=await self.call(after)
            self.assertEqual(forecast,BASE)
            self.assertEqual(info["status"],"analysis_failed")
            self.assertEqual(info["analysis"]["error"],"Invalid AI report")
            self.assertIn("complete JSON report",info["analysis"]["error_detail"])
            await self.call(after,db=HistoryDatabase(self.path))
            self.hass.services.async_call.assert_awaited_once()
            self.hass.services.async_call.return_value={"data":"Here is the report: "+json.dumps(report())}
            _,info=await self.call(after+timedelta(days=1))
            self.assertEqual(info["analysis"]["status"],"complete")
            self.assertEqual(self.hass.services.async_call.await_count,2)

    async def test_legacy_json_failure_is_explained_without_retry_or_database_rewrite(self):
        after=datetime(2027,1,1,18,tzinfo=timezone.utc)
        self.db.claim_ai("columbus",DAY,AGENT)
        self.db.complete_ai("columbus",DAY,AGENT,{"status":"failed","error":"JSONDecodeError"})
        with patch("gas_price_forecast.ai.discover_agents",return_value={AGENT:{"available":True,"provider":"OpenAI"}}),patch("gas_price_forecast.ai.research",new=AsyncMock()) as ask:
            forecast,info=await self.call(after)
            self.assertEqual(forecast,BASE)
            self.assertEqual(info["analysis"]["error"],"Invalid AI response")
            self.assertIn("next scheduled attempt",info["analysis"]["error_detail"])
            ask.assert_not_awaited()
        self.assertEqual(self.db.latest_ai("columbus",DAY)["error"],"JSONDecodeError")

    async def test_provider_json_decode_failure_is_distinguished(self):
        after=datetime(2027,1,1,18,tzinfo=timezone.utc)
        self.hass.services=types.SimpleNamespace(async_call=AsyncMock(side_effect=json.JSONDecodeError("Provider error","private content",0)))
        with patch("gas_price_forecast.ai.discover_agents",return_value={AGENT:{"available":True,"provider":"OpenAI"}}):
            forecast,info=await self.call(after)
            self.assertEqual(forecast,BASE)
            self.assertEqual(info["analysis"]["error"],"Invalid AI provider response")
            self.assertNotIn("private content",str(info))
            await self.call(after)
            self.hass.services.async_call.assert_awaited_once()

    async def test_early_manual_request_satisfies_daily_claim_for_all_fuels(self):
        before=datetime(2027,1,1,16,tzinfo=timezone.utc)
        cfg={**CFG,"fuels":["regular","diesel"]}
        with patch("gas_price_forecast.ai.discover_agents",return_value={AGENT:{"available":True,"provider":"OpenAI"}}),patch("gas_price_forecast.ai.research",new=AsyncMock(return_value=parse_research(report(fuel_types=["gasoline","diesel"]),DAY))) as ask:
            analysis=await manual_research(self.hass,self.db,"columbus",cfg,before)
            self.assertEqual(analysis["trigger"],"manual")
            self.assertEqual(analysis["status"],"complete")
            for now in (before,before+timedelta(hours=2)):
                for fuel in cfg["fuels"]:
                    _,info=await daily_assistance(self.hass,self.db,"columbus",cfg,BASE,{DAY:3.0},DAY,"market",now,fuel)
                    self.assertEqual(info["analysis"]["trigger"],"manual")
                    self.assertEqual(info["next_analysis"],"2027-01-02T17:30:00+00:00")
            ask.assert_awaited_once()
            await self.call(before+timedelta(days=1,hours=2))
            self.assertEqual(ask.await_count,2)

    async def test_manual_retry_archives_failure_and_success_then_preserves_last_success(self):
        after=datetime(2027,1,1,18,tzinfo=timezone.utc)
        eligible={AGENT:{"available":True,"provider":"OpenAI"}}
        self.hass.services=types.SimpleNamespace(async_call=AsyncMock(return_value={"data":"bad response"}))
        with patch("gas_price_forecast.ai.discover_agents",return_value=eligible):
            _,info=await self.call(after)
            self.assertEqual(info["status"],"analysis_failed")
            self.hass.services.async_call.return_value={"data":report()}
            analysis=await manual_research(self.hass,self.db,"columbus",CFG,after)
            self.assertEqual(analysis["status"],"complete")
            _,info=await self.call(after,db=HistoryDatabase(self.path))
            self.assertEqual(info["status"],"comparison_only")
            self.assertEqual(info["analysis"]["trigger"],"manual")
            stamp=analysis["checked_at"]
            self.hass.services.async_call.return_value={"data":"invalid"}
            failed=await manual_research(self.hass,self.db,"columbus",CFG,after)
            self.assertEqual(failed["status"],"failed")
            _,info=await self.call(after,db=HistoryDatabase(self.path))
            self.assertEqual(info["status"],"analysis_failed")
            self.assertEqual(self.hass.services.async_call.await_count,3)
            self.assertEqual(self.db.load_or_migrate("columbus","eia",None,date.fromisoformat(DAY))["last_successful_ai_update"],stamp)
        with sqlite3.connect(self.path) as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM ai_daily").fetchone()[0],1)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM ai_manual").fetchone()[0],2)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM ai_trials").fetchone()[0],1)
            self.assertEqual(json.loads(con.execute("SELECT record FROM ai_daily").fetchone()[0])["status"],"failed")
        self.db.load_or_migrate("cleveland","eia",None,date.fromisoformat(DAY))
        self.db.remove("columbus",True)
        with sqlite3.connect(self.path) as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM ai_manual").fetchone()[0],0)

    async def test_manual_disabled_unavailable_and_changed_permissions(self):
        after=datetime(2027,1,1,18,tzinfo=timezone.utc)
        eligible={AGENT:{"available":True,"provider":"OpenAI"}}
        with patch("gas_price_forecast.ai.discover_agents",return_value={}),patch("gas_price_forecast.ai.research",new=AsyncMock()) as ask:
            self.assertEqual((await manual_research(self.hass,self.db,"columbus",{**CFG,"ai_enabled":False},after))["status"],"disabled")
            self.assertEqual((await manual_research(self.hass,self.db,"columbus",CFG,after))["status"],"agent_unavailable")
            ask.assert_not_awaited()
            self.assertIsNone(self.db.latest_ai("columbus",DAY))
        with patch("gas_price_forecast.ai.discover_agents",side_effect=[eligible,{}]),patch("gas_price_forecast.ai.research",new=AsyncMock()) as ask:
            self.assertEqual((await manual_research(self.hass,self.db,"columbus",CFG,after))["status"],"agent_unavailable")
            ask.assert_not_awaited()

    async def test_changed_agent_permissions_prevent_dispatch(self):
        after=datetime(2027,1,1,18,tzinfo=timezone.utc)
        eligible={AGENT:{"available":True,"provider":"OpenAI"}}
        with patch("gas_price_forecast.ai.discover_agents",side_effect=[eligible,{}]),patch("gas_price_forecast.ai.research",new=AsyncMock()) as ask:
            forecast,info=await self.call(after)
            self.assertEqual(forecast,BASE)
            self.assertEqual(info["status"],"analysis_agent_unavailable")
            ask.assert_not_awaited()

    async def test_mature_pairs_enable_bounded_daily_adjustment(self):
        start=date(2026,11,1)
        observations={}
        for i in range(24):
            day=(start+timedelta(days=i)).isoformat()
            target=(start+timedelta(days=i+1)).isoformat()
            trial={"1":{"target":target,"origin_price":3.0,"baseline_change":0.0,
                        "candidate_change":.1,"applied_change":0.0,"weight":0.0}}
            self.db.record_ai_trials("columbus",day,AGENT,"eia","market",.05,trial)
            observations[target]=3.05
        self.db.ai_feedback("columbus",DAY,observations,AGENT,"eia","market",.05)
        after=datetime(2027,1,1,18,tzinfo=timezone.utc)
        with patch("gas_price_forecast.ai.discover_agents",return_value={AGENT:{"available":True,"provider":"OpenAI"}}),patch("gas_price_forecast.ai.research",new=AsyncMock(return_value=parse_research(report(),DAY))):
            forecast,info=await self.call(after)
            self.assertEqual(info["status"],"applied")
            self.assertEqual(forecast["1"]["price"],3.05)
            self.assertEqual(forecast["1"]["ai_assistance"]["weight"],.5)
            self.assertIsNone(forecast["1"]["confidence"])

    async def test_previous_report_cached_before_next_daily_run(self):
        prior="2026-12-31"
        self.db.claim_ai("columbus",prior,AGENT)
        self.db.complete_ai("columbus",prior,AGENT,parse_research(report(sources=[{"url":"https://eia.gov/test","published":prior}]),prior))
        before=datetime(2027,1,1,16,tzinfo=timezone.utc)
        with patch("gas_price_forecast.ai.discover_agents",return_value={AGENT:{"available":True,"provider":"OpenAI"}}),patch("gas_price_forecast.ai.research",new=AsyncMock()) as ask:
            forecast,info=await self.call(before)
            self.assertEqual(info["analysis"]["day"],prior)
            self.assertEqual(info["status"],"comparison_only")
            ask.assert_not_awaited()

    async def test_service_arguments_use_only_selected_agent(self):
        hass=types.SimpleNamespace(services=types.SimpleNamespace(async_call=AsyncMock(return_value={"data":json.dumps(report())})))
        parsed=await research(hass,AGENT,CFG,DAY)
        self.assertEqual(parsed["status"],"complete")
        args,kwargs=hass.services.async_call.await_args
        self.assertEqual(args[:2],("ai_task","generate_data"))
        self.assertEqual(args[2]["entity_id"],AGENT)
        self.assertTrue(kwargs["return_response"])
        hass.services.async_call.return_value={"response":{"speech":{"plain":{"speech":json.dumps(report())}}}}
        self.assertEqual((await research(hass,"conversation.gemini",CFG,DAY))["status"],"complete")
        args,kwargs=hass.services.async_call.await_args
        self.assertEqual(args[:2],("conversation","process"))
        self.assertEqual(args[2]["agent_id"],"conversation.gemini")

    async def test_gemini_conversation_uses_compact_format_and_diagnoses_response_errors(self):
        text="SEARCH|YES\nEVENT|gasoline|increase|high|regional|0|7|Refinery outage\nSOURCE|2027-01-01|https://www.eia.gov/test-report\nEND"
        response=lambda speech:{"response":{"response_type":"action_done","speech":{"plain":{"speech":speech}}}}
        hass=types.SimpleNamespace(services=types.SimpleNamespace(async_call=AsyncMock(return_value=response(text))))
        result=await research(hass,"conversation.gemini",CFG,DAY)
        self.assertEqual(result["status"],"complete")
        call=hass.services.async_call.await_args
        self.assertEqual(call.args[2]["agent_id"],"conversation.gemini")
        self.assertIn("SEARCH|YES",call.args[2]["text"])
        self.assertEqual(call.args[2]["language"],"en")
        self.assertTrue(call.kwargs["return_response"])
        for raw,message in ((None,"no response object"),({"response":{"speech":{}}},"no plain speech report"),
                            (response(""),"empty speech"),(response(None),"empty speech"),
                            ({"response":{"response_type":"error","speech":{"plain":{"speech":"private provider error"}}}},"agent reported an error")):
            hass.services.async_call.return_value=raw
            with self.assertRaisesRegex(AIReportFormatError,message) as error:
                await research(hass,"conversation.gemini",CFG,DAY)
            self.assertNotIn("private provider error",str(error.exception))

    async def test_conversation_manual_retry_updates_both_fuels_after_empty_response(self):
        agent="conversation.gemini"
        cfg={**CFG,"ai_agent":agent,"fuels":["regular","diesel"]}
        after=datetime(2027,1,1,18,tzinfo=timezone.utc)
        def answer(speech):
            return {"response":{"response_type":"action_done","speech":{"plain":{"speech":speech}}}}
        self.hass.services=types.SimpleNamespace(async_call=AsyncMock(return_value=answer("")))
        with patch("gas_price_forecast.ai.discover_agents",return_value={agent:{"available":True,"provider":"Google Gemini"}}):
            for fuel in cfg["fuels"]:
                _,info=await daily_assistance(self.hass,self.db,"columbus",cfg,BASE,{DAY:3.0},DAY,"market",after,fuel)
                self.assertEqual(info["status"],"analysis_failed")
                self.assertIn("empty speech",info["analysis"]["error_detail"])
            self.hass.services.async_call.assert_awaited_once()
            self.hass.services.async_call.return_value=answer("SEARCH|YES\nEVENT|gasoline,diesel|increase|high|regional|0|7|Refinery outage\nSOURCE|2027-01-01|https://www.eia.gov/test-report\nEND")
            result=await manual_research(self.hass,self.db,"columbus",cfg,after)
            self.assertEqual(result["status"],"complete")
            for fuel in cfg["fuels"]:
                _,info=await daily_assistance(self.hass,self.db,"columbus",cfg,BASE,{DAY:3.0},DAY,"market",after,fuel)
                self.assertEqual(info["status"],"comparison_only")
                self.assertEqual(info["analysis"]["trigger"],"manual")
            self.assertEqual(self.hass.services.async_call.await_count,2)

    async def test_service_accepts_native_object_and_wrapped_text(self):
        hass=types.SimpleNamespace(services=types.SimpleNamespace(async_call=AsyncMock(return_value={"data":report()})))
        self.assertEqual((await research(hass,AGENT,CFG,DAY))["status"],"complete")
        hass.services.async_call.return_value={"response":{"speech":{"plain":{"speech":"Market analysis:\n"+json.dumps(report())}}}}
        self.assertEqual((await research(hass,"conversation.gemini",CFG,DAY))["status"],"complete")
        for invalid in (None, {"response":None}, {"response":{"speech":{"plain":None}}}):
            hass.services.async_call.return_value=invalid
            with self.assertRaises(AIReportFormatError):
                await research(hass,"conversation.gemini",CFG,DAY)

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

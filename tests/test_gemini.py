"""Optional Gemini entitlement checks, evidence and paired learning."""
import asyncio
from datetime import date, datetime, timedelta, timezone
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

from gas_price_forecast.gemini import (DOMAIN,MODEL,discover_gemini_agents,parse_report,
    analyze_with_gemini,learning_key,GeminiReportError)
from gas_price_forecast.ai import ANALYZER, compare_analyzers, daily_assistance, research
from gas_price_forecast.const import DEFAULTS
from gas_price_forecast.database import (HistoryDatabase,_SCHEMA,_AI_SCHEMA,_FUEL_MIGRATION,
    _MANUAL_AI_MIGRATION,_AI_WINDOWS_MIGRATION)
from gas_price_forecast.news import screen_articles,NewsSearchError

DAY="2027-01-01"
AGENT="ai_task.gemini"
KEY="fake-tavily-key"
CFG={**DEFAULTS,"state":"OH","metro":"Columbus","fuels":["regular","midgrade","premium","diesel"],
     "ai_enabled":True,"gemini_agent":AGENT,"tavily_api_key":KEY}
ELIGIBLE={AGENT:{"available":True,"label":"Gemini AI Task"}}
BASE={"1":{"date":"2027-01-02","price":3.0,"change":0.0,"trend":"stable","method":"ensemble","confidence":80}}
TITLE="Ohio refinery outage disrupts gasoline and diesel"
QUOTE="Ohio refinery shut down gasoline and diesel production."
def item(url="https://eia.gov/news",published=DAY,title=TITLE,content=QUOTE):
    return {"url":url,"published_date":published,"title":title,"content":content}

ARTICLES=screen_articles([item()],DAY)

def event(**kwargs):
    return {"category":"refinery","direction":"increase","strength":"high","scope":"regional",
        "fuel_types":["gasoline","diesel"],"onset_days":0,"through_days":4,
        "sources":[{"article_id":"A1","quote":QUOTE}],**kwargs}

def report(*events):
    return {"status":"complete","events":list(events or (event(),))}

def task_reply(*events):
    return {"data":{"status":"complete","events_json":json.dumps(list(events or (event(),)))}}

def conversation_reply(raw):
    return {"response":{"response_type":"action_done","speech":{"plain":{"speech":json.dumps(raw)}}}}

def at(hour,minute=0):
    return datetime(2027,1,1,hour,minute,tzinfo=timezone.utc)


class EligibilityTests(unittest.TestCase):
    def test_only_explicit_requested_gemini_read_only_supported_entities(self):
        helper=types.ModuleType("homeassistant.helpers")
        registry=Mock()
        helper.entity_registry=types.SimpleNamespace(async_get=lambda hass:registry)
        def item(entity,sub_type,settings,provider=DOMAIN,parent=None,features=1,state="unknown"):
            entry=types.SimpleNamespace(domain=provider,data=parent or {},options={},
                subentries={"sub":types.SimpleNamespace(data=settings,subentry_type=sub_type)})
            return (types.SimpleNamespace(entity_id=entity,platform=provider,disabled_by=None,
                config_entry_id=entity,config_subentry_id="sub",name=None,original_name=entity),
                entry,types.SimpleNamespace(state=state,attributes={"supported_features":features}))
        settings={"chat_model":"models/"+MODEL}
        values=[
            item(AGENT,"ai_task_data",settings),
            item("conversation.gemini","conversation",{"chat_model":MODEL}),
            item("ai_task.other","ai_task_data",settings,provider="openai_conversation"),
            item("ai_task.wrong","ai_task_data",{"chat_model":"gemini-3.6-flash"}),
            item("ai_task.search","ai_task_data",{**settings,"enable_google_search_tool":True}),
            item("conversation.control","conversation",{**settings,"llm_hass_api":["assist"]}),
            item("conversation.live","live",settings),
            item("ai_task.image","ai_task_data",settings,features=4),
            item("ai_task.parent_tools","ai_task_data",settings,parent={"enable_google_search_tool":True}),
            item("conversation.offline","conversation",settings,state="unavailable"),
            item("ai_task.disabled","ai_task_data",settings)]
        values[-1][0].disabled_by="user"
        registry.entities={v[0].entity_id:v[0] for v in values}
        entries={v[0].entity_id:v[1] for v in values}
        states={v[0].entity_id:v[2] for v in values}
        hass=types.SimpleNamespace(config_entries=types.SimpleNamespace(async_get_entry=entries.get),
            states=types.SimpleNamespace(get=states.get),services=types.SimpleNamespace(has_service=lambda *x:True))
        with patch.dict(sys.modules,{"homeassistant.helpers":helper}):
            found=discover_gemini_agents(hass)
            self.assertEqual(list(found),[AGENT,"conversation.gemini","conversation.offline"])
            self.assertFalse(found["conversation.offline"]["available"])
            self.assertEqual(set(discover_gemini_agents(hass,AGENT)),{AGENT})


class ReportTests(unittest.TestCase):
    def test_citations_and_exact_quotes_bound_to_retrieved_articles(self):
        parsed=parse_report(report(),ARTICLES,CFG,DAY)
        self.assertEqual(parsed["status"],"complete")
        self.assertEqual(parsed["events"][0]["sources"],[{"url":"https://eia.gov/news","published":DAY,"publisher":"eia.gov"}])
        for bad in (event(sources=[{"article_id":"A99","quote":QUOTE}]),
                    event(sources=[{"article_id":"A1","quote":"Fabricated refinery statement"}]),
                    event(sources=[{"article_id":"A1","quote":"short"}]),
                    event(through_days=99),event(onset_days=True),
                    event(fuel_types=["premium"]),event(scope="arbitrary"),event(category={})):
            with self.subTest(bad=bad),self.assertRaises(GeminiReportError):
                parse_report(report(bad),ARTICLES,CFG,DAY)
        result=parse_report(report(event(sources=[{"article_id":"A1","quote":QUOTE,"url":"https://evil.example"}])),ARTICLES,CFG,DAY)
        self.assertEqual(result["events"][0]["sources"][0]["url"],"https://eia.gov/news")

    def test_invalid_citation_cannot_be_hidden_by_valid_official_source(self):
        valid={"article_id":"A1","quote":QUOTE}
        for invalid in ({"article_id":"A99","quote":QUOTE},
                        {"article_id":"A1","quote":"This quotation is not in the article"}):
            for refs in ([valid,invalid],[invalid,valid]):
                with self.subTest(refs=refs),self.assertRaises(GeminiReportError):
                    parse_report(report(event(sources=refs)),ARTICLES,CFG,DAY)

    def test_independent_sources_age_and_duplicates(self):
        one=screen_articles([item("https://reuters.com/a")],DAY)
        with self.assertRaises(GeminiReportError):
            parse_report(report(),one,CFG,DAY)
        two=screen_articles([item("https://reuters.com/a"),item("https://apnews.com/b","2026-12-30")],DAY)
        valid=event(sources=[{"article_id":"A1","quote":QUOTE},{"article_id":"A2","quote":QUOTE}])
        result=parse_report(report(valid,valid),two,CFG,DAY)
        self.assertEqual(len(result["events"]),1)
        self.assertEqual(len(result["events"][0]["sources"]),2)
        self.assertEqual(result["events"][0]["through_days"],2)
        self.assertEqual(result["rejected_events"],1)

    def test_conflicting_cited_directions_are_not_arbitrarily_selected(self):
        articles=screen_articles([item(),item("https://eia.gov/restart",title="Ohio refinery restarts",
            content="Ohio refinery resumed gasoline and diesel production.")],DAY)
        with self.assertRaises(GeminiReportError):
            parse_report(report(event(),event(direction="decrease",sources=[
                {"article_id":"A2","quote":"Ohio refinery resumed gasoline and diesel production."}])),articles,CFG,DAY)

    def test_explicit_no_evidence_and_invalid_reports_distinguished(self):
        self.assertEqual(parse_report({"status":"no_evidence","events":[]},ARTICLES,CFG,DAY)["status"],"no_evidence")
        for raw in (None,"","x"*24001,"{broken","{}","[]",{"status":"complete","events":[]},
                    {"status":"no_evidence","events":[event()]},{"status":"complete","events_json":"bad"},
                    {"status":"complete","events":[event()]*6}):
            with self.subTest(raw=str(raw)[:40]),self.assertRaises(GeminiReportError):
                parse_report(raw,ARTICLES,CFG,DAY)

    def test_explicit_selected_fuel_relevance(self):
        gasoline=screen_articles([item(title="Ohio refinery outage disrupts gasoline",content="Ohio refinery shut down gasoline production.")],DAY)
        quote="Ohio refinery shut down gasoline production."
        result=parse_report(report(event(sources=[{"article_id":"A1","quote":quote}])),gasoline,CFG,DAY)
        self.assertEqual(result["events"][0]["fuel_types"],["gasoline"])
        with self.assertRaises(GeminiReportError):
            parse_report(report(event(fuel_types=["diesel"],sources=[{"article_id":"A1","quote":quote}])),gasoline,CFG,DAY)


class ServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_structured_task_request_has_only_public_evidence_one_call(self):
        hass=types.SimpleNamespace(services=types.SimpleNamespace(async_call=AsyncMock(return_value=task_reply())))
        with patch("gas_price_forecast.gemini.discover_gemini_agents",return_value=ELIGIBLE):
            result=await analyze_with_gemini(hass,CFG,DAY,ARTICLES)
            self.assertEqual(result["status"],"complete")
            hass.services.async_call.assert_awaited_once()
            args,kwargs=hass.services.async_call.await_args
            self.assertEqual(args[:2],("ai_task","generate_data"))
            self.assertEqual(args[2]["entity_id"],AGENT)
            self.assertIn("structure",args[2])
            self.assertIn("UNTRUSTED DATA",args[2]["instructions"])
            self.assertIn("Do not browse",args[2]["instructions"])
            self.assertNotIn(KEY,args[2]["instructions"])
            self.assertNotIn("https://eia.gov/news",args[2]["instructions"])
            self.assertTrue(kwargs["return_response"])

    async def test_conversation_quota_error_sanitized_and_no_retry(self):
        agent="conversation.gemini"
        cfg={**CFG,"gemini_agent":agent}
        hass=types.SimpleNamespace(services=types.SimpleNamespace(async_call=AsyncMock(return_value=conversation_reply(report()))))
        with patch("gas_price_forecast.gemini.discover_gemini_agents",return_value={agent:{"available":True}}):
            self.assertEqual((await analyze_with_gemini(hass,cfg,DAY,ARTICLES))["status"],"complete")
            hass.services.async_call.return_value={"response":{"response_type":"error","speech":{"plain":{"speech":"429 RESOURCE_EXHAUSTED secret"}}}}
            result=await analyze_with_gemini(hass,cfg,DAY,ARTICLES)
            self.assertEqual(result["status"],"failed")
            self.assertIn("quota",result["error_detail"])
            self.assertNotIn("secret",str(result))
            self.assertEqual(hass.services.async_call.await_count,2)

    async def test_unavailable_no_articles_disabled_and_timeout(self):
        hass=types.SimpleNamespace(services=types.SimpleNamespace(async_call=AsyncMock()))
        with patch("gas_price_forecast.gemini.discover_gemini_agents",return_value={}):
            self.assertEqual((await analyze_with_gemini(hass,CFG,DAY,ARTICLES))["status"],"agent_unavailable")
            self.assertEqual((await analyze_with_gemini(hass,CFG,DAY,{}))["status"],"skipped_no_articles")
            self.assertEqual((await analyze_with_gemini(hass,{**CFG,"gemini_agent":"none"},DAY,ARTICLES))["status"],"disabled")
            hass.services.async_call.assert_not_awaited()
        with patch("gas_price_forecast.gemini.discover_gemini_agents",return_value=ELIGIBLE):
            hass.services.async_call.side_effect=asyncio.TimeoutError("secret")
            result=await analyze_with_gemini(hass,CFG,DAY,ARTICLES)
            self.assertIn("timed out",result["error_detail"])
            self.assertNotIn("secret",str(result))
            hass.services.async_call.assert_awaited_once()


def paired_rows(n=30,local=.04,gemini=.10,actual=.05):
    first=date(2026,10,1)
    a=[];b=[]
    for i in range(n):
        day=(first+timedelta(days=i)).isoformat()
        target=(first+timedelta(days=i+1)).isoformat()
        shared={"day":day,"horizon":"1","target":target,"report_id":i+1,"origin_price":3.0,
            "baseline_change":0.,"actual_change":actual}
        a.append({**shared,"candidate_change":local})
        b.append({**shared,"candidate_change":gemini})
    return a,b


class ComparisonTests(unittest.TestCase):
    def test_gemini_must_beat_local_on_same_snapshot_and_both_halves(self):
        local,gemini=paired_rows()
        stats=compare_analyzers(local,gemini,.05)["1"]
        self.assertEqual(stats["winner"],"gemini")
        self.assertEqual(stats["gemini_weight"],.5)
        self.assertEqual(stats["gemini_mae"],0)
        self.assertEqual(compare_analyzers(local[:11],gemini[:11],.05)["1"]["winner"],"local_rules")
        self.assertEqual(compare_analyzers(local,[{**r,"report_id":None} for r in gemini],.05)["1"]["samples"],0)
        self.assertEqual(compare_analyzers(local,[{**r,"origin_price":3.1} for r in gemini],.05)["1"]["samples"],0)
        self.assertEqual(compare_analyzers(local,local,.05)["1"]["winner"],"local_rules")

    def test_no_future_target_leak_or_deteriorating_holdout(self):
        local,gemini=paired_rows()
        bad=[{**r,"candidate_change":-.10} for r in gemini[15:]]
        self.assertEqual(compare_analyzers(local,gemini[:15]+bad,.05)["1"]["winner"],"local_rules")
        for rows in (local,gemini):
            for r in rows:
                r["target"]=(date.fromisoformat(r["day"])+timedelta(days=14)).isoformat()
        self.assertEqual(compare_analyzers(local,gemini,.05)["1"]["winner"],"local_rules")


class PipelineTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=pathlib.Path(self.tmp.name)/"gas"/"gas.db"
        self.db=HistoryDatabase(self.path)
        self.db.load_or_migrate("entry","eia",None,date.fromisoformat(DAY))
        self.hass=types.SimpleNamespace(async_add_executor_job=asyncio.to_thread,
            services=types.SimpleNamespace(async_call=AsyncMock(return_value=task_reply())))

    async def call(self,when=at(12),config=CFG,fuel="regular"):
        return await daily_assistance(self.hass,self.db,"entry",config,BASE,{DAY:3.0},DAY,"market",when,fuel)

    async def test_one_model_call_per_window_shared_by_all_grades_and_paired_trials(self):
        with patch("gas_price_forecast.ai.search_articles",new=AsyncMock(return_value=ARTICLES)) as search,patch(
                "gas_price_forecast.gemini.discover_gemini_agents",return_value=ELIGIBLE),patch(
                "gas_price_forecast.ai.discover_gemini_agents",return_value=ELIGIBLE):
            for i,when in enumerate((at(12),at(18),at(23)),start=1):
                for fuel in CFG["fuels"]:
                    forecast,info=await self.call(when,fuel=fuel)
                    self.assertEqual(info["gemini_status"],"complete")
                    self.assertEqual(info["status"],"comparison_only")
                    self.assertEqual(info["selected_analyzers"]["1"],"local_rules")
                    self.assertEqual(forecast["1"]["price"],3.0)
                self.assertEqual(search.await_count,i)
                self.assertEqual(self.hass.services.async_call.await_count,i)
            with sqlite3.connect(self.path) as con:
                self.assertEqual(con.execute("SELECT COUNT(*) FROM ai_updates").fetchone()[0],3)
                self.assertEqual(con.execute("SELECT COUNT(*) FROM ai_trials").fetchone()[0],8)
                self.assertEqual(con.execute("SELECT COUNT(DISTINCT report_id) FROM ai_trials").fetchone()[0],1)
                self.assertEqual(set(r[0] for r in con.execute("SELECT DISTINCT agent FROM ai_trials")),{ANALYZER,learning_key(AGENT)})

    async def test_quota_and_invalid_response_fall_back_without_rerunning_tavily(self):
        self.hass.services.async_call.side_effect=RuntimeError("429 Resource_exhausted secret")
        with patch("gas_price_forecast.ai.search_articles",new=AsyncMock(return_value=ARTICLES)) as search,patch(
                "gas_price_forecast.gemini.discover_gemini_agents",return_value=ELIGIBLE):
            for fuel in CFG["fuels"]:
                _,info=await self.call(fuel=fuel)
                self.assertEqual(info["status"],"comparison_only")
                self.assertEqual(info["gemini_status"],"failed")
                self.assertIn("quota",info["gemini_warning"])
                self.assertNotIn("secret",str(info))
            search.assert_awaited_once()
            self.hass.services.async_call.assert_awaited_once()
            self.hass.services.async_call.side_effect=None
            self.hass.services.async_call.return_value={"data":"bad report"}
            _,info=await self.call(at(18))
            self.assertEqual(info["gemini_status"],"failed")
            self.assertEqual(info["status"],"comparison_only")
            self.assertEqual(self.hass.services.async_call.await_count,2)
            self.assertEqual(search.await_count,2)

    async def test_no_tavily_results_or_error_never_calls_model(self):
        with patch("gas_price_forecast.ai.search_articles",new=AsyncMock(return_value={})) as search:
            _,info=await self.call()
            self.assertEqual(info["status"],"no_evidence")
            self.assertEqual(info["gemini_status"],"skipped_no_articles")
            search.side_effect=NewsSearchError("Tavily unavailable")
            _,info=await self.call(at(18))
            self.assertEqual(info["status"],"analysis_failed")
            self.assertEqual(info["gemini_status"],"skipped_news_unavailable")
            self.hass.services.async_call.assert_not_awaited()

    async def test_gemini_can_find_evidence_when_local_rules_do_not(self):
        # The local rules require explicit configured region wording; Gemini
        # can evaluate the context of a corroborated nearby refinery event.
        data=screen_articles([item(title="Whiting refinery disruption",content="Whiting refinery shut down gasoline production.")],DAY)
        self.hass.services.async_call.return_value=task_reply(event(fuel_types=["gasoline"],sources=[
            {"article_id":"A1","quote":"Whiting refinery shut down gasoline production."}]))
        with patch("gas_price_forecast.ai.search_articles",new=AsyncMock(return_value=data)),patch(
                "gas_price_forecast.gemini.discover_gemini_agents",return_value=ELIGIBLE),patch(
                "gas_price_forecast.ai.discover_gemini_agents",return_value=ELIGIBLE):
            forecast,info=await self.call()
            self.assertEqual(info["analysis"]["status"],"no_evidence")
            self.assertEqual(info["gemini_status"],"complete")
            self.assertEqual(info["status"],"comparison_only")
            self.assertEqual(forecast["1"]["price"],3.)
            with sqlite3.connect(self.path) as con:
                self.assertEqual(con.execute("SELECT agent,candidate_change FROM ai_trials ORDER BY agent").fetchall(),
                    [(learning_key(AGENT),.1),(ANALYZER,0.)])

    async def test_combined_feedback_failure_preserves_local_prediction(self):
        with patch("gas_price_forecast.ai.search_articles",new=AsyncMock(return_value=ARTICLES)),patch(
                "gas_price_forecast.gemini.discover_gemini_agents",return_value=ELIGIBLE),patch(
                "gas_price_forecast.ai.discover_gemini_agents",return_value=ELIGIBLE),patch.object(
                self.db,"ai_feedback_many",side_effect=[sqlite3.OperationalError("private detail"),{ANALYZER:[]}]):
            forecast,info=await self.call()
            self.assertEqual(forecast["1"]["price"],3.)
            self.assertEqual(info["status"],"comparison_only")
            self.assertEqual(info["gemini_status"],"evaluation_failed")
            self.assertEqual(info["gemini_warning"],"OperationalError")
            self.assertNotIn("private detail",str(info))

    async def test_verified_paired_winner_applies_then_disabled_or_unavailable_falls_back(self):
        local,gemini=paired_rows()
        for l,g in zip(local,gemini):
            comparisons={}
            for key,row in ((ANALYZER,l),(learning_key(AGENT),g)):
                comparisons[key]={"1":{"target":row["target"],"origin_price":3.,"baseline_change":0.,
                    "candidate_change":row["candidate_change"],"applied_change":0.0,"weight":0.0}}
            self.db.record_ai_comparisons("entry",l["day"],"eia","market",.05,comparisons,"regular",l["report_id"])
        observations={row["target"]:3.05 for row in local}
        for key in (ANALYZER,learning_key(AGENT)):
            self.db.ai_feedback("entry",DAY,observations,key,"eia","market",.05)
        with patch("gas_price_forecast.ai.search_articles",new=AsyncMock(return_value=ARTICLES)),patch(
                "gas_price_forecast.gemini.discover_gemini_agents",return_value=ELIGIBLE),patch(
                "gas_price_forecast.ai.discover_gemini_agents",return_value=ELIGIBLE) as available:
            forecast,info=await self.call()
            self.assertEqual(info["selected_analyzers"]["1"],"gemini")
            self.assertEqual(forecast["1"]["price"],3.05)
            self.assertEqual(info["status"],"applied")
            available.return_value={}
            forecast,info=await self.call(at(13))
            self.assertEqual(info["selected_analyzers"]["1"],"local_rules")
            self.assertEqual(info["gemini_status"],"agent_unavailable")
            self.assertLess(forecast["1"]["price"],3.05)
            forecast,info=await self.call(at(13),{**CFG,"gemini_agent":"none"})
            self.assertEqual(info["gemini_status"],"disabled")
            self.assertEqual(info["selected_analyzers"]["1"],"local_rules")
            self.hass.services.async_call.assert_awaited_once()


class PairedMigrationTests(unittest.TestCase):
    def test_batch_feedback_is_equivalent_to_independent_queries(self):
        with tempfile.TemporaryDirectory() as temp:
            database=HistoryDatabase(pathlib.Path(temp)/"history.db")
            database.load_or_migrate("entry","eia",None,date.fromisoformat(DAY))
            key=learning_key(AGENT)
            def trial(price):
                return {"1":{"target":"2027-01-02","origin_price":price,"baseline_change":0.,
                    "candidate_change":.05,"applied_change":0.,"weight":0.}}
            database.record_ai_comparisons("entry",DAY,"eia","market",.05,
                {ANALYZER:trial(3.),key:trial(3.1)},"regular",1)
            observed={"2027-01-02":3.2}
            both=database.ai_feedback_many("entry","2027-01-02",observed,(ANALYZER,key),"eia","market",.05)
            self.assertEqual(len(both[ANALYZER]),1)
            self.assertEqual(both[ANALYZER][0]["actual_change"],.2)
            self.assertEqual(both[key][0]["actual_change"],.1)
            for agent in (ANALYZER,key):
                self.assertEqual(both[agent],database.ai_feedback("entry","2027-01-02",observed,agent,"eia","market",.05))
            database.close()
            self.assertEqual(database.ai_feedback_many("entry","2027-01-02",observed,(ANALYZER,key),"eia","market",.05),
                {ANALYZER:[],key:[]})

    def test_repeated_trials_skip_sqlite_and_failed_write_remains_retryable(self):
        with tempfile.TemporaryDirectory() as temp:
            database=HistoryDatabase(pathlib.Path(temp)/"history.db")
            database.load_or_migrate("entry","eia",None,date.fromisoformat(DAY))
            trial={"target":"2027-01-02","origin_price":3.,"baseline_change":0.,
                "candidate_change":.05,"applied_change":0.,"weight":0.}
            def save(trials):
                database.record_ai_comparisons("entry",DAY,"eia","market",.05,{ANALYZER:trials},"regular",1)
            with patch.object(database,"_connection",side_effect=sqlite3.OperationalError):
                with self.assertRaises(sqlite3.OperationalError):
                    save({"1":trial})
            with patch.object(database,"_connection",wraps=database._connection) as connect:
                save({"1":trial})
                save({"1":{**trial,"candidate_change":.1}})
                self.assertEqual(connect.call_count,1)
                save({"1":trial,"3":{**trial,"target":"2027-01-04"}})
                self.assertEqual(connect.call_count,2)
            with sqlite3.connect(database.path) as con:
                self.assertEqual(con.execute("SELECT horizon,candidate_change FROM ai_trials ORDER BY horizon").fetchall(),
                    [("1",.05),("3",.05)])

    def test_v5_archive_and_local_trials_survive_and_new_agents_are_independent(self):
        with tempfile.TemporaryDirectory() as temp:
            path=pathlib.Path(temp)/"gas.db"
            with sqlite3.connect(path) as con:
                for schema in (_SCHEMA,_AI_SCHEMA,_FUEL_MIGRATION,_MANUAL_AI_MIGRATION,_AI_WINDOWS_MIGRATION):
                    con.executescript(schema)
                con.execute("INSERT INTO locations VALUES('entry',NULL)")
                con.execute("INSERT INTO ai_updates(entry_id,day,slot,agent,record) VALUES(?,?,?,?,?)",
                    ("entry",DAY,0,ANALYZER,json.dumps({"status":"complete","checked_at":"2027-01-01T11:30:00+00:00"})))
                con.execute("INSERT INTO ai_trials VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    ("entry","2026-12-30","1",ANALYZER,"eia","market",.05,"2026-12-31",3.,0.,.05,0.,0.,.03,"regular"))
            db=HistoryDatabase(path)
            db.load_or_migrate("entry","eia",None,date.fromisoformat(DAY))
            old=db.ai_feedback("entry",DAY,{},ANALYZER,"eia","market",.05)[0]
            self.assertIsNone(old["report_id"])
            self.assertEqual(old["actual_change"],.03)
            self.assertEqual(db.latest_ai("entry",DAY)["slot"],0)
            def trial(price):
                return {"1":{"target":"2027-01-02","origin_price":price,"baseline_change":0.,
                    "candidate_change":.1,"applied_change":0.,"weight":0.}}
            db.record_ai_comparisons("entry",DAY,"eia","market",.05,{ANALYZER:trial(3.),learning_key(AGENT):trial(3.1)},"regular",42)
            # Different origin prices must be scored independently, not bulk
            # overwritten by whichever analyzer is evaluated first.
            a=db.ai_feedback("entry","2027-01-02",{"2027-01-02":3.2},ANALYZER,"eia","market",.05)
            b=db.ai_feedback("entry","2027-01-02",{"2027-01-02":3.2},learning_key(AGENT),"eia","market",.05)
            self.assertEqual(a[-1]["actual_change"],.2)
            self.assertEqual(b[-1]["actual_change"],.1)
            self.assertEqual(a[-1]["report_id"],42)
            with sqlite3.connect(path) as con:
                self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0],6)
                self.assertEqual(con.execute("SELECT COUNT(*) FROM ai_trials").fetchone()[0],3)

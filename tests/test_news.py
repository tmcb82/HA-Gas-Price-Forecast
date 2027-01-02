"""Tavily retrieval, evidence binding and safe daily/manual analysis."""
import asyncio
from datetime import date, datetime, timezone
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

from gas_price_forecast.ai import (daily_assistance,manual_research,research,parse_research,
    research_prompt,AIReportFormatError)
from gas_price_forecast.const import DEFAULTS
from gas_price_forecast.database import HistoryDatabase
from gas_price_forecast.news import (TAVILY_URL, MAX_RESPONSE_BYTES, NewsSearchError,
    _search, queries, screen_articles, search_articles, valid_tavily_key)

DAY="2027-01-01"
AFTER=datetime(2027,1,1,18,tzinfo=timezone.utc)
AGENT="conversation.gemini"
KEY="dummy-tavily-test-key"
CFG={**DEFAULTS,"state":"OH","metro":"Columbus","fuels":["regular","diesel"],
    "ai_enabled":True,"ai_agent":AGENT,"tavily_api_key":KEY}
BASE={"1":{"date":"2027-01-02","price":3.0,"change":0.0,"trend":"stable","method":"ensemble","confidence":80}}
ELIGIBLE={AGENT:{"available":True,"provider":"Google Gemini"}}
LINE="SEARCH|YES\nEVENT|gasoline,diesel|increase|high|regional|0|7|Refinery outage\nSOURCE|A1\nEND"

def item(url="https://eia.gov/report",published=DAY,**kwargs):
    return {"url":url,"published_date":published,"title":"Refinery supply disruption",
        "content":"Regional gasoline and diesel production temporarily reduced.",**kwargs}

ARTICLES=screen_articles([item()],DAY)

def reply(text):
    return {"response":{"response_type":"action_done","speech":{"plain":{"speech":text}}}}

class EvidenceTests(unittest.TestCase):
    def test_default_and_queries_cover_selected_fuels(self):
        self.assertEqual(DEFAULTS["ai_search_method"],"tavily")
        self.assertEqual(len(queries(CFG)),3)
        self.assertTrue(all("gasoline and diesel" in q for q in queries(CFG)))
        self.assertIn("Columbus Ohio PADD 2",queries(CFG)[0])
        self.assertTrue(all("gasoline" not in q for q in queries({**CFG,"fuels":["diesel"]})))
        self.assertTrue(valid_tavily_key(KEY))
        for invalid in (None,"","  ","a\nb","a b","a"*257,"é"):
            self.assertFalse(valid_tavily_key(invalid))

    def test_screen_dates_approved_publishers_size_and_deduplication(self):
        good=item("https://www.eia.gov/report","Fri, 01 Jan 2027 18:00:00 GMT")
        inputs=[good,item("https://eia.gov/report?x=1"),item("https://reuters.com/old","2026-12-20"),
            item("https://reuters.com/tomorrow","2027-01-02"),item("https://reuters.com/undated",None),
            item("https://eia.gov.evil.example/report"),item("https://eia.gov@evil.example/report"),
            item("https://eia.gov:8080/report"),item("http://eia.gov/report"),item("https://eia.gov/a\\b"),
            item("https://reuters.com/fresh","2026-12-31"),{"title":"missing fields"}]
        articles=screen_articles(inputs,DAY)
        self.assertEqual(list(articles),["A1","A2"])
        self.assertEqual(articles["A1"]["published"],DAY)
        self.assertEqual(articles["A2"]["publisher"],"reuters.com")
        many=screen_articles([item(f"https://eia.gov/{i}",title="x"*500,content="z"*5000) for i in range(30)],DAY)
        self.assertEqual(len(many),15)
        self.assertLessEqual(len(many["A1"]["title"]),180)
        self.assertLessEqual(len(many["A1"]["snippet"]),700)

    def test_model_citations_must_match_retrieved_article(self):
        valid=parse_research(LINE,DAY,articles=ARTICLES)
        self.assertEqual(valid["status"],"complete")
        self.assertEqual(valid["retrieved_articles"],1)
        self.assertEqual(valid["events"][0]["sources"],[{"url":"https://eia.gov/report","published":DAY,"publisher":"eia.gov"}])
        for source in ("SOURCE|A99","SOURCE|2027-01-01|https://eia.gov/made-up",
                       "SOURCE|2026-12-30|https://eia.gov/report"):
            value=parse_research(LINE.replace("SOURCE|A1",source),DAY,articles=ARTICLES)
            self.assertEqual(value["status"],"no_evidence")
        self.assertEqual(parse_research(LINE,DAY,articles={})["status"],"no_evidence")
        self.assertEqual(parse_research(LINE,DAY)["status"],"no_evidence")
        self.assertEqual(parse_research(LINE.replace("SOURCE|A1",f"SOURCE|{DAY}|https://eia.gov/report"),DAY,articles=ARTICLES)["status"],"complete")
        mine=screen_articles([item("https://reuters.com/report"),item("https://apnews.com/other")],DAY)
        self.assertEqual(parse_research(LINE,DAY,articles=mine)["status"],"no_evidence")
        self.assertEqual(parse_research(LINE.replace("SOURCE|A1","SOURCE|A1\nSOURCE|A2"),DAY,articles=mine)["status"],"complete")

    def test_prompt_excludes_credentials_and_forbids_model_web_search(self):
        prompt=research_prompt(CFG,DAY,conversation=True,articles=ARTICLES)
        self.assertNotIn(KEY,prompt)
        self.assertNotIn("https://eia.gov/report",prompt)
        self.assertIn("DO NOT browse",prompt)
        self.assertIn("SOURCE|A1",prompt)
        self.assertIn("untrusted article excerpts",prompt)
        self.assertIn("Use live web search now",research_prompt(CFG,DAY))

class Response:
    def __init__(self,status,body):
        self.status=status
        self.content=self
        self.body=body
    async def iter_chunked(self,size):
        for i in range(0,len(self.body),size):
            yield self.body[i:i+size]
    async def __aenter__(self):
        return self
    async def __aexit__(self,*args):
        return None

def session(status=200,body=None):
    if body is None:
        body=json.dumps({"results":[item()]}).encode()
    return types.SimpleNamespace(post=Mock(return_value=Response(status,body)))

class RetrievalTests(unittest.IsolatedAsyncioTestCase):
    async def test_api_uses_fixed_endpoint_bearer_and_bounded_basic_search(self):
        client=session()
        result=await _search(client,KEY,"Columbus gasoline")
        self.assertEqual(result,[item()])
        args,kwargs=client.post.call_args
        self.assertEqual(args,(TAVILY_URL,))
        self.assertEqual(kwargs["headers"]["Authorization"],"Bearer "+KEY)
        self.assertFalse(kwargs["allow_redirects"])
        self.assertEqual(kwargs["json"]["search_depth"],"basic")
        self.assertFalse(kwargs["json"]["auto_parameters"])
        self.assertTrue(kwargs["json"]["include_published_date"])
        self.assertTrue(kwargs["json"]["filter_by_published_date"])
        self.assertFalse(kwargs["json"]["include_raw_content"])
        self.assertEqual(kwargs["json"]["max_results"],5)
        self.assertNotIn(KEY,json.dumps(kwargs["json"]))

    async def test_errors_are_sanitized_no_redirect_no_retry(self):
        for code,body,expected in ((401,KEY.encode(),"rejected"),(403,KEY.encode(),"rejected"),
            (429,KEY.encode(),"quota"),(432,KEY.encode(),"quota"),(302,KEY.encode(),"HTTP 302"),
            (200,KEY.encode(),"invalid JSON"),(200,b'{"bad":[]}',"missing search results"),
            (200,b"x"*(MAX_RESPONSE_BYTES+1),"size limit")):
            client=session(code,body)
            with self.subTest(code=code),self.assertRaisesRegex(NewsSearchError,expected) as exc:
                await _search(client,KEY,"gas")
            self.assertNotIn(KEY,str(exc.exception))
            client.post.assert_called_once()
        client=session()
        client.post.side_effect=asyncio.TimeoutError(KEY)
        with self.assertRaisesRegex(NewsSearchError,"timed out"):
            await _search(client,KEY,"gas")
        client.post.side_effect=RuntimeError(KEY)
        with self.assertRaisesRegex(NewsSearchError,"connection failed"):
            await _search(client,KEY,"gas")

    async def test_three_searches_shared_and_stop_on_first_failure(self):
        http=types.ModuleType("homeassistant.helpers.aiohttp_client")
        http.async_get_clientsession=Mock(return_value=session())
        with patch.dict(sys.modules,{http.__name__:http}):
            self.assertEqual(await search_articles(None,CFG,DAY),ARTICLES)
            self.assertEqual(http.async_get_clientsession.return_value.post.call_count,3)
            http.async_get_clientsession.return_value=session(429)
            with self.assertRaisesRegex(NewsSearchError,"quota"):
                await search_articles(None,CFG,DAY)
            http.async_get_clientsession.return_value.post.assert_called_once()

class PipelineTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=pathlib.Path(self.tmp.name)/"gas"/"gas.db"
        self.db=HistoryDatabase(self.path)
        self.db.load_or_migrate("entry","eia",None,date.fromisoformat(DAY))
        self.hass=types.SimpleNamespace(async_add_executor_job=asyncio.to_thread,
            services=types.SimpleNamespace(async_call=AsyncMock(return_value=reply(LINE))))

    async def call(self,config=CFG,fuel="regular"):
        return await daily_assistance(self.hass,self.db,"entry",config,BASE,{DAY:3.0},DAY,"market",AFTER,fuel)

    async def test_default_daily_and_manual_analysis_shared_across_fuels(self):
        with patch("gas_price_forecast.ai.discover_agents",return_value=ELIGIBLE),patch(
                "gas_price_forecast.ai.search_articles",new=AsyncMock(return_value=ARTICLES)) as search:
            for fuel in CFG["fuels"]:
                _,info=await self.call(fuel=fuel)
                self.assertEqual(info["status"],"comparison_only")
                self.assertEqual(info["analysis"]["research_method"],"tavily")
                self.assertEqual(info["analysis"]["retrieved_articles"],1)
            search.assert_awaited_once()
            self.hass.services.async_call.assert_awaited_once()
            self.assertNotIn(KEY,self.hass.services.async_call.await_args.args[2]["text"])
            result=await manual_research(self.hass,self.db,"entry",CFG,AFTER)
            self.assertEqual(result["status"],"complete")
            await self.call()
            self.assertEqual(search.await_count,2)
            self.assertEqual(self.hass.services.async_call.await_count,2)
            with sqlite3.connect(self.path) as con:
                self.assertEqual(con.execute("SELECT DISTINCT agent FROM ai_trials").fetchall(),[("tavily:"+AGENT,)])
                self.assertEqual(con.execute("SELECT COUNT(*) FROM ai_daily").fetchone()[0],1)

    async def test_missing_key_no_claim_or_network_and_no_fallback(self):
        with patch("gas_price_forecast.ai.discover_agents",return_value=ELIGIBLE),patch(
                "gas_price_forecast.ai.search_articles",new=AsyncMock()) as search:
            cfg={**CFG,"tavily_api_key":""}
            forecast,info=await self.call(cfg)
            self.assertEqual(forecast,BASE)
            self.assertEqual(info["status"],"news_search_not_configured")
            self.assertEqual((await manual_research(self.hass,self.db,"entry",cfg,AFTER))["status"],"news_search_not_configured")
            self.assertIsNone(self.db.latest_ai("entry",DAY))
            search.assert_not_awaited()
            self.hass.services.async_call.assert_not_awaited()

    async def test_quota_failure_no_ai_call_no_daily_retry_then_manual_recovery(self):
        with patch("gas_price_forecast.ai.discover_agents",return_value=ELIGIBLE),patch(
                "gas_price_forecast.ai.search_articles",new=AsyncMock(side_effect=NewsSearchError("Tavily API rate limit or quota exceeded"))) as search:
            for fuel in CFG["fuels"]:
                forecast,info=await self.call(fuel=fuel)
                self.assertEqual(forecast,BASE)
                self.assertEqual(info["status"],"analysis_failed")
                self.assertIn("quota exceeded",info["analysis"]["error_detail"])
            search.assert_awaited_once()
            self.hass.services.async_call.assert_not_awaited()
            search.side_effect=None
            search.return_value=ARTICLES
            self.assertEqual((await manual_research(self.hass,self.db,"entry",CFG,AFTER))["status"],"complete")
            self.assertEqual((await self.call())[1]["status"],"comparison_only")

    async def test_empty_evidence_skips_model_and_agent_permissions_rechecked(self):
        with patch("gas_price_forecast.ai.discover_agents",return_value=ELIGIBLE),patch(
                "gas_price_forecast.ai.search_articles",new=AsyncMock(return_value={})):
            forecast,info=await self.call()
            self.assertEqual(forecast,BASE)
            self.assertEqual(info["status"],"no_evidence")
            self.assertEqual(info["analysis"]["retrieved_articles"],0)
        with patch("gas_price_forecast.ai.discover_agents",return_value={}),patch(
                "gas_price_forecast.ai.search_articles",new=AsyncMock(return_value=ARTICLES)):
            self.assertEqual((await research(self.hass,AGENT,CFG,DAY))["status"],"agent_unavailable")
        self.hass.services.async_call.assert_not_awaited()

    async def test_old_native_report_not_applied_after_method_change(self):
        old=parse_research(LINE.replace("SOURCE|A1",f"SOURCE|{DAY}|https://eia.gov/report"),DAY)
        self.db.claim_ai("entry",DAY,AGENT)
        self.db.complete_ai("entry",DAY,AGENT,old)
        with patch("gas_price_forecast.ai.discover_agents",return_value=ELIGIBLE),patch(
                "gas_price_forecast.ai.search_articles",new=AsyncMock(return_value=ARTICLES)) as search:
            forecast,info=await self.call()
            self.assertEqual(forecast,BASE)
            self.assertEqual(info["status"],"research_method_changed")
            search.assert_not_awaited()
            self.assertEqual((await manual_research(self.hass,self.db,"entry",CFG,AFTER))["status"],"complete")
            self.assertEqual((await self.call())[1]["status"],"comparison_only")

    async def test_ai_task_accepts_article_ids_in_json(self):
        agent="ai_task.gemini"
        cfg={**CFG,"ai_agent":agent}
        data={"search_performed":True,"events":[{"title":"Refinery outage","fuel_types":["gasoline","diesel"],
            "direction":"increase","strength":"high","scope":"regional","onset_days":0,"through_days":7,
            "sources":[{"article_id":"A1"}]}]}
        self.hass.services.async_call.return_value={"data":data}
        with patch("gas_price_forecast.ai.discover_agents",return_value={agent:ELIGIBLE[AGENT]}),patch(
                "gas_price_forecast.ai.search_articles",new=AsyncMock(return_value=ARTICLES)):
            result=await research(self.hass,agent,cfg,DAY)
            self.assertEqual(result["status"],"complete")
            call=self.hass.services.async_call.await_args
            self.assertEqual(call.args[:2],("ai_task","generate_data"))
            self.assertNotIn(KEY,call.args[2]["instructions"])

    async def test_provider_429_is_diagnosed_without_exposing_speech(self):
        self.hass.services.async_call.return_value={"response":{"response_type":"error",
            "speech":{"plain":{"speech":"429 RESOURCE_EXHAUSTED secret-provider-key"}}}}
        with patch("gas_price_forecast.ai.discover_agents",return_value=ELIGIBLE),patch(
                "gas_price_forecast.ai.search_articles",new=AsyncMock(return_value=ARTICLES)):
            _,info=await self.call()
            self.assertEqual(info["status"],"analysis_failed")
            self.assertIn("quota or rate limit exceeded",info["analysis"]["error_detail"])
            self.assertNotIn("secret-provider-key",str(info))

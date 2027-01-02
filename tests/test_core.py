"""Standalone source and forecast tests; run python -m unittest discover -s tests."""
import importlib
import json
import pathlib
import sys
import types
import unittest
from unittest.mock import AsyncMock, patch
import asyncio
from datetime import date,datetime,timedelta,timezone
from math import sin,cos

root=pathlib.Path(__file__).resolve().parents[1]
pkg=types.ModuleType("gas_price_forecast")
pkg.__path__=[str(root/"custom_components/gas_price_forecast")]
sys.modules[pkg.__name__]=pkg
from gas_price_forecast.sources import parse_aaa,parse_eia_daily,parse_eia_weekly,parse_te_history,SourceError
from gas_price_forecast.forecast import forecast,fit,predict,shift
from gas_price_forecast.const import STATES,PADD,DEFAULTS,TREND_STATES,SOURCE_STATUS_STATES
from gas_price_forecast.sources import parse_fred,markets,eia_resilient,parse_eia_api,eia_api,eia_http_detail,parse_fred_api,fred_api,eia_request,probe_eia_api,parse_wpsr_csv,EiaRequestGate,EIA_WPSR_URL,parse_advanced_report,advanced_markets
from gas_price_forecast.engine import active_market,build_forecasts,expected_change,confidence_presentation,refueling_recommendation,next_change_presentation,missing_value_presentation,fuel_storage,ForecastCache,market_for_fuel,fuel_modes,merge_market_observations

class SourcesTest(unittest.TestCase):
    def test_aaa(self):
        table='<table><tr><th></th><th>Regular</th><th>Mid-Grade</th><th>Diesel</th></tr><tr><td>Current Avg.</td><td>$2.94</td><td>$3.45</td><td>N/A</td></tr><tr><td>Yesterday Avg.</td><td>$2.95</td><td>$3.46</td><td>$4.00</td></tr></table>'
        day,areas=parse_aaa('<p>Price as of 12/31/26</p>'+table+'<h3 data-title>Columbus</h3>'+table)
        self.assertEqual(day,"2026-12-31")
        self.assertEqual(areas["Columbus"]["regular"]["current"],2.94)
        self.assertEqual(set(areas["Statewide average"]),{"regular","midgrade"})
        self.assertEqual(set(areas["Columbus"]),{"regular","midgrade"})
    def test_aaa_rejects_missing_date(self):
        with self.assertRaises(SourceError):parse_aaa('<html></html>')
    def test_eia_daily(self):
        table="<table><tr><td>2026 Dec-28 to Jan- 1</td><td>80.1</td><td>81</td><td></td><td>82</td><td></td></tr></table>"
        self.assertEqual(parse_eia_daily(table),{"2026-12-28":80.1,"2026-12-29":81,"2026-12-31":82})
    def test_eia_weekly_nested(self):
        html="<table><tr><td><table><tr><td>2026-Dec</td><td>12/04</td><td>48,581</td><td></td><td></td></tr></table></td></tr></table>"
        self.assertEqual(parse_eia_weekly(html),{"2026-12-04":48581})
    def test_te(self):
        self.assertEqual(parse_te_history([{"Date":"2026-12-31T00:00:00","Close":80.5}]),{"2026-12-31":80.5})
        with self.assertRaises(SourceError):parse_te_history({"error":"invalid"})
    def test_states(self):
        self.assertEqual(len(STATES),51)
        self.assertEqual(set(STATES),set(PADD))

class ForecastTest(unittest.TestCase):
    def test_provisional(self):
        local={"2026-12-31":3,"2026-12-30":2.98,"2026-12-24":2.9}
        p=forecast(local,{},"2026-12-31","eia",.05)
        self.assertEqual(set(p),{"1","3","7","14"})
        for v in p.values():
            self.assertIsNone(v["confidence"])
            self.assertEqual(v["method"],"provisional")
        self.assertEqual(p["14"]["date"],"2027-01-14")
    def test_trained_finite(self):
        start=date(2026,1,1)
        local={(start+timedelta(days=i)).isoformat():3+.15*sin(i/8)+.001*i for i in range(140)}
        oil={(start+timedelta(days=i)).isoformat():80+3*sin(i/8) for i in range(-30,140)}
        outputs=forecast(local,{"oil":oil},max(local),"eia",.05)
        for v in outputs.values():
            self.assertIn(v["method"],("adaptive_ridge","persistence","ensemble"))
            self.assertGreaterEqual(v["confidence"],0)
            self.assertLessEqual(v["confidence"],100)
            self.assertLessEqual(v["low"],v["high"])
            self.assertGreater(v["validation_samples"],0)
    def test_ridge(self):
        rows=[([i],2*i+3) for i in range(1,30)]
        self.assertAlmostEqual(predict(fit(rows,.0001),[30]),63,places=3)
    def test_incremental_ridge_prefix_matches_independent_fits(self):
        from gas_price_forecast.forecast import _PrefixRidge
        rows=[([sin(i/7),float(i%4==0),0.0,i/100],cos(i/5)) for i in range(100)]
        fitter=_PrefixRidge(5)
        for size in (25,47,80,100):
            self.assertEqual(fitter.fit(rows[:size]),fit(rows[:size]))

    def test_future_data_not_used(self):
        local={"2026-12-31":3,"2026-12-24":2.9}
        a=forecast(local,{},"2026-12-31","eia",.05)
        b=forecast({**local,"2027-01-07":8},{"oil":{"2027-01-01":300}},"2026-12-31","eia",.05)
        self.assertEqual(a,b)

class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_fred_fallback_after_eia_error(self):
        with patch("gas_price_forecast.sources.eia",new=AsyncMock(side_effect=SourceError("EIA HTTP 403"))), patch("gas_price_forecast.sources.fetch",new=AsyncMock(return_value="observation_date,DCOILWTICO\n2026-12-29,80.9\n2026-12-30,\n")):
            data,source,warning=await eia_resilient(None,"RWTC",asyncio.to_thread,today=date(2026,12,31))
        self.assertEqual(data,{"2026-12-29":80.9})
        self.assertEqual(source,"EIA via FRED")
        self.assertIn("403",warning)

    async def test_independent_series(self):
        async def mock_eia(session,series,executor,weekly=False,today=None):
            if series=="RWTC":
                return {},None,"oil failed"
            return {"2026-12-29":2.2 if not weekly else 48000},"EIA",None
        with patch("gas_price_forecast.sources.eia_resilient",side_effect=mock_eia):
            r=await markets(None,{**DEFAULTS,"state":"OH"},asyncio.to_thread,today=date(2026,12,31))
        self.assertEqual(set(r["series"]),{"wholesale","supply"})
        self.assertEqual(r["errors"]["oil"],"oil failed")

    async def test_te_failure_does_not_block_regional(self):
        with patch("gas_price_forecast.sources.te_markets",new=AsyncMock(side_effect=SourceError("HTTP 401"))),patch("gas_price_forecast.sources.eia_resilient",new=AsyncMock(return_value=({"2026-12-25":48000},"EIA",None))):
            result=await markets(None,{**DEFAULTS,"state":"OH","provider":"trading_economics"},asyncio.to_thread)
        self.assertIn("supply",result["series"])
        self.assertIn("401",result["errors"]["oil"])

    async def test_trading_economics_history_failures_are_independent(self):
        config={**DEFAULTS,"provider":"trading_economics","state":"OH","regional":False,"wholesale":True}
        now=date(2027,1,1)
        catalog=[{"Name":"Crude Oil","Symbol":"CL:COM"},{"Name":"Gasoline","Symbol":"XB:COM"}]
        with patch("gas_price_forecast.sources.fetch",new=AsyncMock(side_effect=[catalog,SourceError("api.tradingeconomics.com: HTTP 403"),[{"Date":"2027-01-01","Close":2.2}]])) as fetcher:
            result=await markets(None,config,asyncio.to_thread,today=now)
        self.assertEqual(result["series"],{"wholesale":{"2027-01-01":2.2}})
        self.assertEqual(result["sources"],{"wholesale":"Trading Economics"})
        self.assertIn("403",result["errors"]["oil"])
        self.assertEqual(fetcher.await_args.kwargs["json"],True)
        self.assertEqual(fetcher.await_args.args[2]["d2"],now.isoformat())

    async def test_trading_economics_rejects_path_like_symbols_and_defers_after_rate_limit(self):
        config={**DEFAULTS,"provider":"trading_economics","state":"OH","regional":False,"wholesale":True}
        now=date(2027,1,1)
        catalog=[{"Name":"Crude Oil","Symbol":".."},{"Name":"Gasoline","Symbol":"XB:COM"}]
        with patch("gas_price_forecast.sources.fetch",new=AsyncMock(side_effect=[catalog,[{"Date":"2027-01-01","Close":2.2}]])) as fetcher:
            result=await markets(None,config,asyncio.to_thread,today=now)
        self.assertEqual(fetcher.await_count,2)
        self.assertEqual(result["series"],{"wholesale":{"2027-01-01":2.2}})
        self.assertIn("symbol",result["errors"]["oil"])
        catalog[0]["Symbol"]="CL:COM"
        with patch("gas_price_forecast.sources.fetch",new=AsyncMock(side_effect=[catalog,SourceError("api.tradingeconomics.com: HTTP 429")])) as fetcher:
            result=await markets(None,config,asyncio.to_thread,today=now)
        self.assertEqual(fetcher.await_count,2)
        self.assertIn("deferred",result["errors"]["wholesale"])

    async def test_market_child_cancellation_propagates(self):
        with patch("gas_price_forecast.sources.eia_resilient",new=AsyncMock(side_effect=asyncio.CancelledError)):
            with self.assertRaises(asyncio.CancelledError):
                await markets(None,{**DEFAULTS,"state":"OH"},asyncio.to_thread,today=date(2027,1,1))

    async def test_both_endpoints_fail(self):
        with patch("gas_price_forecast.sources.eia",new=AsyncMock(side_effect=SourceError("HTTP 403"))),patch("gas_price_forecast.sources.fetch",new=AsyncMock(side_effect=SourceError("timeout"))):
            data,source,warning=await eia_resilient(None,"RWTC",asyncio.to_thread,today=date(2026,12,31))
        self.assertEqual(data,{})
        self.assertIsNone(source)
        self.assertIn("403",warning)
        self.assertIn("timeout",warning)

    def test_market_outage_produces_local_only_forecast(self):
        latest,active,states,mode=active_market({},DEFAULTS,"2026-12-31",{})
        self.assertEqual(mode,"local_only")
        self.assertEqual(states["oil"],"missing")
        local={"regular":{"2026-12-31":3,"2026-12-30":2.98,"2026-12-24":2.9}}
        predictions=build_forecasts(local,active,"2026-12-31",DEFAULTS,mode)["regular"]
        self.assertEqual(len(predictions),4)
        self.assertTrue(all(p["method"]=="provisional" and p["data_mode"]=="local_only" and p["confidence"] is None for p in predictions.values()))

    def test_stale_oil_not_used(self):
        market={"oil":{"2026-12-01":80},"wholesale":{"2026-12-29":2.2}}
        latest,active,states,mode=active_market(market,DEFAULTS,"2026-12-31",{})
        self.assertEqual(mode,"partial_market")
        self.assertEqual(states["oil"],"stale")
        self.assertNotIn("oil",active)
        self.assertIn("wholesale",active)

    def test_market_ready(self):
        market={"oil":{"2026-12-29":80.9},"wholesale":{"2026-12-29":2.225},"supply":{"2026-12-25":48831}}
        latest,active,states,mode=active_market(market,DEFAULTS,"2026-12-31",{"oil":"EIA via FRED"})
        self.assertEqual(mode,"market")
        self.assertTrue(all(v=="available" for v in states.values()))
        self.assertEqual(latest["oil"]["source"],"EIA via FRED")

class EIAApiTests(unittest.IsolatedAsyncioTestCase):
    def test_api_response_validation(self):
        response={"response":{"data":[{"period":"2026-12-29","series":"RWTC","value":"80.9"},{"period":"2026-12-30","series":"RWTC","value":None},{"period":"2027-01-01","series":"RWTC","value":"85"},{"period":"2026-12-28","series":"OTHER","value":"1"}]}}
        self.assertEqual(parse_eia_api(response,"RWTC",date(2026,12,31)),{"2026-12-29":80.9})
        with self.assertRaises(SourceError) as e:
            parse_eia_api({"error":"private credential example"},"RWTC",date(2026,12,31))
        self.assertNotIn("private",str(e.exception))

    async def test_api_endpoint_uses_key_and_weekly_series(self):
        with patch("gas_price_forecast.sources.fetch",new=AsyncMock(return_value={"response":{"data":[{"period":"2026-12-25","series":"WGTSTP21","value":48831}]}})) as fetch:
            result=await eia_api(None,"WGTSTP21",asyncio.to_thread,"test-key",True,date(2026,12,31))
            args=fetch.await_args.args
            self.assertEqual(args[1],"https://api.eia.gov/v2/seriesid/PET.WGTSTP21.W")
            self.assertEqual(args[2],{"api_key":"test-key","length":70})
        self.assertEqual(result,{"2026-12-25":48831})

    async def test_minimal_daily_request_user_response(self):
        response={"response":{"total":10324,"dateFormat":"YYYY-MM-DD","frequency":"daily","data":[{"period":"2026-12-29","series":"RWTC","value":80.9,"units":"$/BBL"}]},"request":{"command":"/v2/seriesid/PET.RWTC.D","params":{"sort":[{"column":"period","direction":"desc"}]}}}
        with patch("gas_price_forecast.sources.fetch",new=AsyncMock(return_value=response)) as fetch:
            result=await eia_api(None,"RWTC",asyncio.to_thread,"test-key",False,date(2026,12,31))
            self.assertEqual(fetch.await_args.args[2],{"api_key":"test-key","length":350})
        self.assertEqual(result,{"2026-12-29":80.9})

    def test_sanitized_error_categories(self):
        self.assertEqual(eia_http_detail(b'{"error":{"code":"API_KEY_INVALID","message":"test-key"}}',"application/json"),"API_KEY_INVALID")
        self.assertEqual(eia_http_detail(b'{"error":{"code":"secret-example","message":"test-key"}}',"application/json"),"JSON error (no recognized API error code)")
        self.assertEqual(eia_http_detail(b'<html>test-key</html>',"text/html"),"HTML denial page (not an API key error response)")
        self.assertNotIn("test-key",eia_http_detail(b'test-key',"text/plain"))

    async def test_api_takes_precedence(self):
        with patch("gas_price_forecast.sources.eia_api",new=AsyncMock(return_value={"2026-12-29":80.9})) as api, patch("gas_price_forecast.sources.eia",new=AsyncMock()) as web:
            data,label,warning=await eia_resilient(None,"RWTC",asyncio.to_thread,today=date(2026,12,31),eia_key="test-key")
            api.assert_awaited_once()
            web.assert_not_awaited()
        self.assertEqual(label,"EIA API")
        self.assertIsNone(warning)

    async def test_bounded_fred_and_no_key_disclosure(self):
        with patch("gas_price_forecast.sources.eia_api",new=AsyncMock(side_effect=SourceError("api.eia.gov: HTTP 403"))),patch("gas_price_forecast.sources.fetch",new=AsyncMock(return_value="observation_date,DCOILWTICO\n2026-12-29,80.9\n")) as fetch:
            data,label,warning=await eia_resilient(None,"RWTC",asyncio.to_thread,today=date(2026,12,31),eia_key="test-key")
            args=fetch.await_args.args
            self.assertNotIn("api_key",args[2])
            self.assertEqual(args[2]["coed"],"2026-12-31")
            self.assertEqual(args[2]["cosd"],"2025-10-07")
            self.assertEqual(fetch.await_args.kwargs["timeout"],40)
        self.assertEqual(label,"EIA via FRED")
        self.assertNotIn("test-key",warning)

    async def test_no_repeat_forbidden_stock_website(self):
        with patch("gas_price_forecast.sources.eia",new=AsyncMock(side_effect=SourceError("www.eia.gov: HTTP 403"))),patch("gas_price_forecast.sources.fetch",new=AsyncMock(side_effect=SourceError("ir.eia.gov: HTTP 403"))) as fallback:
            data,label,warning=await eia_resilient(None,"WGTSTP21",asyncio.to_thread,weekly=True,today=date(2026,12,31))
            fallback.assert_awaited_once()
            self.assertEqual(fallback.await_args.args[1],EIA_WPSR_URL)
        self.assertEqual(data,{})
        self.assertIn("www.eia.gov: HTTP 403",warning)
        self.assertIn("ir.eia.gov: HTTP 403",warning)

class FREDApiTests(unittest.IsolatedAsyncioTestCase):
    def test_parse_fred_api(self):
        rows = {"observations":[{"date":"2026-12-29","value":"80.90"},
            {"date":"2026-12-30","value":"."},{"date":"2027-01-01","value":"123"},
            {"date":"2024-12-30","value":"50"},{"date":"bad","value":"90"},
            {"date":"2026-12-28","value":"NaN"}]}
        self.assertEqual(parse_fred_api(rows,date(2026,12,31)),{"2026-12-29":80.9})
        with self.assertRaises(SourceError) as e:
            parse_fred_api({"error_message":"secret-test"},date(2026,12,31))
        self.assertNotIn("secret-test",str(e.exception))

    async def test_fred_api_uses_correct_endpoint_and_symbol(self):
        with patch("gas_price_forecast.sources.fetch",new=AsyncMock(return_value={"observations":[{"date":"2026-12-29","value":"2.25"}]})) as fetch:
            data=await fred_api(None,"EER_EPMRU_PF4_Y35NY_DPG",asyncio.to_thread,"fred-test-key",date(2026,12,31))
            args=fetch.await_args.args
            self.assertEqual(args[1],"https://api.stlouisfed.org/fred/series/observations")
            self.assertEqual(args[2],{"series_id":"DGASNYH","api_key":"fred-test-key","file_type":"json","observation_start":"2025-10-07","observation_end":"2026-12-31"})
        self.assertEqual(data,{"2026-12-29":2.25})

    async def test_fred_primary_two_spot_series_independent_of_inventory(self):
        with patch("gas_price_forecast.sources.fred_api",new=AsyncMock(return_value={"2026-12-29":80.9})) as fred, patch("gas_price_forecast.sources.eia_api",new=AsyncMock(side_effect=SourceError("api.eia.gov: HTTP 403"))) as eia:
            r=await markets(None,{**DEFAULTS,"state":"OH","provider":"fred","fred_api_key":"fred-test","eia_api_key":"eia-test"},asyncio.to_thread,date(2026,12,31))
            self.assertEqual(fred.await_count,2)
            eia.assert_awaited_once()
            self.assertEqual(eia.await_args.args[1],"WGTSTP21")
        self.assertEqual(r["sources"],{"oil":"FRED API","wholesale":"FRED API"})
        self.assertIn("403",r["errors"]["supply"])

    async def test_fred_fallback_after_eia_denial(self):
        with patch("gas_price_forecast.sources.eia_api",new=AsyncMock(side_effect=SourceError("api.eia.gov: HTTP 403"))), patch("gas_price_forecast.sources.fred_api",new=AsyncMock(return_value={"2026-12-29":80.9})), patch("gas_price_forecast.sources.fetch",new=AsyncMock()) as csv:
            data,label,warning=await eia_resilient(None,"RWTC",asyncio.to_thread,today=date(2026,12,31),eia_key="eia-test",fred_key="fred-test")
            csv.assert_not_awaited()
        self.assertEqual(label,"FRED API")
        self.assertIn("403",warning)

    async def test_eia_fallback_after_fred_error(self):
        with patch("gas_price_forecast.sources.fred_api",new=AsyncMock(side_effect=SourceError("api.stlouisfed.org: HTTP 400"))), patch("gas_price_forecast.sources.eia_api",new=AsyncMock(return_value={"2026-12-29":80.9})):
            data,label,warning=await eia_resilient(None,"RWTC",asyncio.to_thread,today=date(2026,12,31),eia_key="eia-test",fred_key="fred-test",prefer_fred=True)
        self.assertEqual(label,"EIA API")
        self.assertIn("400",warning)

    def test_fred_model_lag_matches_eia(self):
        local={"2026-12-31":3,"2026-12-30":2.98,"2026-12-24":2.9}
        market={"oil":{"2026-12-28":80.9,"2026-12-30":100}}
        self.assertEqual(forecast(local,market,"2026-12-31","eia",.05),forecast(local,market,"2026-12-31","fred",.05))

class EIADiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    def test_native_api_route(self):
        url,p=eia_request("RWTC",route="native",length=1)
        self.assertEqual(url,"https://api.eia.gov/v2/petroleum/pri/spt/data/")
        self.assertEqual(p,{"frequency":"daily","data[0]":"value","facets[series][]":"RWTC","sort[0][column]":"period","sort[0][direction]":"desc","length":1})
        url,p=eia_request("WGTSTP21",weekly=True,route="native")
        self.assertEqual(url,"https://api.eia.gov/v2/petroleum/stoc/wstk/data/")
        self.assertEqual(p["frequency"],"weekly")
        self.assertEqual(p["facets[series][]"],"WGTSTP21")

    async def test_ui_connection_uses_single_observation(self):
        with patch("gas_price_forecast.sources.fetch",new=AsyncMock(return_value={"response":{"data":[{"series":"RWTC","period":"2026-12-29","value":"80.9"}]}})) as fetch:
            r=await probe_eia_api(None,asyncio.to_thread,"test-key","native",date(2026,12,31))
            self.assertEqual(fetch.await_args.args[2]["length"],1)
        self.assertEqual(r,{"status":"connected","route":"native","observation_date":"2026-12-29","value":80.9})
        self.assertNotIn("test-key",str(r))

    async def test_ui_connection_missing_key_and_denial(self):
        with patch("gas_price_forecast.sources.eia_api",new=AsyncMock(side_effect=SourceError("api.eia.gov: HTTP 403"))) as api:
            self.assertEqual((await probe_eia_api(None,asyncio.to_thread,"","legacy"))["status"],"no_api_key")
            api.assert_not_awaited()
            r=await probe_eia_api(None,asyncio.to_thread,"test-key","legacy")
        self.assertEqual(r,{"status":"failed","route":"legacy","error":"api.eia.gov: HTTP 403"})

    async def test_gate_defers_after_403(self):
        gate=EiaRequestGate()
        with patch("gas_price_forecast.sources.eia_api",new=AsyncMock(side_effect=SourceError("api.eia.gov: HTTP 403 (HTML denial page)"))) as api:
            for series,weekly in (("RWTC",False),("WGTSTP21",True)):
                with self.assertRaises(SourceError):
                    await gate.call(None,series,asyncio.to_thread,"test-key",weekly,date(2026,12,31),"native")
            api.assert_awaited_once()

    async def test_gate_defers_after_unauthorized_and_rate_limit(self):
        for code in (401,429):
            gate=EiaRequestGate()
            with patch("gas_price_forecast.sources.eia_api",new=AsyncMock(side_effect=SourceError(f"api.eia.gov: HTTP {code}"))) as api:
                for series in ("RWTC","EER_EPMRU_PF4_Y35NY_DPG"):
                    with self.assertRaises(SourceError):
                        await gate.call(None,series,asyncio.to_thread,"mock-key",False,date(2027,1,1),"native")
                api.assert_awaited_once()

    def test_wpsr_exact_weekly_stock_series(self):
        csv="Release_Date,Date,Description,Sourcekey,Frequency,Value,Units,Suppression_Flag\n2026-12-30,2026-12-25,Midwest,WGTSTP21,Weekly,48831.0,thousand barrels,\n2026-12-30,2026-12-25,Midwest,WGTSTP21,4-Week,49092.0,thousand barrels,\n2026-12-30,2026-12-25,Other,WGTSTP31,Weekly,99999,thousand barrels,\n2026-12-30,2026-12-26,Midwest,WGTSTP21,Weekly,123,thousand barrels per day,\n2026-12-30,2026-12-24,Midwest,WGTSTP21,Weekly,1,thousand barrels,-\n"
        self.assertEqual(parse_wpsr_csv(csv,"WGTSTP21",date(2026,12,31)),{"2026-12-25":48831})
        with self.assertRaises(SourceError):parse_wpsr_csv(csv,"WGTSTP51",date(2026,12,31))

    def test_weekly_stocks_reject_unpublished_observations(self):
        csv="Release_Date,Date,Sourcekey,Frequency,Value,Units,Suppression_Flag\n2027-01-02,2026-12-25,WGTSTP21,Weekly,49000,thousand barrels,\n2026-12-30,2026-12-18,WGTSTP21,Weekly,48000,thousand barrels,\n"
        self.assertEqual(parse_wpsr_csv(csv,"WGTSTP21",date(2026,12,31)),{"2026-12-18":48000})

    async def test_weekly_report_fallback_after_api_denial_without_key(self):
        csv="Release_Date,Date,Description,Sourcekey,Frequency,Value,Units,Suppression_Flag\n2026-12-30,2026-12-25,Midwest,WGTSTP21,Weekly,48831.0,thousand barrels,\n"
        with patch("gas_price_forecast.sources.eia_api",new=AsyncMock(side_effect=SourceError("api.eia.gov: HTTP 403"))),patch("gas_price_forecast.sources.fetch",new=AsyncMock(return_value=csv)) as fetch:
            data,label,warning=await eia_resilient(None,"WGTSTP21",asyncio.to_thread,weekly=True,today=date(2026,12,31),eia_key="test-key")
            self.assertEqual(fetch.await_args.args[1],EIA_WPSR_URL)
            self.assertNotIn("test-key",str(fetch.await_args))
        self.assertEqual(data,{"2026-12-25":48831})
        self.assertEqual(label,"EIA weekly petroleum report")
        self.assertIn("403",warning)

class ExpectedChangeTests(unittest.TestCase):
    def test_earliest_increase_wins_over_later_decrease(self):
        predictions={"1":{"trend":"stable"},"3":{"trend":"rising","change":.1},"7":{"trend":"falling"},"14":{"trend":"falling"}}
        self.assertEqual(expected_change(predictions),("Increase",3,predictions["3"]))

    def test_earliest_decrease_wins_over_later_increase(self):
        predictions={"1":{"trend":"falling"},"3":{"trend":"rising"},"7":{"trend":"stable"},"14":{"trend":"stable"}}
        self.assertEqual(expected_change(predictions),("Decrease",1,predictions["1"]))

    def test_all_horizons_stable(self):
        predictions={str(h):{"trend":"stable"} for h in (1,3,7,14)}
        self.assertEqual(expected_change(predictions),("No Change",14,predictions["14"]))

    def test_missing_or_incomplete_forecast(self):
        self.assertEqual(expected_change({}),(None,None,{}))
        self.assertEqual(expected_change({"1":{"trend":"stable"}}),(None,None,{}))

class MissingValuePresentationTests(unittest.TestCase):
    def test_only_explicit_insufficient_history_replaces_missing_value(self):
        self.assertEqual(missing_value_presentation(None,"insufficient_history"),"Collecting data")
        for reason in (None,"forecast_missing","market_data_unavailable","unvalidated","no_increase_predicted"):
            self.assertIsNone(missing_value_presentation(None,reason))
        for value in (0,0.0,3.25,-.13,"stable",date(2027,1,1)):
            self.assertEqual(missing_value_presentation(value,"insufficient_history"),value)

    def test_expected_change_collecting_only_when_direction_is_missing(self):
        p={"1":{"confidence_reason":"insufficient_history"}}
        self.assertEqual(expected_change(p),("Collecting data",None,p["1"]))
        p["1"]["trend"]="rising"
        self.assertEqual(expected_change(p)[0],"Increase")
        p["1"]={"confidence_reason":"market_data_unavailable"}
        self.assertIsNone(expected_change(p)[0])

    def test_increase_reason_is_independent_of_action_and_only_future_forecasts(self):
        p={"1":{"date":"2027-01-01","trend":"falling","change":-.1,"confidence":80,"method":"ensemble"},
           "7":{"date":"2027-01-07","trend":"stable","confidence_reason":"insufficient_history"}}
        result=refueling_recommendation(p,"2026-12-31")
        self.assertEqual(result["action"],"Wait")
        self.assertEqual(result["increase_reason"],"insufficient_history")
        self.assertIsNone(result["days_until_increase"])
        self.assertIsNone(result["expected_increase"])
        p["7"].update(trend="rising",change=.12)
        result=refueling_recommendation(p,"2026-12-31")
        self.assertEqual((result["days_until_increase"],result["expected_increase"],result["increase_reason"]),(7,.12,None))
        p["7"].update(trend="stable",confidence_reason="market_data_unavailable")
        self.assertEqual(refueling_recommendation(p,"2026-12-31")["increase_reason"],"no_increase_predicted")
        self.assertEqual(refueling_recommendation(p,"2027-01-08")["increase_reason"],"forecast_missing")


class PerformanceRegressionTests(unittest.TestCase):
    def test_finite_but_impossible_source_numbers_are_rejected(self):
        from gas_price_forecast.sources import number
        for value in ("1e308","-1e308","NaN","Infinity","-Infinity","1e13"):
            self.assertIsNone(number(value))
        self.assertEqual(number("-37.63"),-37.63)
        self.assertEqual(number("1,234,567"),1234567.)

    def test_holiday_cache_matches_previous_calendar_across_year_boundaries(self):
        from gas_price_forecast.forecast import _near_holiday
        for day,expected in (("2026-12-28",True),("2026-12-29",True),("2027-01-04",True),
                             ("2027-01-05",False),("2027-07-04",True),("2027-11-25",True),
                             ("2027-04-20",False)):
            self.assertEqual(_near_holiday(date.fromisoformat(day)),expected)
        before=_near_holiday.cache_info().hits
        _near_holiday(date(2027,7,4))
        self.assertEqual(_near_holiday.cache_info().hits,before+1)

    def test_malformed_aaa_publication_date_is_source_error(self):
        for invalid in ("2/30/26","13/1/2026","0/1/26"):
            with self.assertRaisesRegex(SourceError,"AAA publication date invalid"):
                parse_aaa(f"<p>Price as of {invalid}</p>")

    def test_cache_reuses_only_identical_inputs_and_does_not_alias(self):
        day="2026-12-31"
        h={"regular":{day:3.0}}
        market={"oil":{day:80.0}}
        cfg=dict(DEFAULTS)
        perf={"regular":{"7":{"validated_count":0}}}
        cache=ForecastCache()
        original=build_forecasts(h,market,day,cfg,"market",perf)
        with patch("gas_price_forecast.engine.build_forecasts",wraps=build_forecasts) as build:
            first=cache.build(h,market,day,cfg,"market",perf)
            self.assertEqual(first,original)
            first["regular"]["7"]["price"]=99
            second=cache.build(h,market,day,cfg,"market",perf)
            self.assertEqual(second,original)
            second["regular"]["7"]["price"]=88
            self.assertEqual(cache.build(h,market,day,cfg,"market",perf),original)
            self.assertEqual(build.call_count,1)
            h["regular"][day]=3.20
            self.assertEqual(cache.build(h,market,day,cfg,"market",perf),build_forecasts(h,market,day,cfg,"market",perf))
            market["oil"][day]=81.0
            cache.build(h,market,day,cfg,"market",perf)
            cfg["threshold"]=.10
            cache.build(h,market,day,cfg,"market",perf)
            cfg["provider"]="fred"
            cache.build(h,market,day,cfg,"market",perf)
            cache.build(h,market,day,cfg,"local_only",perf)
            perf["regular"]["7"]["validated_count"]=12
            cache.build(h,market,day,cfg,"local_only",perf)
            cache.build(h,market,"2027-01-01",cfg,"local_only",perf)
            self.assertEqual(build.call_count,8)
            self.assertEqual(cache.build(h,market,"2027-01-01",cfg,"local_only",perf),{})
            self.assertEqual(build.call_count,8)

    def test_provisional_skips_unused_training_features(self):
        start=date(2026,1,1)
        local={(start+timedelta(days=i)).isoformat():3.1+.1*sin(i/8) for i in range(120)}
        with patch("gas_price_forecast.forecast.features",side_effect=AssertionError("not needed")),patch("gas_price_forecast.forecast.fit",side_effect=AssertionError("not needed")):
            results=forecast(local,{},max(local),"eia",.05,force_provisional=True)
        self.assertEqual(set(results),{"1","3","7","14"})
        for pred in results.values():
            self.assertEqual(pred["method"],"provisional")
            self.assertIsNone(pred["confidence"])
            self.assertGreater(pred["training_samples"],35)
            self.assertEqual(pred["confidence_reason"],"market_data_unavailable")

    def test_older_fallback_does_not_relabel_latest_cached_observation(self):
        market={"oil":{"2026-12-30":80.0}}
        sources={"oil":"EIA API"}
        merge_market_observations(market,sources,{"series":{"oil":{"2026-12-29":79.0}},"sources":{"oil":"FRED API"}})
        self.assertEqual(market["oil"],{"2026-12-29":79.0,"2026-12-30":80.0})
        self.assertEqual(sources["oil"],"EIA API")
        merge_market_observations(market,sources,{"series":{"oil":{"2026-12-31":81.0}},"sources":{"oil":"FRED API"}})
        self.assertEqual(sources["oil"],"FRED API")
        self.assertEqual(active_market(market,DEFAULTS,"2026-12-31",sources)[0]["oil"],{"date":"2026-12-31","value":81.0,"source":"FRED API"})

    def test_model_coverage_threshold_unchanged(self):
        from gas_price_forecast.learning import choose_weights
        # 3 of 5 samples meet the existing 60% inclusion threshold.
        rows=[({"persistence":0.0,"momentum":1.0,**({"ridge":1.0} if i<3 else {})},1.0) for i in range(5)]
        self.assertIn("ridge",choose_weights(rows))
        rows[2][0].pop("ridge")
        self.assertNotIn("ridge",choose_weights(rows))


class MultiFuelTests(unittest.TestCase):
    def test_aaa_uses_actual_columns_including_missing_regular(self):
        table='<table><tr><th></th><th>Premium</th><th>Regular</th><th>Diesel</th><th>Mid</th></tr><tr><td>Current Avg.</td><td>$3.84</td><td>$2.94</td><td>$3.99</td><td>$3.40</td></tr><tr><td>Yesterday Avg.</td><td>$3.80</td><td>$2.95</td><td>N/A</td><td>$3.38</td></tr></table>'
        no_regular='<table><tr><th></th><th>Regular</th><th>Premium</th></tr><tr><td>Current Avg.</td><td>N/A</td><td>$3.45</td></tr></table>'
        _,areas=parse_aaa('<p>Price as of 12/31/26</p>'+table+'<h3 data-title>Missing Regular</h3>'+no_regular)
        statewide=areas["Statewide average"]
        self.assertEqual({f:p["current"] for f,p in statewide.items()},{"regular":2.94,"midgrade":3.40,"premium":3.84,"diesel":3.99})
        self.assertNotIn("yesterday",statewide["diesel"])
        self.assertEqual(areas["Missing Regular"],{"premium":{"current":3.45}})

    def test_legacy_storage_retains_all_supported_grades_and_market(self):
        regular={"2026-12-31":3.0}
        other={"2026-12-31":4.0}
        record={"fuel":"regular","origin":"2026-12-31","horizon":"7"}
        saved={"history":{"regular":regular,"premium":other,"electric":other},"observed":{"regular":regular,"diesel":other},
               "cached":{"day":"2026-12-31","prices":{"regular":{"current":3},"midgrade":{"current":3.5}}},
               "forecast_ledger":{"regular:2026-12-31:7":record,"premium:2026-12-31:7":{"fuel":"premium"}},
               "market":{"oil":{"2026-12-30":80}},"provider":"eia","advanced_checked":"2026-12-31"}
        cleaned=fuel_storage(saved)
        self.assertEqual(cleaned["history"],{"regular":regular,"premium":other})
        self.assertEqual(cleaned["observed"],saved["observed"])
        self.assertEqual(cleaned["cached"],saved["cached"])
        self.assertEqual(cleaned["forecast_ledger"],saved["forecast_ledger"])
        self.assertEqual(cleaned["market"],saved["market"])
        self.assertEqual(cleaned["provider"],saved["provider"])
        self.assertEqual(fuel_storage(cleaned),cleaned)
        self.assertEqual(fuel_storage({"cached":{"day":"2026-12-31","prices":{"premium":{"current":4}}}})["cached"]["prices"]["premium"]["current"],4)

    def test_forecasts_selected_grades_only_and_independent_prices(self):
        day="2026-12-31"
        history={"regular":{day:3},"premium":{day:4},"midgrade":{day:3.5},"diesel":{day:4.5}}
        result=build_forecasts(history,{},day,{**DEFAULTS,"fuels":["premium","diesel"]})
        self.assertEqual(set(result),{"premium","diesel"})
        self.assertEqual(result["premium"]["7"]["price"],4)
        self.assertEqual(result["diesel"]["7"]["price"],4.5)
        self.assertEqual(build_forecasts({"premium":{day:4}}, {},day,DEFAULTS),{})

    def test_ledger_scores_each_fuel_only_against_its_own_actual(self):
        from gas_price_forecast.learning import record_forecasts,evaluate_ledger
        day="2026-12-31"
        pred={"7":{"date":"2027-01-07","change":.15,"method":"provisional"}}
        prep={"regular":pred,"premium":pred,"diesel":pred}
        observed={"regular":{day:3},"premium":{day:4},"diesel":{day:5}}
        ledger=record_forecasts({},prep,observed,day,"market",.05,day,"eia")
        self.assertEqual(set(ledger),{f"{f}:{day}:7" for f in prep})
        observed["premium"]["2027-01-07"]=3.80
        observed["diesel"]["2027-01-07"]=5.30
        scored=record_forecasts(ledger,{},observed,"2027-01-07","market",.05,"2027-01-07","eia")
        self.assertIsNone(scored[f"regular:{day}:7"]["actual_change"])
        self.assertEqual(scored[f"premium:{day}:7"]["actual_change"],-.2)
        self.assertEqual(scored[f"diesel:{day}:7"]["actual_change"],.3)
        self.assertEqual(set(evaluate_ledger(scored,"2027-01-07","eia","market",.05)),{"premium","diesel"})

    def test_diesel_market_isolation(self):
        day="2026-12-31"
        market={k:{day:v} for k,v in {"wholesale":2.1,"supply":30000,"diesel_wholesale":3.1,"diesel_supply":25000,
                                    "regional_price":2.99,"refinery_utilization":90,"gasoline_demand":8000}.items()}
        cfg={**DEFAULTS,"fuels":["regular","diesel"]}
        _,active,states,_=active_market(market,cfg,day,{})
        diesel=market_for_fuel(active,"diesel")
        self.assertEqual(diesel["wholesale"],market["diesel_wholesale"])
        self.assertEqual(diesel["supply"],market["diesel_supply"])
        self.assertNotIn("regional_price",diesel)
        self.assertNotIn("gasoline_demand",diesel)
        self.assertEqual(fuel_modes(active,cfg),{"regular":"partial_market","diesel":"partial_market"})
        self.assertEqual(fuel_modes({"diesel_wholesale":market["diesel_wholesale"]},cfg),{"regular":"local_only","diesel":"partial_market"})


class MultiFuelMarketTests(unittest.IsolatedAsyncioTestCase):
    async def test_diesel_only_fetches_diesel_benchmarks(self):
        async def fake(session,series,executor,**kwargs):
            return {"2026-12-31":1.0},"EIA",None
        with patch("gas_price_forecast.sources.eia_resilient",new=AsyncMock(side_effect=fake)) as fetch:
            result=await markets(None,{**DEFAULTS,"state":"OH","fuels":["diesel"]},asyncio.to_thread,date(2026,12,31))
        self.assertEqual(set(result["series"]),{"oil","diesel_wholesale","diesel_supply"})
        self.assertEqual({c.args[1] for c in fetch.await_args_list},{"RWTC","EER_EPD2DXL0_PF4_Y35NY_DPG","WDISTP21"})
        with patch("gas_price_forecast.sources.eia_resilient",new=AsyncMock(side_effect=fake)) as fetch:
            result=await markets(None,{**DEFAULTS,"state":"OH","fuels":["regular","midgrade","premium","diesel"]},asyncio.to_thread,date(2026,12,31))
        self.assertEqual(fetch.await_count,5)
        self.assertEqual(set(result["series"]),{"oil","wholesale","supply","diesel_wholesale","diesel_supply"})


class RegularUpgradeTests(unittest.IsolatedAsyncioTestCase):
    async def test_entry_migration_and_registry_cleanup(self):
        from unittest.mock import Mock
        home=types.ModuleType("homeassistant")
        ha_const=types.ModuleType("homeassistant.const")
        ha_const.Platform=types.SimpleNamespace(SENSOR="sensor",BUTTON="button")
        helpers=types.ModuleType("homeassistant.helpers")
        registry=types.SimpleNamespace(async_remove=Mock())
        def row(key,domain="sensor",platform="gas_price_forecast"):
            return types.SimpleNamespace(unique_id=f"entry_{key}",domain=domain,entity_id=f"{domain}.{key}",platform=platform)
        old=[row("regular_price"),row("regular_change_7"),row("regular_alert_rising","binary_sensor"),
             row("premium_price"),row("midgrade_alert_falling","binary_sensor"),row("diesel_price"),
             row("action"),row("eia_test","button"),row("ai_request","button"),row("database_size"),row("ai_assisted_predictions"),
             row("last_successful_ai_assisted_update"),row("ai_source"),row("unrelated",platform="other")]
        helpers.entity_registry=types.SimpleNamespace(async_get=lambda hass:registry,async_entries_for_config_entry=lambda r,k:old)
        coordinator=types.ModuleType("gas_price_forecast.coordinator")
        coordinator.GasCoordinator=Mock(return_value=types.SimpleNamespace(async_load=AsyncMock(),async_config_entry_first_refresh=AsyncMock(),start_ai_schedule=Mock()))
        with patch.dict(sys.modules,{"homeassistant":home,"homeassistant.const":ha_const,"homeassistant.helpers":helpers,"gas_price_forecast.coordinator":coordinator}):
            spec=importlib.util.spec_from_file_location("gas_price_forecast.integration_test",root/"custom_components/gas_price_forecast/__init__.py")
            spec.submodule_search_locations=None
            module=importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            entry=types.SimpleNamespace(version=1,entry_id="entry",data={"state":"OH","fuels":["premium"],"provider":"fred"},options={"fuels":["diesel"],"threshold":.08,"ai_agent":"legacy","ai_time":"12:30:00","ai_search_method":"agent_search"},async_on_unload=Mock(),add_update_listener=Mock())
            config_entries=types.SimpleNamespace(async_update_entry=Mock(),async_forward_entry_setups=AsyncMock())
            hass=types.SimpleNamespace(config_entries=config_entries,data={})
            self.assertTrue(await module.async_migrate_entry(hass,entry))
            config_entries.async_update_entry.assert_called_once_with(entry,version=4,data={"state":"OH","provider":"fred","fuels":["premium"]},options={"threshold":.08,"fuels":["diesel"]})
            self.assertTrue(await module.async_setup_entry(hass,entry))
            config_entries.async_forward_entry_setups.assert_awaited_once_with(entry,["sensor","button"])
            self.assertEqual({c.args[0] for c in registry.async_remove.call_args_list},{"sensor.regular_price","sensor.regular_change_7","binary_sensor.regular_alert_rising","sensor.premium_price","binary_sensor.midgrade_alert_falling","sensor.action"})


class StateDisplayTests(unittest.TestCase):
    def test_text_state_display_translations(self):
        for filename in ("strings.json","translations/en.json"):
            data=json.loads((root/"custom_components/gas_price_forecast"/filename).read_text())
            sensors=data["entity"]["sensor"]
            for key, states in (("price_trend",TREND_STATES),("source_status",SOURCE_STATUS_STATES)):
                labels=sensors[key]["state"]
                self.assertEqual(set(labels),set(states))
                self.assertTrue(all(label[0].isupper() for label in labels.values()))
                self.assertTrue(all("_" not in label for label in labels.values()))

class ConfidencePresentationTests(unittest.TestCase):
    def test_collecting_data_for_insufficient_history(self):
        local={"2026-12-31":3,"2026-12-30":2.98,"2026-12-24":2.9}
        for forced in (False,True):
            predictions=forecast(local,{},max(local),"eia",.05,force_provisional=forced)
            for p in predictions.values():
                self.assertEqual(p["confidence_reason"],"insufficient_history")
                self.assertEqual(confidence_presentation(p),("Collecting data",None))

    def test_unknown_for_sufficient_history_but_no_market_validation(self):
        start=date(2026,1,1)
        local={(start+timedelta(days=i)).isoformat():3+.15*sin(i/8) for i in range(140)}
        predictions=forecast(local,{},max(local),"eia",.05,force_provisional=True)
        for p in predictions.values():
            self.assertEqual(p["confidence_reason"],"market_data_unavailable")
            self.assertEqual(confidence_presentation(p),(None,None))

    def test_missing_forecast_is_unknown(self):
        self.assertEqual(confidence_presentation({}),(None,None))
        self.assertEqual(confidence_presentation({"confidence":None,"confidence_reason":"unvalidated"}),(None,None))

    def test_numeric_percentages_and_zero_preserved(self):
        for val in (0,75.5,100):
            self.assertEqual(confidence_presentation({"confidence":val}),(val,"%"))

    def test_purged_training_split_may_require_more_than_35_samples(self):
        start=date(2026,1,1)
        local={(start+timedelta(days=i)).isoformat():3+.15*sin(i/8) for i in range(56)}
        p=forecast(local,{},max(local),"eia",.05)["14"]
        self.assertGreaterEqual(p["training_samples"],35)
        self.assertEqual(p["confidence_reason"],"insufficient_history")
        self.assertEqual(confidence_presentation(p),("Collecting data",None))

class NextChangePresentationTests(unittest.TestCase):
    def test_collecting_data_when_no_significant_change_and_insufficient_history(self):
        predictions=forecast({"2026-12-31":3.0},{},"2026-12-31","eia",.05)
        self.assertTrue(predictions)
        self.assertEqual(next_change_presentation(predictions),"Collecting data")

    def test_other_unknown_reasons(self):
        self.assertIsNone(next_change_presentation({}))
        for reason in (None,"market_data_unavailable","unvalidated"):
            self.assertIsNone(next_change_presentation({"7":{"trend":"stable","confidence_reason":reason}}))
        self.assertIsNone(next_change_presentation({"1":{"trend":"rising","date":"invalid","confidence_reason":"insufficient_history"}}))

    def test_earliest_valid_prediction_overrides_collecting_data(self):
        predictions={"1":{"trend":"stable","confidence_reason":"insufficient_history"},
                     "3":{"trend":"falling","date":"2027-01-03","confidence_reason":"insufficient_history"},
                     "7":{"trend":"rising","date":"2027-01-07"}}
        self.assertEqual(next_change_presentation(predictions),date(2027,1,3))


class AdvancedForecastTests(unittest.TestCase):
    def test_cycle_is_origin_limited_and_uses_contiguous_cycles(self):
        from gas_price_forecast.learning import cycle_profile, cycle_probability, cycle_delta
        start=date(2026,1,1)
        local={(start+timedelta(days=i)).isoformat():3.2-.025*(i%7) for i in range(50)}
        day=(start+timedelta(days=45)).isoformat()
        p=cycle_profile(local,day)
        self.assertEqual(p["typical_interval"],7)
        self.assertEqual(p["age"],3)
        self.assertGreaterEqual(p["cycle_count"],3)
        self.assertEqual(cycle_probability(p,3),0)
        self.assertEqual(cycle_probability(p,4),1)
        self.assertGreater(cycle_delta(p,4),0)
        future={**local,(start+timedelta(days=100)).isoformat():9.99}
        self.assertEqual(p,cycle_profile(future,day))
        sparse={d:v for i,(d,v) in enumerate(local.items()) if i%2==0}
        self.assertIsNone(cycle_profile(sparse,day))

    def test_future_market_inputs_cannot_leak(self):
        start=date(2026,1,1)
        local={(start+timedelta(days=i)).isoformat():3.2-.025*(i%7) for i in range(110)}
        day=max(local)
        base={"oil":{"2026-04-01":80},"regional_price":{"2026-04-01":3.1},"refinery_utilization":{"2026-04-01":91}}
        a=forecast(local,base,day,"eia",.05)
        future=(date.fromisoformat(day)+timedelta(days=1)).isoformat()
        changed={k:{**v,future:9999} for k,v in base.items()}
        self.assertEqual(a,forecast({**local,future:9.99},changed,day,"eia",.05))
        for v in a.values():
            if v["confidence"] is not None:
                self.assertLessEqual(v["validation_mae"],v["baseline_mae"]+.0001)

    def test_ledger_immutable_and_scores_exact_target_only(self):
        from gas_price_forecast.learning import record_forecasts,evaluate_ledger
        p={"regular":{"3":{"date":"2026-12-04","change":.1,"method":"ensemble","candidate_changes":{"persistence":0,"ridge":.1}}}}
        obs={"regular":{"2026-12-01":3}}
        ledger=record_forecasts({},p,obs,"2026-12-01","market",.05,"2026-12-01","eia")
        key="regular:2026-12-01:3"
        p["regular"]["3"]["change"]=.9
        ledger=record_forecasts(ledger,p,obs,"2026-12-01","market",.05,"2026-12-01","eia")
        self.assertEqual(ledger[key]["predicted_change"],.1)
        # No interpolation using nearby days.
        obs["regular"]["2026-12-05"]=3.4
        ledger=record_forecasts(ledger,{},obs,"2026-12-05","market",.05,"2026-12-05","eia")
        self.assertIsNone(ledger[key]["actual_change"])
        obs["regular"]["2026-12-04"]=3.2
        ledger=record_forecasts(ledger,{},obs,"2026-12-05","market",.05,"2026-12-05","eia")
        self.assertEqual(ledger[key]["actual_change"],.2)
        self.assertEqual(evaluate_ledger(ledger,"2026-12-03","eia","market",.05),{})
        scores=evaluate_ledger(ledger,"2026-12-05","eia","market",.05)["regular"]["3"]
        self.assertEqual(scores["count"],1)
        self.assertAlmostEqual(scores["mae"],.1)
        self.assertEqual(scores["direction_accuracy"],100)
        self.assertEqual(evaluate_ledger(ledger,"2026-12-05","fred","market",.05),{})

    def test_live_weights_only_after_sufficient_observations(self):
        from gas_price_forecast.learning import reconcile_weights
        base={"persistence":.7,"ridge":.3}
        live={"count":11,"model_mae":{"ridge":.02,"persistence":.1}}
        self.assertEqual(reconcile_weights(base,live),base)
        live["count"]=12
        adjusted=reconcile_weights(base,live)
        self.assertGreater(adjusted["ridge"],base["ridge"])
        self.assertAlmostEqual(sum(adjusted.values()),1)

    def test_recommendation_and_earliest_increase(self):
        p={"1":{"date":"2026-12-02","trend":"stable","change":.02,"confidence":70,"method":"ensemble"},
           "3":{"date":"2026-12-04","trend":"rising","change":.18,"confidence":70,"method":"ensemble"},
           "7":{"date":"2026-12-08","trend":"rising","change":.3,"confidence":90,"method":"ensemble"}}
        result=refueling_recommendation(p,"2026-12-01")
        self.assertEqual(result["action"],"Fill Up Now")
        self.assertEqual(result["days_until_increase"],3)
        self.assertEqual(result["expected_increase"],.18)
        p["1"].update(trend="falling",change=-.1)
        self.assertEqual(refueling_recommendation(p,"2026-12-01")["action"],"Wait")
        p["1"].update(method="provisional",confidence=None,confidence_reason="insufficient_history")
        self.assertEqual(refueling_recommendation(p,"2026-12-01")["action"],"Collecting data")
        self.assertIsNone(refueling_recommendation({},"2026-12-01")["expected_increase"])

class AdvancedSourceTests(unittest.IsolatedAsyncioTestCase):
    def test_exact_report_series_units_and_frequency(self):
        csv="Release_Date,Date,Description,Sourcekey,Frequency,Value,Units,Suppression_Flag\n2026-12-30,2026-12-25,Midwest refinery,W_NA_YUP_R20_PER,Weekly,94.1,percent,\n2026-12-30,2026-12-25,Midwest refinery,W_NA_YUP_R20_PER,4-Week,89.0,percent,\n2026-12-30,2026-12-25,Midwest production,W_EPM0F_YPY_R20_MBBLD,Weekly,349,thousand barrels per day,\n2026-12-30,2026-12-25,U.S. demand,WGFUPUS2,Weekly,8672,thousand barrels per day,\n2026-12-30,2026-12-25,Other refinery,W_NA_YUP_R30_PER,Weekly,100,percent,\n2027-01-01,2026-12-24,Midwest refinery,W_NA_YUP_R20_PER,Weekly,99,percent,\n"
        self.assertEqual(parse_advanced_report(csv,2,date(2026,12,31)),{"refinery_utilization":{"2026-12-25":94.1},"gasoline_production":{"2026-12-25":349.0},"gasoline_demand":{"2026-12-25":8672.0}})

    async def test_optional_indicators_independent_of_fred_failure_and_eia_denial(self):
        csv="Release_Date,Date,Description,Sourcekey,Frequency,Value,Units,Suppression_Flag\n2026-12-30,2026-12-25,U.S. demand,WGFUPUS2,Weekly,8672,thousand barrels per day,\n"
        async def fake_fetch(session,url,params=None,**kwargs):
            if url==EIA_WPSR_URL:
                return csv
            if "stlouisfed.org" in url:
                raise SourceError("FRED unavailable")
            raise AssertionError("Denied EIA API must not be retried")
        with patch("gas_price_forecast.sources.fetch",side_effect=fake_fetch):
            r=await advanced_markets(None,{**DEFAULTS,"state":"OH","eia_api_key":"mock-key","fred_api_key":"mock-fred"},asyncio.to_thread,date(2026,12,31),{},{"oil":"api.eia.gov: HTTP 403"})
        self.assertEqual(r["series"]["gasoline_demand"],{"2026-12-25":8672.0})
        self.assertIn("regional_price",r["errors"])

    async def test_all_weekly_fallbacks_share_one_report(self):
        from gas_price_forecast.sources import WeeklyReport
        cfg={**DEFAULTS,"state":"OH","fuels":["regular","diesel"]}
        csv="Release_Date,Date,Sourcekey,Frequency,Value,Units,Suppression_Flag\n2026-12-30,2026-12-25,WGTSTP21,Weekly,48831,thousand barrels,\n2026-12-30,2026-12-25,WDISTP21,Weekly,30000,thousand barrels,\n2026-12-30,2026-12-25,W_NA_YUP_R20_PER,Weekly,94,percent,\n"
        async def fake_fetch(session,url,params=None,**kwargs):
            if url==EIA_WPSR_URL:
                return csv
            raise SourceError("Unavailable")
        week=WeeklyReport()
        day=date(2026,12,31)
        with patch("gas_price_forecast.sources.eia",new=AsyncMock(side_effect=SourceError("Unavailable"))),patch("gas_price_forecast.sources.fetch",side_effect=fake_fetch) as fetch:
            r=await markets(None,cfg,asyncio.to_thread,day,weekly_report=week)
            extra=await advanced_markets(None,cfg,asyncio.to_thread,day,r["series"],r["errors"],weekly_report=week)
        self.assertEqual(r["series"]["supply"],{"2026-12-25":48831})
        self.assertEqual(r["series"]["diesel_supply"],{"2026-12-25":30000})
        self.assertEqual(extra["series"]["refinery_utilization"],{"2026-12-25":94})
        self.assertEqual(sum(c.args[1]==EIA_WPSR_URL for c in fetch.call_args_list),1)

    def test_optional_market_data_not_counted_as_core_connection(self):
        market={"oil":{"2026-12-29":80},"regional_price":{"2026-12-28":3.1},"gasoline_demand":{"2026-12-25":8672}}
        latest,active,states,mode=active_market(market,DEFAULTS,"2026-12-31",{})
        self.assertEqual(mode,"market")
        self.assertNotIn("regional_price",states)
        self.assertIn("regional_price",active)
        _,disabled,_,_=active_market(market,{**DEFAULTS,"advanced_market":False},"2026-12-31",{})
        self.assertNotIn("regional_price",disabled)

class RecommendationEntityRegistrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_three_new_entities_only_and_existing_ids_preserved(self):
        # Stub HA classes here; integration still needs an on-device HA runtime check.
        class Base:
            def __init__(self,c,key,name,icon):
                self.coordinator=c
                self.hass=object()
                self.removers=[]
                self.writes=0
                self._attr_unique_id=f"entry_{key}"
                self._attr_name=name
                self._attr_icon=icon
            @property
            def data(self):
                return self.coordinator.data
            @property
            def available(self):
                return True
            async def async_added_to_hass(self):
                pass
            def async_on_remove(self,action):
                self.removers.append(action)
            def async_write_ha_state(self):
                self.writes+=1
            def _handle_coordinator_update(self):
                self.async_write_ha_state()
        class Sensor:
            pass
        ha_sensor=types.ModuleType("homeassistant.components.sensor")
        ha_sensor.SensorEntity=Sensor
        ha_sensor.SensorDeviceClass=types.SimpleNamespace(DATE="date",ENUM="enum",DURATION="duration",DATA_SIZE="data_size")
        ha_sensor.SensorStateClass=types.SimpleNamespace(MEASUREMENT="measurement")
        gas_entity=types.ModuleType("gas_price_forecast.entity")
        gas_entity.GasEntity=Base
        ha_const=types.ModuleType("homeassistant.const")
        ha_const.UnitOfInformation=types.SimpleNamespace(BYTES="B",MEBIBYTES="MiB")
        ha_entity=types.ModuleType("homeassistant.helpers.entity")
        ha_entity.EntityCategory=types.SimpleNamespace(DIAGNOSTIC="diagnostic")
        ha_core=types.ModuleType("homeassistant.core")
        ha_core.callback=lambda f:f
        with patch.dict(sys.modules,{"homeassistant.components.sensor":ha_sensor,"homeassistant.const":ha_const,"homeassistant.helpers.entity":ha_entity,"homeassistant.core":ha_core,"gas_price_forecast.entity":gas_entity}):
            module=importlib.import_module("gas_price_forecast.sensor")
            try:
                c=types.SimpleNamespace(config={**DEFAULTS,"state":"OH"},data={"recommendation":{"action":"Fill Up Now","days_until_increase":2,"expected_increase":.18},"recommendation_fuel":"regular"})
                hass=types.SimpleNamespace(data={"gas_price_forecast":{"entry":c}})
                entities=[]
                await module.async_setup_entry(hass,types.SimpleNamespace(entry_id="entry"),entities.extend)
                extras=[e for e in entities if isinstance(e,module.RecommendationSensor)]
                self.assertEqual(len(extras),3)
                self.assertEqual({e._attr_name:e.native_value for e in extras},{"Recommended Action":"Fill Up Now","Days Until Expected Increase":2,"Expected Price Increase":.18})
                self.assertIn("entry_regular_confidence_7",{e._attr_unique_id for e in entities})
                self.assertIn("entry_regular_expected_change",{e._attr_unique_id for e in entities})
                expected={"entry_regular_price","entry_regular_expected_change","entry_action","entry_days_until_increase","entry_expected_increase","entry_source_status","entry_database_size","entry_ai_assisted_predictions","entry_ai_source","entry_last_successful_ai_assisted_update","entry_oil","entry_wholesale","entry_supply"}
                expected.update(f"entry_regular_{kind}_7" for kind in ("trend","change","change_date","confidence","forecast"))
                expected.update(f"entry_regular_price_{h}" for h in (1,3,7,14))
                self.assertEqual({e._attr_unique_id for e in entities},expected)
                self.assertEqual(len({e._attr_unique_id for e in entities}),len(entities))
                self.assertEqual(next(e._attr_name for e in entities if e._attr_unique_id=="entry_regular_price"),"Gas price")
                change_date=next(e for e in entities if e._attr_unique_id=="entry_regular_change_date_7")
                self.assertEqual(change_date._attr_name,"Next significant change date")
                self.assertTrue(change_date.available)
                self.assertIsNone(change_date.native_value)
                self.assertEqual(change_date.device_class,"date")
                c.data["forecasts"]={"regular":{"7":{"trend":"stable","confidence_reason":"insufficient_history"}}}
                self.assertEqual(change_date.native_value,"Collecting data")
                self.assertIsNone(change_date.device_class)
                c.data["forecasts"]["regular"]["7"]={"trend":"rising","date":"2027-01-07"}
                self.assertEqual(change_date.native_value,date(2027,1,7))
                self.assertEqual(change_date.device_class,"date")
                # Recorder exclusion hooks leave live attributes and entity IDs intact.
                c.data["ai_news"]={"status":"complete","analysis":{"events":[]}}
                c.data["ai_news_by_fuel"]={"regular":c.data["ai_news"]}
                c.config["ai_enabled"]=True
                c.eia_test=None
                status=next(e for e in entities if e._attr_unique_id=="entry_source_status")
                forecast_entity=next(e for e in entities if e._attr_unique_id=="entry_regular_forecast_7")
                self.assertEqual(status.extra_state_attributes["ai_news"],c.data["ai_news"])
                self.assertEqual(status.extra_state_attributes["ai_news_by_fuel"],c.data["ai_news_by_fuel"])
                self.assertEqual(forecast_entity.extra_state_attributes["ai_news"],c.data["ai_news"])
                self.assertTrue({"ai_news","ai_news_by_fuel"}<=status._unrecorded_attributes)
                self.assertTrue({"ai_news","forecasts"}<=forecast_entity._unrecorded_attributes)
                self.assertNotIn("price",forecast_entity._unrecorded_attributes)
                c.config["ai_enabled"]=False
                c.config["fuels"]=["regular","midgrade","premium","diesel"]
                c.data["prices"]={f:{"current":v} for f,v in (("regular",3),("midgrade",3.5),("premium",4),("diesel",4.5))}
                c.data["recommendations"]={f:{"action":"Wait" if f=="diesel" else "Fill Up Now"} for f in c.config["fuels"]}
                all_entities=[]
                await module.async_setup_entry(hass,types.SimpleNamespace(entry_id="entry"),all_entities.extend)
                ids={e._attr_unique_id:e for e in all_entities}
                self.assertEqual(len(all_entities),len(ids))
                self.assertEqual(len(all_entities),66)
                for f,v in (("regular",3),("midgrade",3.5),("premium",4),("diesel",4.5)):
                    self.assertEqual(ids[f"entry_{f}_price"].native_value,v)
                    self.assertIn(f"entry_{f}_confidence_7",ids)
                    self.assertIn(f"entry_{f}_expected_change",ids)
                self.assertEqual(ids["entry_diesel_action"].native_value,"Wait")
                self.assertEqual(ids["entry_premium_action"].native_value,"Fill Up Now")
                self.assertEqual(ids["entry_diesel_wholesale"]._attr_name,"Wholesale diesel price")
                # Each grade must use its own direction and its own forecast icon.
                c.data["forecasts"]={
                    "regular":{str(h):{"trend":"rising"} for h in (1,3,7,14)},
                    "midgrade":{str(h):{"trend":"stable"} for h in (1,3,7,14)},
                    "premium":{str(h):{"trend":"falling"} for h in (1,3,7,14)},
                    "diesel":{str(h):{"confidence_reason":"insufficient_history"} for h in (1,3,7,14)},
                }
                for fuel,state,icon in (
                    ("regular","Increase","mdi:trending-up"),
                    ("midgrade","No Change","mdi:trending-neutral"),
                    ("premium","Decrease","mdi:trending-down"),
                    ("diesel","Collecting data","mdi:progress-clock"),
                ):
                    expected_change=ids[f"entry_{fuel}_expected_change"]
                    self.assertEqual(expected_change.native_value,state)
                    self.assertEqual(expected_change.icon,icon)
                    self.assertEqual(ids[f"entry_{fuel}_trend_7"].icon,icon)
                    self.assertEqual(ids[f"entry_{fuel}_price"]._attr_icon,"mdi:gas-station-outline")
                self.assertEqual(ids["entry_premium_action"].icon,"mdi:gas-station-outline")
                self.assertEqual(ids["entry_diesel_action"].icon,"mdi:clock-outline")
                self.assertEqual(ids["entry_diesel_price_7"].icon,"mdi:progress-clock")
                self.assertEqual(ids["entry_diesel_confidence_7"].icon,"mdi:progress-clock")
                self.assertEqual(ids["entry_diesel_wholesale"]._attr_icon,"mdi:cash-multiple")
                self.assertEqual(ids["entry_diesel_supply"]._attr_icon,"mdi:storage-tank-outline")
                source=ids["entry_source_status"]
                self.assertEqual(source.icon,"mdi:cloud-sync-outline")
                for states,icon in (
                    ({"oil":"available","wholesale":"available"},"mdi:cloud-check-outline"),
                    ({"oil":"available","wholesale":"missing"},"mdi:cloud-alert-outline"),
                    ({"oil":"missing","wholesale":"missing"},"mdi:cloud-off-outline"),
                ):
                    c.data["market_states"]=states
                    self.assertEqual(source.icon,icon)
                c.data.pop("market_states")
                c.config["fuels"]=["diesel"]
                only=[]
                await module.async_setup_entry(hass,types.SimpleNamespace(entry_id="entry"),only.extend)
                self.assertNotIn("entry_regular_price",{e._attr_unique_id for e in only})
                self.assertNotIn("entry_wholesale",{e._attr_unique_id for e in only})
                self.assertIn("entry_diesel_wholesale",{e._attr_unique_id for e in only})
                c.config["forecast"]=False
                only=[]
                await module.async_setup_entry(hass,types.SimpleNamespace(entry_id="entry"),only.extend)
                self.assertEqual({e._attr_unique_id for e in only},{"entry_diesel_price","entry_database_size","entry_ai_assisted_predictions","entry_ai_source","entry_last_successful_ai_assisted_update"})
                c.config.update(fuels=["regular"],forecast=True)
                c.data.pop("recommendations")
                c.data.pop("prices")
                by_key={e._attr_unique_id.removeprefix("entry_"):e for e in entities}
                # Confirm each forecast sensor can display collecting when its value
                # is absent for this reason, and numeric metadata is restored later.
                c.data["forecasts"]={"regular":{str(h):{"confidence_reason":"insufficient_history","date":shift("2026-12-31",h)} for h in (1,3,7,14)}}
                c.data["recommendation"]=refueling_recommendation(c.data["forecasts"]["regular"],"2026-12-31")
                numeric_keys=["regular_change_7","regular_forecast_7","regular_confidence_7","days_until_increase","expected_increase"]+[f"regular_price_{h}" for h in (1,3,7,14)]
                for key in numeric_keys:
                    sensor=by_key[key]
                    self.assertTrue(sensor.available,key)
                    self.assertEqual(sensor.native_value,"Collecting data",key)
                    self.assertIsNone(sensor.native_unit_of_measurement,key)
                    self.assertIsNone(sensor.suggested_display_precision,key)
                self.assertIsNone(by_key["days_until_increase"].device_class)
                self.assertEqual(by_key["regular_trend_7"].native_value,"collecting_data")
                self.assertIn("collecting_data",by_key["regular_trend_7"]._attr_options)
                self.assertEqual(by_key["regular_expected_change"].native_value,"Collecting data")
                self.assertEqual(by_key["action"].native_value,"Collecting data")
                self.assertEqual(by_key["action"].icon,"mdi:progress-clock")
                for h,p in c.data["forecasts"]["regular"].items():
                    p.update(trend="stable",price=3.0,change=0.0,confidence=0.0)
                c.data["forecasts"]["regular"]["7"].update(trend="rising",change=.15,price=3.15)
                c.data["recommendation"]=refueling_recommendation(c.data["forecasts"]["regular"],"2026-12-31")
                self.assertEqual(by_key["days_until_increase"].native_value,7)
                self.assertEqual(by_key["days_until_increase"].native_unit_of_measurement,"d")
                self.assertEqual(by_key["days_until_increase"].device_class,"duration")
                self.assertEqual(by_key["expected_increase"].native_value,.15)
                self.assertEqual(by_key["expected_increase"].native_unit_of_measurement,"USD/gal")
                self.assertEqual(by_key["expected_increase"].suggested_display_precision,3)
                self.assertEqual(by_key["regular_price_1"].native_value,3.0)
                self.assertEqual(by_key["regular_price_1"].suggested_display_precision,3)
                self.assertEqual(by_key["regular_change_7"].native_value,.15)
                self.assertEqual(by_key["regular_confidence_7"].native_value,0)
                self.assertEqual(by_key["regular_confidence_7"].native_unit_of_measurement,"%")
                self.assertEqual(by_key["regular_expected_change"].native_value,"Increase")
                for p in c.data["forecasts"]["regular"].values():
                    p.update(trend="stable",confidence_reason="market_data_unavailable",confidence=None)
                c.data["recommendation"]=refueling_recommendation(c.data["forecasts"]["regular"],"2026-12-31")
                self.assertIsNone(by_key["days_until_increase"].native_value)
                self.assertIsNone(by_key["expected_increase"].native_value)
                self.assertIsNone(by_key["regular_confidence_7"].native_value)
                self.assertIsNone(change_date.native_value)
                self.assertEqual(by_key["regular_expected_change"].native_value,"No Change")
                self.assertFalse(by_key["regular_price"].available)
                self.assertFalse(by_key["oil"].available)
                self.assertEqual(by_key["source_status"].native_value,"initializing")
                db_size=by_key["database_size"]
                self.assertEqual(db_size._attr_name,"Database size")
                self.assertEqual(db_size._attr_entity_category,"diagnostic")
                self.assertEqual(db_size._attr_device_class,"data_size")
                self.assertEqual(db_size._attr_native_unit_of_measurement,"B")
                self.assertIsNone(db_size.native_value)
                c.data["storage_counts"]={"database_size_bytes":524288}
                self.assertEqual(db_size.native_value,524288)
                ai_status=by_key["ai_assisted_predictions"]
                age=by_key["last_successful_ai_assisted_update"]
                self.assertEqual(ai_status._attr_name,"AI-Assisted Predictions")
                self.assertEqual(age._attr_name,"Last Successful AI-Assisted Update")
                self.assertEqual(ai_status._attr_entity_category,"diagnostic")
                self.assertEqual(age._attr_entity_category,"diagnostic")
                self.assertEqual(ai_status.native_value,"Disabled")
                self.assertEqual(age.native_value,"Disabled")
                c.config["ai_enabled"]=True
                self.assertEqual(ai_status.native_value,"Enabled")
                self.assertEqual(age.native_value,"Collecting data")
                ai_source=by_key["ai_source"]
                self.assertEqual(ai_source._attr_name,"AI Source")
                self.assertEqual(ai_source._attr_entity_category,"diagnostic")
                self.assertEqual(set(ai_source._attr_options),{"None","Tavily","Tavily + Google Gemini"})
                self.assertEqual(ai_source.native_value,"Tavily")
                c.config["gemini_agent"]="ai_task.gemini"
                self.assertEqual(ai_source.native_value,"Tavily + Google Gemini")
                c.config["gemini_agent"]="none"
                c.config["ai_enabled"]=False
                self.assertEqual(ai_source.native_value,"None")
                c.config["ai_enabled"]=True
                c.config["forecast"]=False
                self.assertEqual(ai_source.native_value,"None")
                c.config["forecast"]=True
                self.assertEqual(ai_source.native_value,"Tavily")

                c.config["forecast"]=False
                self.assertEqual(ai_status.native_value,"Disabled")
                self.assertEqual(age.native_value,"Disabled")
                c.config["forecast"]=True
                stamp=datetime(2027,1,1,17,30,tzinfo=timezone.utc)
                c.last_successful_ai_update=stamp.isoformat()
                for seconds,state,delay in ((0,"0 seconds",1),(1,"1 second",1),(59.5,"59 seconds",.5),
                    (60,"1 minute",60),(3599,"59 minutes",1),(3600,"1 hour",3600),
                    (86399,"23 hours",1),(86400,"1 day",86400),(172800,"2 days",86400)):
                    self.assertEqual(module.elapsed_presentation(stamp.isoformat(),stamp+timedelta(seconds=seconds)),(state,delay))
                self.assertEqual(module.elapsed_presentation("2027-01-01",stamp),(None,None))
                self.assertEqual(age.extra_state_attributes,{"last_successful_update":stamp.isoformat()})
                # Verify a local timer, transition to minutes, replacement on
                # coordinator refresh, and cancellation when the entity unloads.
                from unittest.mock import Mock
                ha_event=types.ModuleType("homeassistant.helpers.event")
                cancelled=[]
                def schedule(hass,delay,action):
                    token=object()
                    return lambda:cancelled.append(token)
                ha_event.async_call_later=Mock(side_effect=schedule)
                with patch.dict(sys.modules,{"homeassistant.helpers.event":ha_event}),patch.object(module,"datetime",wraps=datetime) as clock:
                    clock.now.return_value=stamp+timedelta(seconds=59.5)
                    await age.async_added_to_hass()
                    self.assertEqual(age.native_value,"59 seconds")
                    self.assertEqual(ha_event.async_call_later.call_args.args[1],.5)
                    clock.now.return_value=stamp+timedelta(seconds=60)
                    age._async_age_tick(clock.now.return_value)
                    self.assertEqual(age.writes,1)
                    self.assertEqual(age.native_value,"1 minute")
                    self.assertEqual(ha_event.async_call_later.call_args.args[1],60)
                    age._handle_coordinator_update()
                    self.assertEqual(len(cancelled),1)
                    self.assertEqual(age.writes,2)
                    for remove in age.removers:
                        remove()
                    self.assertEqual(len(cancelled),2)
                    self.assertIsNone(age._age_unsub)
                    c.config["ai_enabled"]=False
                    self.assertEqual(age.native_value,"Disabled")
                    self.assertEqual(age.extra_state_attributes["last_successful_update"],stamp.isoformat())
                    scheduled=ha_event.async_call_later.call_count
                    age._schedule_age_update()
                    self.assertEqual(ha_event.async_call_later.call_count,scheduled)
                    self.assertIsNone(age._age_unsub)
                    c.config["ai_enabled"]=True
                    self.assertEqual(age.native_value,"1 minute")
                c.config={**DEFAULTS,"forecast":False}
                entities=[]
                await module.async_setup_entry(hass,types.SimpleNamespace(entry_id="entry"),entities.extend)
                self.assertEqual({e._attr_unique_id for e in entities},{"entry_regular_price","entry_database_size","entry_ai_assisted_predictions","entry_ai_source","entry_last_successful_ai_assisted_update"})
            finally:
                sys.modules.pop("gas_price_forecast.sensor",None)


class NetworkSafetyTests(unittest.IsolatedAsyncioTestCase):
    def response(self, status=200, body=b'{"value":1}', location=None, url="https://api.eia.gov/test"):
        from unittest.mock import MagicMock
        from types import SimpleNamespace
        async def chunks(_size):
            for ix in range(0,len(body),4):
                yield body[ix:ix+4]
        response=SimpleNamespace(status=status,url=url,charset="utf-8",
            headers={"Location":location} if location else {},
            content=SimpleNamespace(iter_chunked=chunks,read=AsyncMock(return_value=body)))
        ctx=MagicMock()
        ctx.__aenter__=AsyncMock(return_value=response)
        ctx.__aexit__=AsyncMock(return_value=False)
        return ctx

    async def test_api_json_and_credential_redirect_refused(self):
        from gas_price_forecast.sources import fetch
        from unittest.mock import Mock
        session=Mock()
        session.get.return_value=self.response()
        self.assertEqual(await fetch(session,"https://api.eia.gov/test",{"api_key":"private"},json=True),{"value":1})
        self.assertFalse(session.get.call_args.kwargs["allow_redirects"])
        session.get.reset_mock()
        session.get.return_value=self.response(302,location="https://evil.example/?api_key=private")
        with self.assertRaisesRegex(SourceError,"refused redirect") as error:
            await fetch(session,"https://api.eia.gov/test",{"api_key":"private"},json=True)
        self.assertNotIn("private",str(error.exception))
        self.assertEqual(session.get.call_count,1)

    async def test_public_redirect_only_to_official_https_host(self):
        from gas_price_forecast.sources import fetch
        from unittest.mock import Mock
        session=Mock()
        for target in ("http://www.eia.gov/test","https://127.0.0.1/test","https://www.eia.gov@evil.example/test","https://www.eia.gov:8080/test"):
            session.get.reset_mock()
            session.get.return_value=self.response(302,location=target,url="https://www.eia.gov/test")
            with self.assertRaisesRegex(SourceError,"refused redirect"):
                await fetch(session,"https://www.eia.gov/test")
            self.assertEqual(session.get.call_count,1)
        session.get.side_effect=[self.response(302,location="https://ir.eia.gov/test",url="https://www.eia.gov/test"),
                                 self.response(body=b"data",url="https://ir.eia.gov/test")]
        self.assertEqual(await fetch(session,"https://www.eia.gov/test"),"data")

    async def test_redirect_loop_bounded_and_html_error_sanitized(self):
        from gas_price_forecast.sources import fetch
        from unittest.mock import Mock
        session=Mock()
        session.get.side_effect=[self.response(302,location="/test",url="https://www.eia.gov/test") for _ in range(4)]
        with self.assertRaisesRegex(SourceError,"refused redirect"):
            await fetch(session,"https://www.eia.gov/test")
        self.assertEqual(session.get.call_count,4)
        session.get.side_effect=None
        session.get.return_value=self.response(403,body=b"<html>private-api-key</html>")
        with self.assertRaisesRegex(SourceError,"HTML denial page") as error:
            await fetch(session,"https://api.eia.gov/test",{"api_key":"private-api-key"})
        self.assertNotIn("private-api-key",str(error.exception))

    async def test_initial_host_and_credential_destinations_are_restricted(self):
        from gas_price_forecast.sources import fetch
        from unittest.mock import Mock
        session=Mock()
        for url,params in (
            ("https://unapproved.example/test",{}),
            ("https://gasprices.aaa.com/",{"api_key":"private"}),
            ("https://api.eia.gov/test",{"c":"private"}),
            ("https://api.eia.gov/test?api_key=private",{}),
            ("https://api.eia.gov:bad/test",{}),
        ):
            with self.assertRaises(SourceError) as error:
                await fetch(session,url,params)
            self.assertNotIn("private",str(error.exception))
        session.get.assert_not_called()

    async def test_shared_weekly_report_download_and_failure(self):
        from gas_price_forecast.sources import WeeklyReport
        for failure in (False,True):
            week=WeeklyReport()
            mock=AsyncMock(side_effect=SourceError("report unavailable")) if failure else AsyncMock(return_value="csv")
            with patch("gas_price_forecast.sources.fetch",new=mock):
                values=await asyncio.gather(*(week.get(None) for _ in range(3)),return_exceptions=True)
                mock.assert_awaited_once()
                if failure:
                    self.assertTrue(all(isinstance(v,SourceError) for v in values))
                else:
                    self.assertEqual(values,["csv"]*3)
                # Subsequent advanced-market use shares the same download.
                await asyncio.gather(week.get(None),return_exceptions=True)
                mock.assert_awaited_once()

    async def test_future_market_observations_do_not_invalidate_fresh_feed(self):
        with patch("gas_price_forecast.sources.eia",new=AsyncMock(return_value={"2026-12-31":80,"2027-01-02":999})),patch("gas_price_forecast.sources.fetch",new=AsyncMock()) as fallback:
            data,source,warning=await eia_resilient(None,"RWTC",asyncio.to_thread,today=date(2027,1,1))
        self.assertEqual(data,{"2026-12-31":80})
        self.assertEqual(source,"EIA")
        self.assertIsNone(warning)
        fallback.assert_not_called()

    async def test_streaming_response_limit(self):
        from gas_price_forecast.sources import fetch
        from unittest.mock import Mock
        session=Mock()
        session.get.return_value=self.response(body=b"0123456789")
        with patch("gas_price_forecast.sources.MAX_RESPONSE_BYTES",8):
            with self.assertRaisesRegex(SourceError,"size limit"):
                await fetch(session,"https://api.eia.gov/test")

if __name__=="__main__":unittest.main()

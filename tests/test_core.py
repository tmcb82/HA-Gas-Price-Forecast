"""Standalone source and forecast tests; run python -m unittest discover -s tests."""
import importlib
import json
import pathlib
import sys
import types
import unittest
from unittest.mock import AsyncMock, patch
import asyncio
from datetime import date,timedelta
from math import sin

root=pathlib.Path(__file__).resolve().parents[1]
pkg=types.ModuleType("gas_price_forecast")
pkg.__path__=[str(root/"custom_components/gas_price_forecast")]
sys.modules[pkg.__name__]=pkg
from gas_price_forecast.sources import parse_aaa,parse_eia_daily,parse_eia_weekly,parse_te_history,SourceError
from gas_price_forecast.forecast import forecast,fit,predict,shift
from gas_price_forecast.const import STATES,PADD,DEFAULTS,fuel_sensor_name,TREND_STATES,SOURCE_STATUS_STATES
from gas_price_forecast.sources import parse_fred,parse_eia_stock_summary,markets,eia_resilient,parse_eia_api,eia_api,eia_http_detail,parse_fred_api,fred_api,eia_request,probe_eia_api,parse_wpsr_csv,EiaRequestGate,EIA_WPSR_URL
from gas_price_forecast.engine import active_market,build_forecasts,expected_change,confidence_presentation

class SourcesTest(unittest.TestCase):
    def test_aaa(self):
        table='<table><tr><th></th><th>Regular</th><th>Mid-Grade</th><th>Diesel</th></tr><tr><td>Current Avg.</td><td>$2.94</td><td>$3.45</td><td>N/A</td></tr><tr><td>Yesterday Avg.</td><td>$2.95</td><td>$3.46</td><td>$4.00</td></tr></table>'
        day,areas=parse_aaa('<p>Price as of 12/31/26</p>'+table+'<h3 data-title>Columbus</h3>'+table)
        self.assertEqual(day,"2026-12-31")
        self.assertEqual(areas["Columbus"]["regular"]["current"],2.94)
        self.assertEqual(areas["Statewide average"]["midgrade"]["current"],3.45)
        self.assertNotIn("current",areas["Columbus"]["diesel"])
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
            self.assertIn(v["method"],("adaptive_ridge","persistence"))
            self.assertGreaterEqual(v["confidence"],0)
            self.assertLessEqual(v["confidence"],100)
            self.assertLessEqual(v["low"],v["high"])
            self.assertGreater(v["validation_samples"],0)
    def test_ridge(self):
        rows=[([i],2*i+3) for i in range(1,30)]
        self.assertAlmostEqual(predict(fit(rows,.0001),[30]),63,places=3)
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

    async def test_both_endpoints_fail(self):
        with patch("gas_price_forecast.sources.eia",new=AsyncMock(side_effect=SourceError("HTTP 403"))),patch("gas_price_forecast.sources.fetch",new=AsyncMock(side_effect=SourceError("timeout"))):
            data,source,warning=await eia_resilient(None,"RWTC",asyncio.to_thread,today=date(2026,12,31))
        self.assertEqual(data,{})
        self.assertIsNone(source)
        self.assertIn("403",warning)
        self.assertIn("timeout",warning)

    def test_stock_summary(self):
        html="<table><tr><th></th><th>12/11/26</th><th>12/18/26</th><th>12/25/26</th></tr><tr><td><table><tr><td>Total Motor Gasoline</td></tr></table></td><td>49,424</td><td>49,534</td><td>48,831</td></tr></table>"
        self.assertEqual(parse_eia_stock_summary(html)["2026-12-25"],48831)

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

    def test_wpsr_exact_weekly_stock_series(self):
        csv="Release_Date,Date,Description,Sourcekey,Frequency,Value,Units,Suppression_Flag\n2026-12-30,2026-12-25,Midwest,WGTSTP21,Weekly,48831.0,thousand barrels,\n2026-12-30,2026-12-25,Midwest,WGTSTP21,4-Week,49092.0,thousand barrels,\n2026-12-30,2026-12-25,Other,WGTSTP31,Weekly,99999,thousand barrels,\n2026-12-30,2026-12-26,Midwest,WGTSTP21,Weekly,123,thousand barrels per day,\n2026-12-30,2026-12-24,Midwest,WGTSTP21,Weekly,1,thousand barrels,-\n"
        self.assertEqual(parse_wpsr_csv(csv,"WGTSTP21",date(2026,12,31)),{"2026-12-25":48831})
        with self.assertRaises(SourceError):parse_wpsr_csv(csv,"WGTSTP51",date(2026,12,31))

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

class SensorNamingTests(unittest.TestCase):
    def test_regular_display_name_without_prefix(self):
        for suffix, name in (("gas price","Gas price"),("price trend","Price trend"),
                             ("forecast confidence","Forecast confidence"),("1-day price forecast","1-day price forecast"),
                             ("predicted price change","Predicted price change"),("next significant change date","Next significant change date")):
            self.assertEqual(fuel_sensor_name("regular",suffix),name)

    def test_other_grades_keep_prefix(self):
        for fuel, name in (("midgrade","Midgrade"),("premium","Premium"),("diesel","Diesel")):
            self.assertEqual(fuel_sensor_name(fuel,"price forecast"),f"{name} price forecast")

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

if __name__=="__main__":unittest.main()

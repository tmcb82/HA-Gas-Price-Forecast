"""Standalone source and forecast tests; run python -m unittest discover -s tests."""
import importlib
import pathlib
import sys
import types
import unittest
from datetime import date,timedelta
from math import sin

root=pathlib.Path(__file__).resolve().parents[1]
pkg=types.ModuleType("gas_price_forecast")
pkg.__path__=[str(root/"custom_components/gas_price_forecast")]
sys.modules[pkg.__name__]=pkg
from gas_price_forecast.sources import parse_aaa,parse_eia_daily,parse_eia_weekly,parse_te_history,SourceError
from gas_price_forecast.forecast import forecast,fit,predict,shift
from gas_price_forecast.const import STATES,PADD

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

if __name__=="__main__":unittest.main()

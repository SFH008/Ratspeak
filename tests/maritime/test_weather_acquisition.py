import json
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, Mock, patch
from urllib.parse import urlparse, parse_qs

from services.maritime import weather_acquisition as acq, weather_gfs as gfs

NOW = datetime(2026, 12, 28, 10, 5, tzinfo=timezone.utc)

def request(rid="a"*32, hours=1, step=1, max_bytes=65536):
    return {"type":"maritime.weather.request","version":1,"request_id":rid,
            "weather":{"model":"GFS","bounds":{"west":-5,"south":46,"east":-4.5,"north":46.5},
                       "parameters":["wind","pressure"],"forecastHours":hours,"stepHours":step,
                       "resolutionDegrees":.25,"maxBytes":max_bytes,"format":"grib2"}}

def frame():
    return b"GRIB"+b"\0\0\0\2"+(20).to_bytes(8,"big")+b"7777"


class AcquisitionTests(unittest.TestCase):
    def test_exact_native_plan_and_fixed_nomads_query(self):
        plan = next(gfs.plans(request(),NOW))
        self.assertEqual(acq.grib.iso(plan.run),"2026-12-28T06:00:00Z")
        self.assertEqual([t.hour for t in plan.times],[11,12])
        url = urlparse(gfs.filter_url(plan,plan.times[0]))
        self.assertEqual(url.hostname,"nomads.ncep.noaa.gov")
        q = parse_qs(url.query,keep_blank_values=True)
        self.assertEqual(q["file"],["gfs.t06z.pgrb2.0p25.f005"])
        self.assertEqual(q["dir"],["/gfs.20261228/06/atmos"])
        self.assertEqual(q["var_UGRD"],["on"])
        self.assertEqual(q["var_VGRD"],["on"])
        self.assertEqual(q["var_PRMSL"],["on"])
        self.assertEqual(q["leftlon"],["-5.0"])
        self.assertEqual(q["rightlon"],["-4.5"])
        invalid = request()
        invalid["weather"]["bounds"]["east"] = -4.7
        with self.assertRaises(ValueError):
            list(gfs.plans(invalid,NOW))
        with self.assertRaises(ValueError):
            list(gfs.plans(request(hours=25,step=1),NOW))
        self.assertEqual(len(next(gfs.plans(request(hours=72,step=3),NOW)).times),25)

    def test_last_step_probed_first_and_total_budget_enforced(self):
        plan=next(gfs.plans(request(),NOW))
        source=gfs.GfsSource()
        source.fetch=Mock(side_effect=[frame()*3,frame()*3])
        self.assertEqual(len(source.acquire(plan,120)),120)
        calls=source.fetch.call_args_list
        self.assertIn("f006",calls[0].args[0])
        self.assertEqual(calls[1].args[1],60)
        source.fetch.reset_mock(side_effect=True)
        source.fetch.return_value=frame()*3
        with self.assertRaises(ValueError):
            source.acquire(plan,119)

    def test_nomads_fetches_have_required_pause(self):
        opener=MagicMock()
        response=Mock()
        response.headers={"Content-Length":"20"}
        response.read.return_value=frame()
        opener.open.return_value.__enter__.return_value=response
        sleep=Mock()
        clock=Mock(side_effect=[100.,102.,112.])
        source=gfs.GfsSource(opener=opener,clock=clock,sleep=sleep)
        plan=next(gfs.plans(request(),NOW))
        self.assertEqual(source.fetch(gfs.filter_url(plan,plan.times[0]),20),frame())
        self.assertEqual(source.fetch(gfs.filter_url(plan,plan.times[1]),20),frame())
        sleep.assert_called_once_with(8.)

    def test_cache_reuses_verified_exact_subset_and_rebinds_request_id(self):
        plan=next(gfs.plans(request(),NOW))
        data=frame()*6
        source=Mock()
        source.plans.side_effect=lambda *args: iter([plan])
        source.acquire.return_value=data
        with TemporaryDirectory() as root:
            root=Path(root)
            cache=acq.SubsetCache(root/"cache")
            worker=acq.AcquisitionBackend(source,cache,clock=lambda:NOW)
            # Synthetic frames test orchestration only. The real ecCodes decode
            # remains mandatory in production and live fixture acceptance.
            with patch.object(acq.grib,"validate_grib",return_value=6) as decode:
                a=worker.fulfil(request(),root/"first.grib2")
                b=worker.fulfil(request("b"*32),root/"second.grib2")
                self.assertEqual(a["processing"]["acquisition"],"on_demand")
                self.assertEqual(b["processing"]["acquisition"],"cached_subset")
                self.assertEqual(b["request_id"],"b"*32)
                self.assertEqual(a["sha256"],b["sha256"])
                self.assertEqual((root/"second.grib2").read_bytes(),data)
                source.acquire.assert_called_once()
                self.assertEqual(decode.call_count,2)
                cache._path(plan).write_text("{}")
                c=worker.fulfil(request("c"*32),root/"third.grib2")
                self.assertEqual(c["processing"]["acquisition"],"on_demand")
                self.assertEqual(source.acquire.call_count,2)
                with self.assertRaises(ValueError):
                    worker.fulfil(request(max_bytes=100),root/"oversized.grib2")
                self.assertFalse((root/"oversized.grib2").exists())

    def test_cache_bounds_and_failure_do_not_publish_partial_file(self):
        plan=next(gfs.plans(request(),NOW))
        source=Mock()
        source.plans.side_effect=lambda *args:iter([plan])
        source.acquire.return_value=b"not GRIB"
        with TemporaryDirectory() as root:
            root=Path(root)
            cache=acq.SubsetCache(root/"cache",max_bytes=1024,max_entries=1)
            worker=acq.AcquisitionBackend(source,cache,clock=lambda:NOW)
            with self.assertRaises(ValueError):
                worker.fulfil(request(),root/"bad.grib2")
            self.assertFalse((root/"bad.grib2").exists())
            self.assertFalse(list((root/"cache").glob("*.cache")))
            cache.put(plan,frame()*6)
            old=list((root/"cache").glob("*.cache"))
            other=next(gfs.plans(request(hours=2),NOW))
            cache.put(other,frame()*9)
            self.assertEqual(len(list((root/"cache").glob("*.cache"))),1)
            self.assertFalse(old[0].exists())

if __name__=="__main__":
    unittest.main()

from datetime import datetime, timezone
from unittest import TestCase
from unittest.mock import patch
import json
from services.maritime import weather_gwam as wave, weather_grib as grib
from services.maritime import weather_backend as backend
from services.maritime import weather_acquisition as acquisition

NOW=datetime(2026,12,29,17,5,tzinfo=timezone.utc)

def request():
    return {"type":"maritime.weather.request","version":1,"request_id":"a"*32,
       "weather":{"model":"EWAM","bounds":{"west":-10,"south":38,"east":-8,"north":39},
                  "parameters":list(wave.PARAMETERS),"forecastHours":1,"stepHours":1,
                  "gridResolutionDegrees":{"longitude":.1,"latitude":.05},"maxBytes":65536,"format":"grib2"}}

class EwamTests(TestCase):
    def test_exact_grid_contract(self):
        req=request()
        self.assertEqual(backend.parse_request(json.dumps(req),65536),req)
        plan=next(wave.EwamSource().plans(req,NOW))
        self.assertEqual((plan.model,plan.resolution,plan.run.hour),("EWAM",(.1,.05),12))
        self.assertEqual([t.hour for t in plan.times],[18,19])
        m=plan.manifest(req["request_id"],b"x","forecast.grib2")
        self.assertNotIn("resolutionDegrees",m)
        self.assertEqual(m["gridResolutionDegrees"],{"longitude":.1,"latitude":.05})
        self.assertEqual(backend.plan_for_manifest(req,m,NOW)["resolution"],(.1,.05))
        for bad in ({"longitude":.05,"latitude":.1},{"longitude":.1,"latitude":.1}):
            with self.assertRaises(ValueError):
                backend.plan_for_manifest(req,{**m,"gridResolutionDegrees":bad},NOW)
        with self.assertRaises(ValueError):
            backend.plan_for_manifest(req,{**m,"resolutionDegrees":.1},NOW)
        for override in ({"resolutionDegrees":.1},{"model":"GWAM"},{"gridResolutionDegrees":{"longitude":True,"latitude":.05}}):
            altered=request();altered["weather"].update(override)
            with self.assertRaises(ValueError):
                backend.parse_request(json.dumps(altered),65536)
        altered=request()
        del altered["weather"]["gridResolutionDegrees"]
        altered["weather"]["resolutionDegrees"]=.1
        with self.assertRaises(ValueError):
            backend.parse_request(json.dumps(altered),65536)

    def test_native_geometry_and_crop_worker(self):
        req=request()
        req["weather"]["parameters"]=["wave_height_significant"]
        src=wave.EwamSource()
        plan=next(src.plans(req,NOW))
        with patch.object(wave.dwd,"acquire",return_value=(b"subset",{"processing":{"missing_values":"preserved"},"inventory":[]})) as crop:
            self.assertEqual(src.acquire(plan,65536).raw,b"subset")
            self.assertEqual(crop.call_args.args[:4],("EWAM",plan.run,[6,7],["swh"]))
        decoded={"fields":[("swh","meanSea",0)],"times":[plan.times[0]],
                 "resolution":(.1,.05),"box":list(plan.bounds),"run":grib.iso(plan.run)}
        row="2 swh meanSea 0 21 21 0.1 0.05 39 350 38 352 20261229 1200 20261229 1800 140229 instant 6 6 1 10 0 3 regular_ll 1 441 21 1.35 2.74 m\n"
        with patch.object(grib.subprocess,"run") as process:
            process.return_value.stdout=row
            self.assertEqual(grib.validate_grib("wave.grib2",decoded),1)
            for altered in (row.replace("0.1 0.05","0.05 0.1"),row.replace("0.1 0.05","0.1 0.1"),row.replace("21 21","21 11")):
                process.return_value.stdout=altered
                with self.assertRaises(ValueError):
                    grib.validate_grib("wave.grib2",decoded)

    def test_coverage_and_time_limits(self):
        src=wave.EwamSource()
        cap=src.capabilities()[0]
        self.assertEqual(cap["gridResolutionDegrees"],{"longitude":.1,"latitude":.05})
        self.assertEqual(cap["coverageBounds"],[-10.5,30,42,66])
        self.assertEqual(cap["stepHoursMultiple"],1)
        for k,v in (("west",-10.55),("south",38.025),("north",67)):
            req=request();req["weather"]["bounds"][k]=v
            with self.assertRaises(grib.AcquisitionRejected):
                list(src.plans(req,NOW))
        req=request();req["weather"]["forecastHours"]=2
        with self.assertRaises(grib.AcquisitionRejected):
            list(src.plans(req,NOW))

from datetime import datetime, timezone
from unittest import TestCase
from unittest.mock import patch
from services.maritime import weather_gwam as gwam, weather_grib as grib
from services.maritime import weather_backend as backend
from services.maritime import weather_parameters as registry

NOW=datetime(2026,12,29,17,5,tzinfo=timezone.utc)

def request(params=None, step=3, hours=3):
    return {"type":"maritime.weather.request","version":1,"request_id":"a"*32,
       "weather":{"model":"GWAM","bounds":{"west":-10,"south":38,"east":-8,"north":39},
                  "parameters":list(gwam.PARAMETERS) if params is None else params,
                  "forecastHours":hours,"stepHours":step,
                  "resolutionDegrees":.25,"maxBytes":65536,"format":"grib2"}}

class GwamTests(TestCase):
    def test_native_mapping_and_timing(self):
        plans=list(gwam.GwamSource().plans(request(),NOW))
        self.assertEqual(len(plans),2)
        plan=plans[0]
        self.assertEqual(plan.run.hour,12)
        self.assertEqual([t.hour for t in plan.times],[18,21])
        self.assertEqual(len(plan.fields),11)
        self.assertIn(("shts","meanSea",0),plan.fields)
        self.assertEqual(registry.fields_for_model("GFS-WAVE")["wave_height_significant"],(("swh","surface",1),))
        self.assertEqual(registry.fields_for_model("GWAM")["wave_height_significant"],(("swh","meanSea",0),))
        manifest=plan.manifest("a"*32,b"x","forecast.grib2")
        self.assertEqual(backend.plan_for_manifest(request(),manifest,NOW)["fields"],list(plan.fields))
        manifest["fields"][0][1]="surface"
        with self.assertRaises(ValueError):
            backend.plan_for_manifest(request(),manifest,NOW)

    def test_explicit_bounds_and_field_time_budget(self):
        src=gwam.GwamSource()
        for req in (request(["swell_1_height"]),request(step=1,hours=1),request(hours=6)):
            with self.assertRaises(grib.AcquisitionRejected):
                list(src.plans(req,NOW))
        req=request(["wave_height_significant"]);req["weather"]["bounds"]["east"]=-8.1
        with self.assertRaises(grib.AcquisitionRejected):
            list(src.plans(req,NOW))

    def test_crop_worker_contract_and_common_decoder(self):
        src=gwam.GwamSource()
        plan=next(src.plans(request(["wave_height_significant"]),NOW))
        with patch.object(gwam.dwd,"acquire",return_value=(b"subset",{"processing":{"missing_values":"preserved"},"inventory":[]})) as crop:
            self.assertEqual(src.acquire(plan,65536).raw,b"subset")
            self.assertEqual(crop.call_args.args[2:4],([6,9],["swh"]))
        decoded={"fields":[("swh","meanSea",0)],"times":[plan.times[0]],
                 "resolution":.25,"box":list(plan.bounds),"run":grib.iso(plan.run)}
        row="2 swh meanSea 0 9 5 0.25 0.25 39 350 38 352 20261229 1200 20261229 1800 140229 instant 6 6 1 10 0 3 regular_ll 1 45 21 1.35 2.74 m\n"
        with patch.object(grib.subprocess,"run") as process:
            process.return_value.stdout=row
            self.assertEqual(grib.validate_grib("wave.grib2",decoded),1)
            process.return_value.stdout=row.replace("regular_ll 1","regular_ll 0")
            with self.assertRaises(ValueError):
                grib.validate_grib("wave.grib2",decoded)

from datetime import datetime, timezone
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs,urlparse
from services.maritime import weather_wave_gfs as wave, weather_grib as grib
from services.maritime import weather_parameters as registry

NOW=datetime(2026,12,28,18,5,tzinfo=timezone.utc)

def request(params=None):
    return {"type":"maritime.weather.request","version":1,"request_id":"a"*32,
       "weather":{"model":"GFS-WAVE","bounds":{"west":-10,"south":38,"east":-8,"north":39},
                  "parameters":list(wave.PARAMETERS) if params is None else params,
                  "forecastHours":1,"stepHours":1,"resolutionDegrees":.25,
                  "maxBytes":65536,"format":"grib2"}}

def frame():
    return b"GRIB"+b"\0\0\0\2"+(20).to_bytes(8,"big")+b"7777"

class WaveTests(unittest.TestCase):
    def test_exact_model_filter_and_eastern_padding(self):
        plan=next(wave.plans(request(),NOW))
        self.assertEqual(plan.bounds,(-10,38,-8,39))
        self.assertEqual(plan.model,"GFS-WAVE")
        self.assertEqual(len(plan.fields),9)
        q=parse_qs(urlparse(wave.filter_url(plan,plan.times[0])).query)
        self.assertEqual(q["file"],["gfswave.t12z.global.0p25.f007.grib2"])
        self.assertEqual(q["rightlon"],["-7.75"])
        self.assertEqual(q["leftlon"],["-10.0"])
        self.assertEqual(q["lev_surface"],["on"])
        self.assertEqual(q["lev_1_in_sequence"],["on"])
        self.assertNotIn("lev_2_in_sequence",q)
        self.assertEqual({k[4:] for k in q if k.startswith("var_")},set(wave.VAR_NAMES))
        for bad in (["wind"],["cape_surface"]):
            with self.assertRaises(grib.AcquisitionRejected):
                list(wave.plans(request(bad),NOW))
        r=request();r["weather"]["bounds"]["east"]=-8.1
        with self.assertRaises(grib.AcquisitionRejected):
            list(wave.plans(r,NOW))

    def test_keeps_fields_and_original_message_bytes(self):
        plan=next(wave.plans(request(),NOW))
        source=wave.GfsWaveSource()
        source.fetch=Mock(return_value=frame()*9)
        result=source.acquire(plan,360)
        self.assertEqual(result.raw,frame()*18)
        self.assertEqual(result.processing["missing_values"],"preserved")
        self.assertEqual(source.fetch.call_count,2)
        self.assertIn("f008",source.fetch.call_args_list[0].args[0])
        self.assertEqual(source.fetch.call_args_list[1].args[1],180)
        with self.assertRaises(ValueError):
            source.acquire(plan,359)

    def test_exact_geometry_raw_code_mask_and_ranges(self):
        field=("swh","surface",1)
        plan={"fields":[field],"times":[datetime(2026,12,28,19,tzinfo=timezone.utc)],
              "resolution":.25,"box":[-10,38,-8,39],"run":"2026-12-28T12:00:00Z"}
        base="2 swh surface 1 9 5 0.25 0.25 38 350 39 352 20261228 1200 20261228 1900"
        suffix=" 140229 instant 7 7 1 10 0 3 regular_ll 1 45 21 1.35 2.74 m\n"
        with patch.object(grib.subprocess,"run") as process:
            process.return_value.stdout=base+suffix
            self.assertEqual(grib.validate_grib("wave.grib2",plan),1)
            process.return_value.stdout=base+suffix.replace("45 21 1.35 2.74","45 45 MISSING MISSING")
            self.assertEqual(grib.validate_grib("wave.grib2",plan),1)
            for row in (base.replace("9 5","8 5").replace("39 352","39 351.75")+suffix.replace("45 21","40 21"),
                        base+suffix.replace("10 0 3","10 0 4"),
                        base+suffix.replace("regular_ll 1","regular_ll 0"),
                        base+suffix.replace("1.35 2.74","-1 2.74"),
                        base+suffix.replace("2.74 m","2.74 K")):
                process.return_value.stdout=row
                with self.assertRaises(ValueError):
                    grib.validate_grib("wave.grib2",plan)

    def test_field_semantics_and_partition(self):
        for product,(field,pid,code,units) in registry.WAVE_PRODUCTS.items():
            self.assertEqual(grib.FIELDS[product],(field,))
            self.assertEqual(grib.WAVE_CODES[field],code)
            self.assertTrue(registry.matches_statistics(field,pid,"instant",7,7,1))
            self.assertTrue(registry.matches_units(field,units))
        self.assertEqual(grib.FIELDS["swell_1_height"],(("shts","orderedSequenceData",1),))
        self.assertNotEqual(grib.FIELDS["swell_1_height"],grib.FIELDS["wave_height_significant"])

if __name__=="__main__":
    unittest.main()

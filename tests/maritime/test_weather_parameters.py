from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs,urlparse
from services.maritime import weather_parameters as registry, weather_grib as grib
from services.maritime import weather_meteofrance as mf, weather_backend as backend
from services.maritime import weather_gfs as gfs, weather_icon as icon

NOW=datetime(2026,12,28,17,5,tzinfo=timezone.utc)
GUST=("max_i10fg","heightAboveGround",10)
TEMP=("2t","heightAboveGround",2)

def request(model,params):
    return {"type":"maritime.weather.request","version":1,"request_id":"a"*32,
       "weather":{"model":model,"bounds":{"west":-5,"south":46,"east":-4.5,"north":46.5},
                  "parameters":params,"forecastHours":1,"stepHours":1,
                  "resolutionDegrees":{"AROME":.025,"ARPEGE":.1,"GFS":.25,"ICON-EU":.0625}[model],
                  "maxBytes":65536,"format":"grib2"}}

class ParameterTests(unittest.TestCase):
    def test_exact_registry_no_unverified_parameter(self):
        self.assertEqual(grib.FIELDS["gust_10m_1h_max"],(GUST,))
        self.assertEqual(grib.FIELDS["air_temperature_2m"],(TEMP,))
        for p in ("cape","sst","surface_temperature"):
            self.assertNotIn(p,grib.FIELDS)
        self.assertEqual(grib.FIELDS["wind"],(("10u","heightAboveGround",10),("10v","heightAboveGround",10)))

    def test_statistics_guard(self):
        self.assertTrue(registry.matches_statistics(GUST,"237318","max","6","7","1"))
        self.assertFalse(registry.matches_statistics(GUST,"237318","max","0","7","1"))
        self.assertFalse(registry.matches_statistics(GUST,"237318","instant","7","7","1"))
        self.assertFalse(registry.matches_statistics(GUST,"237318","max","6","7","0"))
        self.assertFalse(registry.matches_statistics(GUST,"0","max","6","7","1"))
        self.assertTrue(registry.matches_statistics(TEMP,"167","instant","7","7","1"))
        self.assertFalse(registry.matches_statistics(TEMP,"167","avg","6","7","1"))

    def test_decoder_checks_gust_statistics_not_just_name(self):
        plan={"fields":[GUST],"times":[datetime(2026,12,28,19,tzinfo=timezone.utc)],
              "resolution":.025,"box":[-5,46,-4.5,46.5],"run":"2026-12-28T12:00:00Z"}
        row="2 max_i10fg heightAboveGround 10 21 21 0.025 0.025 46.5 355 46 355.5 20261228 1200 20261228 1900"
        with patch.object(grib.subprocess,"run") as process:
            process.return_value.stdout=row+" 237318 max 6 7 1 m s**-1\n"
            self.assertEqual(grib.validate_grib("test.grib2",plan),1)
            self.assertIn("stepUnits:i",process.call_args.args[0][2])
            process.return_value.stdout=row+" 237318 max 0 7 1 m s**-1\n"
            with self.assertRaises(ValueError):
                grib.validate_grib("test.grib2",plan)

    def test_model_capability_and_exact_subset(self):
        with TemporaryDirectory() as path:
            key=Path(path)/"key"
            key.write_text("test-only")
            key.chmod(0o600)
            arome=mf.MeteoFranceSource("AROME",key)
            arpege=mf.MeteoFranceSource("ARPEGE",key)
            self.assertIn("gust_10m_1h_max",arome.capabilities()[0]["parameters"])
            self.assertNotIn("air_temperature_2m",arome.capabilities()[0]["parameters"])
            self.assertIn("air_temperature_2m",arpege.capabilities()[0]["parameters"])
            arome.fetch=Mock()
            with self.assertRaises(grib.AcquisitionRejected):
                list(arome.plans(request("AROME",["air_temperature_2m"]),NOW))
            arome.fetch.assert_not_called()
            contents="".join(f"<CoverageId>{mf.COVERAGES[f][0]}___2026-12-28T12.00.00Z</CoverageId>" for f in (GUST,TEMP))
            arpege.fetch=Mock(return_value=("<Capabilities>"+contents+"</Capabilities>").encode())
            plan=next(arpege.plans(request("ARPEGE",["gust_10m_1h_max","air_temperature_2m"]),NOW))
            self.assertEqual(set(plan.fields),{GUST,TEMP})
            for f,h in [(GUST,10),(TEMP,2)]:
                q=parse_qs(urlparse(mf.coverage_url(plan,f,plan.times[0])).query)
                self.assertIn(f"height({h})",q["subset"])
                self.assertTrue(q["coverageid"][0].startswith(mf.COVERAGES[f][0]))
        for src,model,unsupported in [(gfs.GfsSource(),"GFS","gust_10m_1h_max"),
                                      (icon.IconSource(),"ICON-EU","gust_instant")]:
            with self.assertRaises(grib.AcquisitionRejected):
                list(src.plans(request(model,[unsupported]),NOW))

    def test_expanded_model_mapping_and_budget(self):
        params=["wind","pressure","gust_instant","air_temperature_2m","cape_surface"]
        plan=next(gfs.plans(request("GFS",params),NOW))
        self.assertEqual(gfs.GfsSource().capabilities()[0]["parameters"],params)
        groups=gfs.field_groups(plan.fields)
        self.assertEqual([len(g) for g in groups],[3,2,1])
        q=[parse_qs(urlparse(gfs.filter_url(plan,plan.times[0],g)).query) for g in groups]
        self.assertIn("var_GUST",q[1]); self.assertIn("var_CAPE",q[1])
        self.assertNotIn("var_TMP",q[1]); self.assertNotIn("lev_surface",q[2])
        self.assertIn("var_TMP",q[2]); self.assertIn("lev_2_m_above_ground",q[2])
        source=gfs.GfsSource()
        frame=b"GRIB"+b"\0\0\0\2"+(20).to_bytes(8,"big")+b"7777"
        source.fetch=Mock(side_effect=[frame*len(group) for _ in plan.times for group in groups])
        self.assertEqual(len(source.acquire(plan,240)),240)
        self.assertEqual(source.fetch.call_count,6)
        bad=request("GFS",params); bad["weather"]["forecastHours"]=8
        with self.assertRaises(grib.AcquisitionRejected):
            list(gfs.plans(bad,NOW))
        params=["wind","pressure","gust_10m_1h_max","air_temperature_2m","cape_mean_layer"]
        plan=next(icon.plans(request("ICON-EU",params),NOW))
        self.assertEqual(icon.IconSource().capabilities()[0]["parameters"],params)
        self.assertEqual(set(icon.PARAMS[f] for f in plan.fields),
                         {"U_10M","V_10M","PMSL","VMAX_10M","T_2M","CAPE_ML"})
        bad=request("ICON-EU",params); bad["weather"]["forecastHours"]=8
        with self.assertRaises(grib.AcquisitionRejected):
            list(icon.plans(bad,NOW))
        for field,pid in [(("gust","surface",0),260065),
                          (("cape","surface",0),59),
                          (("CAPE_ML","unknown",0),500153)]:
            self.assertTrue(registry.matches_statistics(field,pid,"instant",7,7,1))
            self.assertFalse(registry.matches_statistics(field,pid,"max",6,7,1))
        self.assertFalse(registry.matches_units(("cape","surface",0),"K"))
        self.assertTrue(registry.matches_units(("CAPE_ML","unknown",0),"J kg-1"))

if __name__=="__main__":
    unittest.main()

"""Portable DWD acquisition tests; scientific crop is validated on NUC2."""
from datetime import datetime, timezone
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"services/maritime"))
import weather_wave_dwd as dwd

RUN=datetime(2026,12,29,12,tzinfo=timezone.utc)
BOX=(-10,38,-8,39)

class DwdWaveTests(unittest.TestCase):
    def test_native_geometry(self):
        for model,nx,ny in [("GWAM",9,5),("EWAM",21,21)]:
            x,y=dwd.selection(model,BOX)
            self.assertEqual((len(x),len(y)),(nx,ny))
        x,y=dwd.selection("GWAM",(-.5,38,.5,39))
        self.assertEqual(x,(1438,1439,0,1,2))
    def test_ewam_coverage_and_alignment(self):
        for box in [(-11,38,-8,39),(-10,38,-8.05,39),(-10,38,-8,39.01)]:
            with self.assertRaises(ValueError):
                dwd.selection("EWAM",box)
    def test_forecast_cadence_and_bounds(self):
        with self.assertRaises(ValueError):
            dwd.validate_plan("GWAM",RUN,[1],["swh"],BOX)
        with self.assertRaises(ValueError):
            dwd.validate_plan("EWAM",RUN,[79],["swh"],BOX)
        dwd.validate_plan("EWAM",RUN,[1,2],["swh"],BOX)
    def test_field_semantics_and_url(self):
        self.assertEqual(dwd.PRODUCTS["tm10"][0],"wave_energy_period")
        self.assertEqual(dwd.PRODUCTS["shts"][0],"swell_total_height")
        self.assertEqual(dwd.field_url("GWAM",RUN,3,"swh"),
             dwd.BASE+"/gwam/grib/12/swh/GWAM_SWH_2026122912_003.grib2.bz2")
    def test_mock_acquisition_provenance(self):
        with patch.object(dwd,"crop",return_value=(b"abcd",2)):
            raw,meta=dwd.acquire("EWAM",RUN,[3],["swh","tm10"],BOX,20,
                                loader=lambda *args: b"mock")
        self.assertEqual(raw,b"abcdabcd")
        self.assertEqual(meta["grid"],{"Ni":21,"Nj":21,"longitudeDegrees":.1,"latitudeDegrees":.05})
        self.assertEqual(meta["message_count"],2)
        self.assertEqual(meta["inventory"][0]["missing"],2)
        self.assertEqual(meta["sha256"],dwd.digest(raw))
    def test_file_budget(self):
        with patch.object(dwd,"crop",return_value=(b"abcd",0)):
            with self.assertRaisesRegex(ValueError,"file budget"):
                dwd.acquire("GWAM",RUN,[3],["swh"],BOX,3,loader=lambda *args:b"mock")

if __name__=="__main__":
    unittest.main()

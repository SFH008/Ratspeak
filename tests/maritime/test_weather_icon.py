from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, MagicMock, patch
from urllib.error import HTTPError

import numpy as np
from services.maritime import weather_icon as icon, weather_acquisition as acq

NOW = datetime(2026,12,28,16,5,tzinfo=timezone.utc)

def request(rid="a"*32):
    return {"type":"maritime.weather.request","version":1,"request_id":rid,
            "weather":{"model":"ICON-EU","bounds":{"west":-5,"south":46,"east":-4.5,"north":46.5},
            "parameters":["wind","pressure"],"forecastHours":1,"stepHours":1,
            "resolutionDegrees":.0625,"maxBytes":65536,"format":"grib2"}}

def frame():
    return b"GRIB"+b"\0\0\0\2"+(20).to_bytes(8,"big")+b"7777"


class IconTests(unittest.TestCase):
    def test_exact_plan_and_dwd_v1_paths(self):
        plan = next(icon.plans(request(),NOW))
        self.assertEqual(acq.grib.iso(plan.run),"2026-12-28T12:00:00Z")
        self.assertEqual([x.hour for x in plan.times],[17,18])
        self.assertEqual(icon.field_url(plan.run,"PMSL",5),
            icon.BASE+"PMSL/r/2026-12-28T12%3A00/s/PT005H00M.grib2")
        self.assertTrue(icon.field_url(plan.run,"CLAT",0).endswith("/CLAT/r/2026-12-28T12%3A00/s/PT000H00M.grib2"))
        for change in ({"resolutionDegrees":.25},{"model":"GFS"},{"forecastHours":9}):
            bad=request(); bad["weather"].update(change)
            with self.assertRaises(ValueError):
                list(icon.plans(bad,NOW))

    def test_spherical_mapping_and_distance_guard(self):
        lat=np.array([46,46,46.0625,46.0625])
        lon=np.array([-5,-4.9375,-5,-4.9375])
        ix,d,ni,nj=icon.mapping(lat,lon,(-5,46,-4.9375,46.0625),.0625)
        np.testing.assert_array_equal(ix,[0,1,2,3])
        self.assertLess(d,1e-6)
        self.assertEqual((ni,nj),(2,2))
        with self.assertRaisesRegex(ValueError,"outside the source extent"):
            icon.mapping(lat,lon,(-5,47,-4.9375,47.0625),.0625)

    def test_download_bounded_and_only_404_is_run_fallback(self):
        opener=MagicMock()
        response=Mock(headers={"Content-Length":"20"})
        response.read.return_value=frame()
        opener.open.return_value.__enter__.return_value=response
        source=icon.IconSource(opener)
        run=next(icon.plans(request(),NOW)).run
        self.assertEqual(source.fetch(run,"CLAT",0),frame())
        self.assertEqual(source.remaining,icon.MAX_DOWNLOAD-20)
        source.remaining=19
        with self.assertRaises(ValueError):
            source.fetch(run,"CLAT",0)
        source.remaining=100
        opener.open.side_effect=HTTPError("https://example.invalid",404,"not found",{},None)
        with self.assertRaises(acq.SourceUnavailable):
            source.fetch(run,"PMSL",1)

    def test_remapping_evidence_survives_exact_subset_cache(self):
        plan=next(icon.plans(request(),NOW))
        source=Mock()
        source.plans.side_effect=lambda *args:iter([plan])
        source.acquire.return_value=acq.Acquired(frame()*6,{"method":"nearest-neighbour","source_grid_uuid":icon.GRID,
                                                           "source_sha256":{"CLAT-000.grib2":"a"*64}})
        with TemporaryDirectory() as root:
            root=Path(root)
            worker=acq.AcquisitionBackend(source,acq.SubsetCache(root/"cache"),clock=lambda:NOW)
            with patch.object(acq.grib,"validate_grib",return_value=6):
                a=worker.fulfil(request(),root/"first.grib2")
                b=worker.fulfil(request("b"*32),root/"second.grib2")
            self.assertEqual(a["processing"]["acquisition"],"on_demand")
            self.assertEqual(b["processing"]["acquisition"],"cached_subset")
            self.assertEqual(b["processing"]["source_grid_uuid"],icon.GRID)
            self.assertEqual(a["source_version"],b["source_version"])
            source.acquire.assert_called_once()

    def test_native_provider_delegates_exact_request_to_system_python(self):
        import json
        with TemporaryDirectory() as root:
            root=Path(root)
            output=root/"forecast.grib2"
            worker=icon.SystemIconBackend(acq.SubsetCache(root/"cache"))
            req=request()
            result={"request_id":req["request_id"],"processing":{"method":"nearest-neighbour"}}
            with patch.object(icon.subprocess,"run",return_value=Mock(returncode=0,stdout=json.dumps(result))) as child:
                self.assertEqual(worker.fulfil(req,output),result)
                args=child.call_args
                self.assertEqual(args.args[0][0],"/usr/bin/python3")
                self.assertEqual(json.loads(args.kwargs["input"]),req)
                self.assertEqual(args.kwargs["timeout"],icon.WORKER_TIMEOUT)
            with patch.object(icon.subprocess,"run",return_value=Mock(returncode=2,stdout="")):
                with self.assertRaisesRegex(ValueError,"acquisition unavailable"):
                    worker.fulfil(req,output)
            with patch.object(icon.subprocess,"run",return_value=Mock(returncode=2,stdout='{"code":"unsupported_area"}')):
                with self.assertRaises(acq.grib.AcquisitionRejected) as caught:
                    worker.fulfil(req,output)
                self.assertEqual(caught.exception.code,"unsupported_area")
            self.assertFalse(output.exists())


if __name__=="__main__":
    unittest.main()

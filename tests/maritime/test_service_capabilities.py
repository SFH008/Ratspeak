import json
from datetime import datetime, timezone, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock
from services.maritime import service_capabilities as cap, weather_backend as backend, weather_provider as provider

class CapabilitiesTests(unittest.TestCase):
    def test_inventory_and_explicit_job(self):
        now=datetime.now(timezone.utc)
        rid="c"*32
        request={"type":cap.REQUEST,"version":1,"request_id":rid}
        with TemporaryDirectory() as d:
            root=Path(d)
            for name in ("GFS","ICON-EU"):
                (root/f"{name}.grib2").write_bytes(b"fixture")
                m={"type":"maritime.weather.response","version":1,"model":name,
                   "filename":f"{name}.grib2","size":7,"sha256":"a"*64,"bounds":[-5,46,-4.5,46.5],
                   "run":backend.grib.iso(now-timedelta(hours=1)),
                   "forecast_times":[backend.grib.iso(now+timedelta(hours=i)) for i in (1,2)],
                   "fields":[["10u","heightAboveGround",10],["10v","heightAboveGround",10]],
                   "resolutionDegrees":0.25}
                (root/f"{name}.json").write_text(json.dumps(m))
            worker=backend.LocalBackend(root)
            ledger=provider.Ledger(root/"jobs.sqlite3")
            send=Mock(return_value="delivered")
            try:
                self.assertEqual(provider.handle_job(ledger,worker,root,("a"*32,rid,json.dumps(request)),65536,send),"delivered")
                reply=send.call_args.args[1]
                self.assertEqual(reply["request_id"],rid)
                self.assertEqual({x["model"] for x in reply["services"][0]["datasets"]},{"GFS","ICON-EU"})
                for dataset in reply["services"][0]["datasets"]:
                    self.assertEqual(dataset["stepHours"],1)
                    self.assertTrue(dataset["parametersExact"])
                self.assertIsNone(send.call_args.args[2])
                self.assertEqual(provider.handle_job(ledger,worker,root,("a"*32,rid,json.dumps(request)),65536,send),"duplicate")
                send.assert_called_once()
            finally:
                ledger.close()
    def test_malformed_request(self):
        self.assertFalse(cap.valid_request({"type":cap.REQUEST,"version":1,"request_id":"bad"}))

    def test_irregular_interval_and_extra_fields_are_not_declared_exact(self):
        now=datetime.now(timezone.utc)
        with TemporaryDirectory() as d:
            root=Path(d)
            (root/"sample.grib2").write_bytes(b"fixture")
            m={"type":"maritime.weather.response","version":1,"model":"GFS",
               "filename":"sample.grib2","size":7,"sha256":"a"*64,"bounds":[-5,46,-4.5,46.5],
               "run":backend.grib.iso(now-timedelta(hours=1)),
               "forecast_times":[backend.grib.iso(now+timedelta(hours=i)) for i in (1,2,4)],
               "fields":[["10u","heightAboveGround",10],["10v","heightAboveGround",10],["sst","surface",0]],
               "resolutionDegrees":0.25}
            (root/"sample.json").write_text(json.dumps(m))
            row=cap.prepared_inventory(backend.LocalBackend(root),now,65536)[0]
            self.assertNotIn("stepHours",row)
            self.assertFalse(row["parametersExact"])

    def test_on_demand_capabilities_do_not_fetch(self):
        from services.maritime import weather_acquisition as acquisition, weather_gfs as gfs
        with TemporaryDirectory() as d:
            root=Path(d)
            opener=Mock()
            source=gfs.GfsSource(opener=opener)
            worker=acquisition.AcquisitionBackend(source,acquisition.SubsetCache(root/"cache"))
            request={"type":cap.REQUEST,"version":1,"request_id":"d"*32}
            reply=cap.response(worker,request,65536)["services"][0]
            self.assertEqual(reply["inventory"],"on_demand")
            self.assertEqual(reply["datasets"],[])
            self.assertEqual(reply["sources"][0]["model"],"GFS")
            self.assertEqual(reply["sources"][0]["maxTimes"],25)
            self.assertEqual(reply["sources"][0]["resolutionDegrees"],.25)
            self.assertEqual(reply["maxBytes"],65536)
            opener.open.assert_not_called()

    def test_icon_capabilities_describe_remapping_without_spawning_worker(self):
        from services.maritime import weather_icon as icon, weather_acquisition as acquisition
        with TemporaryDirectory() as root:
            worker=icon.SystemIconBackend(acquisition.SubsetCache(Path(root)/"cache"))
            req={"type":cap.REQUEST,"version":1,"request_id":"e"*32}
            reply=cap.response(worker,req,65536)["services"][0]
            self.assertEqual(reply["inventory"],"on_demand")
            self.assertEqual(reply["datasets"],[])
            source=reply["sources"][0]
            self.assertEqual(source["model"],"ICON-EU")
            self.assertEqual(source["gridProcessing"],"nearest-neighbour")
            self.assertEqual(source["coverageBounds"],list(icon.COVERAGE_BOUNDS))
            self.assertEqual(source["resolutionDegrees"],.0625)

    def test_known_acquisition_rejection_returns_fixed_code_and_no_attachment(self):
        from services.maritime import weather_gfs as gfs, weather_acquisition as acquisition
        with TemporaryDirectory() as d:
            root=Path(d)
            worker=acquisition.AcquisitionBackend(gfs.GfsSource(),acquisition.SubsetCache(root/"cache"))
            req={"type":"maritime.weather.request","version":1,"request_id":"f"*32,
                 "weather":{"model":"GFS","bounds":{"west":-5,"south":46,"east":-4.5,"north":46.5},
                            "parameters":["wind","pressure"],"forecastHours":1,"stepHours":1,
                            "resolutionDegrees":.025,"maxBytes":65536,"format":"grib2"}}
            ledger=provider.Ledger(root/"jobs.sqlite3")
            send=Mock(return_value="delivered")
            try:
                self.assertEqual(provider.handle_job(ledger,worker,root,("a"*32,req["request_id"],json.dumps(req)),65536,send),"delivered")
                self.assertEqual(send.call_args.args[1]["code"],"unsupported_grid")
                self.assertIsNone(send.call_args.args[2])
            finally:
                ledger.close()

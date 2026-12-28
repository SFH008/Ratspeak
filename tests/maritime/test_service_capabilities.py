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
                   "forecast_times":[backend.grib.iso(now+timedelta(hours=1))],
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
                self.assertIsNone(send.call_args.args[2])
                self.assertEqual(provider.handle_job(ledger,worker,root,("a"*32,rid,json.dumps(request)),65536,send),"duplicate")
                send.assert_called_once()
            finally:
                ledger.close()
    def test_malformed_request(self):
        self.assertFalse(cap.valid_request({"type":cap.REQUEST,"version":1,"request_id":"bad"}))

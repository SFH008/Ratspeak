import copy
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image
from services.maritime import weather_satellite_test as image
from services.maritime import weather_provider as provider
from services.maritime import weather_backend as backend
from services.maritime import service_capabilities as cap

LIMIT=1024*1024
OWNER=b"c"*16
SENDER=b"b"*16


def request(profile="compact",budget=96*1024,rid="a"*32):
    return {"type":image.REQUEST,"version":1,"request_id":rid,
            "imagery":{"product":image.PRODUCT,"profile":profile,"maxBytes":budget}}


class SyntheticTests(unittest.TestCase):
    def test_profiles(self):
        for profile,(w,h,budget) in image.PROFILES.items():
            r=request(profile,budget)
            m,data=image.generate(r,LIMIT)
            self.assertEqual(image.verify(r,data,m,LIMIT),(m,data))
            self.assertTrue(m["synthetic"])
            self.assertNotIn("requested_observation_at",m)
            with Image.open(io.BytesIO(data)) as decoded:
                self.assertEqual(decoded.size,(w,h))
                self.assertEqual(decoded.format,"WEBP")
        self.assertEqual([p["maxBytes"] for p in image.capability(32*1024)["profiles"]],[32768]*3)

    def test_invalid_requests(self):
        for key,value in (("product","mtg-infrared"),("profile","auto"),("maxBytes",True),
                          ("maxBytes",96*1024+1),("maxBytes",0)):
            r=request()
            r["imagery"][key]=value
            with self.assertRaisesRegex(image.ImageryError,"invalid_request"):
                image.generate(r,LIMIT)
        r=request()
        r["imagery"]["url"]="https://example.com"
        with self.assertRaisesRegex(image.ImageryError,"invalid_request"):
            image.generate(r,LIMIT)
        with self.assertRaisesRegex(image.ImageryError,"imagery_too_large"):
            image.generate(request(budget=1),LIMIT)

    def test_integrity(self):
        r=request()
        m,data=image.generate(r,LIMIT)
        for key,value in (("synthetic",False),("width",324),("sha256","0"*64),
                          ("source_id","EUMETSAT:EUMETView"),("generated_at","not a date")):
            bad=dict(m,**{key:value})
            with self.assertRaisesRegex(image.ImageryError,"imagery_invalid"):
                image.verify(r,data,bad,LIMIT)
        bad=data[:-1]+bytes([data[-1]^1])
        with self.assertRaisesRegex(image.ImageryError,"imagery_invalid"):
            image.verify(r,bad,m,LIMIT)
        bad=b"not an image"
        with self.assertRaisesRegex(image.ImageryError,"imagery_invalid"):
            image.verify(r,bad,image.manifest(r,bad,m["generated_at"]),LIMIT)

    def test_signed_allowlisted_request(self):
        r=request()
        msg=SimpleNamespace(signature_validated=True,destination_hash=OWNER,source_hash=SENDER,
                            content=json.dumps(r).encode())
        self.assertEqual(provider.auth_request(msg,OWNER,{SENDER})[:2],(SENDER.hex(),r["request_id"]))
        self.assertIsNone(provider.auth_request(msg,OWNER,set()))
        self.assertIsNone(provider.auth_request(msg,SENDER,{SENDER}))
        msg.signature_validated=False
        self.assertIsNone(provider.auth_request(msg,OWNER,{SENDER}))

    def test_ledger_opt_in_and_no_live_route(self):
        with TemporaryDirectory() as d:
            root=Path(d)
            ledger=provider.Ledger(root/"jobs.sqlite3")
            worker=backend.LocalBackend(root)
            send=Mock(return_value="delivered")
            def job(r,enabled=False):
                return provider.handle_job(ledger,worker,root,(SENDER.hex(),r["request_id"],json.dumps(r)),
                                           LIMIT,send,imagery_test=enabled)
            try:
                with patch.object(image,"fulfil",side_effect=lambda r,l,p:image.generate(r,l)) as fulfil:
                    job(request())
                    self.assertEqual(send.call_args.args[1]["code"],"imagery_disabled")
                    self.assertIsNone(send.call_args.args[2])
                    fulfil.assert_not_called()
                    r=request(rid="d"*32)
                    job(r,True)
                    self.assertTrue(send.call_args.args[1]["synthetic"])
                    self.assertIsInstance(send.call_args.args[2],bytes)
                    self.assertEqual(job(r,True),"duplicate")
                    conflicting=copy.deepcopy(r)
                    conflicting["imagery"]["maxBytes"]=1
                    self.assertEqual(job(conflicting,True),"conflict")
                    fulfil.assert_called_once()
                    bad=request(rid="e"*32)
                    bad["imagery"]["product"]="mtg-infrared"
                    job(bad,True)
                    self.assertEqual(send.call_args.args[1]["code"],"invalid_request")
                    self.assertIsNone(send.call_args.args[2])
                for enabled,rid in ((False,"1"*32),(True,"2"*32)):
                    job({"type":cap.REQUEST,"version":1,"request_id":rid},enabled)
                    products=[x["product"] for x in send.call_args.args[1]["services"]]
                    self.assertEqual(products,["forecast.grib2"]+(["satellite.test.image"] if enabled else []))
            finally:
                ledger.close()

    def test_worker_boundary(self):
        with TemporaryDirectory() as d:
            m,data=image.fulfil(request(),LIMIT,Path(d)/"job")
            self.assertEqual(m["sha256"],image.digest(data))
            with self.assertRaisesRegex(image.ImageryError,"imagery_too_large"):
                image.fulfil(request(budget=1),LIMIT,Path(d)/"small")


if __name__=="__main__":
    unittest.main()

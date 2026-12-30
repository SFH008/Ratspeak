import copy
from datetime import datetime, timedelta, timezone
from email.message import Message
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image
from services.maritime import weather_satellite_live as live
from services.maritime import weather_satellite_eumetsat as sat
from services.maritime import weather_provider as provider
from services.maritime import weather_backend as backend
from services.maritime import service_capabilities as cap

LIMIT=1024*1024
SENDER=b"b"*16
OWNER=b"c"*16


def request(product="mtg-infrared", profile="compact", budget=96*1024, rid="a"*32):
    return {"type":live.REQUEST,"version":1,"request_id":rid,
            "imagery":{"product":product,"profile":profile,"maxBytes":budget}}


class LiveTests(unittest.TestCase):
    def fixture(self, r, warning="exact", age=20):
        product=r["imagery"]["product"]
        layer,_,cadence=live.PRODUCTS[product]
        self.nominal=sat.iso(datetime.now(timezone.utc).replace(second=0,microsecond=0)-timedelta(minutes=age))
        w,h,_=live.PROFILES[r["imagery"]["profile"]]
        raw=io.BytesIO()
        im=Image.new("RGBA",(w,h),(12,34,55,255))
        im.putpixel((1,1),(255,100,50,0))
        # Nonuniform fixture, not an actual observation.
        im.save(raw,format="PNG")
        self.raw=raw.getvalue()
        xml=f"""<WMS_Capabilities version="1.3.0"><Capability><Layer>
        <Layer><Name>{layer}</Name><Dimension name="time" nearestValue="1"
        default="{self.nominal}">{self.nominal}</Dimension></Layer>
        </Layer></Capability></WMS_Capabilities>""".encode()
        headers=Message()
        if warning=="exact":
            headers["Warning"]=f"99 Nearest value used: time={self.nominal[:-1]}.000Z ISO8601 ({layer})"
        elif warning=="mismatch":
            headers["Warning"]=f"99 Nearest value used: time=2020-01-01T00:00:00.000Z ISO8601 ({layer})"
        elif warning is not None:
            headers["Warning"]=warning
        self.calls=[]
        def fetch(url,limit,formats):
            self.calls.append(url)
            return (xml,Message()) if url==sat.CAPABILITIES_URL else (self.raw,headers)
        return fetch

    def test_all_products_and_profiles(self):
        for product in live.PRODUCTS:
            for profile,(_,_,budget) in live.PROFILES.items():
                with self.subTest(product=product,profile=profile):
                    r=request(product,profile,budget)
                    m,data=live.generate(r,LIMIT,self.fixture(r))
                    self.assertEqual(live.verify(r,data,m,LIMIT),(m,data))
                    self.assertEqual(m["requested_observation_at"],self.nominal)
                    self.assertEqual(m["selected_observation_at"],self.nominal)
                    self.assertEqual(m["time_evidence"],live.EVIDENCE_SELECTED)
                    self.assertFalse(m["synthetic"])
                    self.assertEqual(m["source_sha256"],live.digest(self.raw))
                    self.assertEqual(m["licence"],"CC-BY-4.0")
                    self.assertEqual("NASA" in m["attribution"],product=="mtg-geocolour")
                    with Image.open(io.BytesIO(data)) as a, Image.open(io.BytesIO(self.raw)) as b:
                        self.assertEqual(a.convert("RGBA").tobytes(),b.convert("RGBA").tobytes())
                    self.assertEqual(len(self.calls),2)
        self.assertEqual([x["maxBytes"] for x in live.capability(LIMIT)["profiles"]],[98304,393216,1048576])

    def test_time_evidence(self):
        r=request()
        m,_=live.generate(r,LIMIT,self.fixture(r,None))
        self.assertEqual(m["time_evidence"],live.EVIDENCE_ADVERTISED)
        self.assertIsNone(m["selected_observation_at"])
        self.assertIsNone(m["wms_warning"])
        for warning in ("mismatch","unknown warning"):
            with self.assertRaisesRegex(live.ImageryError,"imagery_time_unavailable"):
                live.generate(r,LIMIT,self.fixture(r,warning))
        with self.assertRaisesRegex(live.ImageryError,"imagery_time_unavailable"):
            live.generate(r,LIMIT,self.fixture(r,age=121))
        self.assertEqual(len(self.calls),1)
        with self.assertRaisesRegex(live.ImageryError,"imagery_time_unavailable"):
            live.generate(r,LIMIT,self.fixture(r,age=-6))

    def test_request_limits_no_fetch(self):
        for k,v in (("product","synthetic-europe"),("product",[]),("profile","auto"),
                    ("maxBytes",True),("maxBytes",0),("maxBytes",98305),("url","https://example.com")):
            r=request()
            r["imagery"][k]=v
            fetch=Mock()
            with self.assertRaisesRegex(live.ImageryError,"invalid_request"):
                live.generate(r,LIMIT,fetch)
            fetch.assert_not_called()
        r=request(budget=1)
        with self.assertRaisesRegex(live.ImageryError,"imagery_too_large"):
            live.generate(r,LIMIT,self.fixture(r))
        self.assertEqual(len(self.calls),2)

    def test_integrity(self):
        r=request()
        m,data=live.generate(r,LIMIT,self.fixture(r))
        for key,value in (("synthetic",True),("sha256","0"*64),("width",324),
                          ("source_url","http://example.com"),("attribution",""),
                          ("licence","none"),("source_size",0),("time_evidence","verified"),
                          ("selected_observation_at",None),("wms_warning","fake"),
                          ("capabilities_sha256","invalid"),("version",True)):
            with self.subTest(key=key):
                with self.assertRaises(live.ImageryError):
                    live.verify(r,data,dict(m,**{key:value}),LIMIT)
        with self.assertRaisesRegex(live.ImageryError,"imagery_invalid"):
            live.verify(r,data[:-1]+bytes([data[-1]^1]),m,LIMIT)
        with self.assertRaisesRegex(live.ImageryError,"imagery_time_unavailable"):
            live.verify(r,data,m,LIMIT,now=datetime.now(timezone.utc)+timedelta(hours=3))

    def test_auth_and_opt_in_ledger(self):
        r=request()
        msg=SimpleNamespace(signature_validated=True,destination_hash=OWNER,source_hash=SENDER,
                            content=json.dumps(r).encode())
        self.assertEqual(provider.auth_request(msg,OWNER,{SENDER})[:2],(SENDER.hex(),r["request_id"]))
        msg.signature_validated=False
        self.assertIsNone(provider.auth_request(msg,OWNER,{SENDER}))
        with TemporaryDirectory() as d:
            root=Path(d)
            ledger=provider.Ledger(root/"jobs.sqlite3")
            worker=backend.LocalBackend(root)
            send=Mock(return_value="delivered")
            def job(r,enabled=False):
                return provider.handle_job(ledger,worker,root,(SENDER.hex(),r["request_id"],json.dumps(r)),
                                           LIMIT,send,imagery_test=True,imagery_live=enabled)
            try:
                with patch.object(live,"fulfil",side_effect=lambda r,l,p:live.generate(r,l,self.fixture(r))) as fulfil:
                    job(r)
                    self.assertEqual(send.call_args.args[1]["code"],"imagery_disabled")
                    self.assertIsNone(send.call_args.args[2])
                    fulfil.assert_not_called()
                    r=request(rid="d"*32)
                    job(r,True)
                    self.assertEqual(send.call_args.args[1]["type"],live.RESPONSE)
                    self.assertIsInstance(send.call_args.args[2],bytes)
                    self.assertEqual(job(r,True),"duplicate")
                    conflicting=copy.deepcopy(r)
                    conflicting["imagery"]["maxBytes"]=1
                    self.assertEqual(job(conflicting,True),"conflict")
                    fulfil.assert_called_once()
                for enabled,rid in ((False,"1"*32),(True,"2"*32)):
                    job({"type":cap.REQUEST,"version":1,"request_id":rid},enabled)
                    products=[x["product"] for x in send.call_args.args[1]["services"]]
                    self.assertEqual(products,["forecast.grib2","satellite.test.image"]+
                                     (["satellite.live.image"] if enabled else []))
            finally:
                ledger.close()

    def test_worker_boundary(self):
        r=request()
        m,data=live.generate(r,LIMIT,self.fixture(r))
        with TemporaryDirectory() as d:
            root=Path(d)
            def worker(args,**kwargs):
                self.assertEqual(args[0],"/usr/bin/python3")
                self.assertEqual(kwargs["timeout"],150)
                out=Path(args[args.index("--output")+1])
                out.write_bytes(data)
                return SimpleNamespace(stdout=json.dumps(m))
            with patch.object(live.subprocess,"run",side_effect=worker):
                self.assertEqual(live.fulfil(r,LIMIT,root/"job"),(m,data))
            bad=dict(m,attribution="fake")
            with patch.object(live.subprocess,"run",side_effect=lambda args,**kw:(
                Path(args[args.index("--output")+1]).write_bytes(data),SimpleNamespace(stdout=json.dumps(bad)))[1]):
                with self.assertRaisesRegex(live.ImageryError,"imagery_invalid"):
                    live.fulfil(r,LIMIT,root/"bad")


if __name__=="__main__":
    unittest.main()

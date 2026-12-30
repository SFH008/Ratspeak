import io
import json
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from PIL import Image
from services.maritime import weather_chart_dwd as chart, weather_provider as provider
from services.maritime import weather_backend as backend, service_capabilities as cap

NOW = datetime(2026,12,29,19,tzinfo=timezone.utc)
LIMIT = 1048576

def request(product="dwd-europe-analysis", representation="lossless_webp", budget=LIMIT):
    return {"type":chart.REQUEST,"version":1,"request_id":"a"*32,
            "chart":{"product":product,"representation":representation,"maxBytes":budget}}

class ChartTests(unittest.TestCase):
    def setUp(self):
        im=Image.new("RGBA",(17,19),(23,33,45,0))
        im.putpixel((1,1),(255,2,4,255))
        out=io.BytesIO()
        im.save(out,format="PNG")
        self.raw=out.getvalue()
        self.filename="Z__C_EDZW_LATEST_tka01,ana_bwkman_dwdc_O_000000_000000_202612291800_WV12SW.png_LATEST_WV12SW.png"

    def loader(self,url,limit,mime):
        if mime=="text/html":
            names=[self.filename.replace("291800","291200"),self.filename,
                   self.filename.replace("291800","301800"),"https://evil.example/"+self.filename]
            return "".join(f'<a href="{n}">x</a>' for n in names).encode(),None
        self.assertEqual(url,chart.BASE+"analysis/"+self.filename.replace(",","%2C"))
        return self.raw,format_datetime(NOW,usegmt=True)

    def test_lossless_and_original(self):
        for representation in chart.FORMATS:
            m,data=chart.acquire(request(representation=representation),LIMIT,NOW,self.loader)
            self.assertEqual(m["sha256"],chart.sha(data))
            self.assertEqual(m["source_sha256"],chart.sha(self.raw))
            self.assertEqual(m["filename_time"],"2026-12-29T18:00:00Z")
            self.assertIsNone(m["valid_at"])
            self.assertEqual((m["width"],m["height"]),(17,19))
            with Image.open(io.BytesIO(data)) as a, Image.open(io.BytesIO(self.raw)) as b:
                self.assertEqual(a.convert("RGBA").tobytes(),b.convert("RGBA").tobytes())
            if representation=="original_png":
                self.assertEqual(data,self.raw)

    def test_reject_oversize_no_substitution(self):
        with self.assertRaisesRegex(chart.ChartError,"chart_too_large"):
            chart.acquire(request(budget=1),LIMIT,NOW,self.loader)

    def test_bad_image_and_stale(self):
        with self.assertRaisesRegex(chart.ChartError,"chart_invalid"):
            chart.rendition(b"not png","lossless_webp")
        with self.assertRaisesRegex(chart.ChartError,"chart_unavailable"):
            chart.acquire(request("dwd-icon-pressure"),LIMIT,NOW,
                          lambda *_:(self.raw,"Mon, 21 Dec 2026 12:00:00 GMT"))

    def test_invalid_request_no_fetch(self):
        for req in (request("https://evil.example"),request(budget=LIMIT+1),
                    request(representation="jpeg"),request(budget=True)):
            loader=Mock()
            with self.assertRaisesRegex(chart.ChartError,"invalid_request"):
                chart.acquire(req,LIMIT,NOW,loader)
            loader.assert_not_called()

    def test_provider_opt_in_duplicate_and_capability(self):
        with TemporaryDirectory() as d:
            root=Path(d)
            ledger=provider.Ledger(root/"jobs.sqlite3")
            worker=backend.LocalBackend(root)
            send=Mock(return_value="delivered")
            req=request()
            item=("b"*32,req["request_id"],json.dumps(req))
            try:
                with patch.object(chart,"fulfil") as fulfil:
                    provider.handle_job(ledger,worker,root,item,LIMIT,send)
                    self.assertEqual(send.call_args.args[1]["code"],"chart_disabled")
                    fulfil.assert_not_called()
                    req["request_id"]="c"*32
                    item=("b"*32,req["request_id"],json.dumps(req))
                    fulfil.return_value=chart.acquire(req,LIMIT,NOW,self.loader)
                    provider.handle_job(ledger,worker,root,item,LIMIT,send,charts=True)
                    self.assertEqual(send.call_args.args[1]["type"],chart.RESPONSE)
                    self.assertEqual(send.call_args.args[2],fulfil.return_value[1])
                    self.assertEqual(provider.handle_job(ledger,worker,root,item,LIMIT,send,charts=True),"duplicate")
                    fulfil.assert_called_once()
                for enabled,rid in ((False,"d"*32),(True,"e"*32)):
                    query={"type":cap.REQUEST,"version":1,"request_id":rid}
                    provider.handle_job(ledger,worker,root,("b"*32,rid,json.dumps(query)),LIMIT,send,charts=enabled)
                    products=[d["product"] for d in send.call_args.args[1]["services"]]
                    self.assertEqual(products,["forecast.grib2"]+ (["chart.image"] if enabled else []))
            finally:
                ledger.close()

    def test_worker_boundary(self):
        req=request()
        manifest,data=chart.acquire(req,LIMIT,NOW,self.loader)
        with TemporaryDirectory() as d:
            root=Path(d)
            def run(args,**kwargs):
                Path(args[args.index("--output")+1]).write_bytes(data)
                return Mock(stdout=json.dumps(manifest))
            with patch.object(chart.subprocess,"run",side_effect=run):
                self.assertEqual(chart.fulfil(req,LIMIT,root/"ok"),(manifest,data))
                manifest["sha256"]="0"*64
                with self.assertRaisesRegex(chart.ChartError,"chart_invalid"):
                    chart.fulfil(req,LIMIT,root/"bad")

if __name__=="__main__":
    unittest.main()

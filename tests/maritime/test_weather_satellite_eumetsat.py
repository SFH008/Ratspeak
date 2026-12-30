from datetime import datetime, timezone
import hashlib
import io
import unittest
from urllib.parse import parse_qs, urlsplit
from PIL import Image
from services.maritime import weather_satellite_eumetsat as sat

NOW = datetime(2026,12,29,21,tzinfo=timezone.utc)
BOUNDS = [-30,30,35,65]
TIME = "2026-12-29T20:50:00Z"


def capabilities(layer="mtg_fd:ir105_hrfi", default=TIME, period="PT10M"):
    return f"""<WMS_Capabilities xmlns="http://www.opengis.net/wms" version="1.3.0">
    <Capability><Layer><Layer><Name>{layer}</Name><Dimension name="time"
    default="{default}" nearestValue="1">2026-12-29T20:00:00.000Z/2026-12-29T20:50:00.000Z/{period}</Dimension>
    </Layer></Layer></Capability></WMS_Capabilities>""".encode()


class SatelliteTests(unittest.TestCase):
    def setUp(self):
        im=Image.new("RGBA",(130,70),(1,2,3,255))
        im.putpixel((1,1),(255,100,50,0))
        b=io.BytesIO()
        im.save(b,format="PNG")
        self.raw=b.getvalue()
        self.cap=capabilities()
        self.calls=[]

    def load(self,url,limit,formats):
        self.calls.append(url)
        return self.cap if url==sat.CAPABILITIES_URL else self.raw

    def acquire(self,**kwargs):
        return sat.acquire("mtg-infrared",BOUNDS,130,70,now=NOW,loader=self.load,**kwargs)

    def test_lossless_provenance(self):
        m,data=self.acquire()
        q=parse_qs(urlsplit(self.calls[-1]).query)
        self.assertEqual(q["BBOX"],["30,-30,65,35"])
        self.assertEqual(q["TIME"],[TIME])
        self.assertEqual(m["requested_observation_at"],TIME)
        self.assertEqual(m["nearest_value"],"1")
        self.assertEqual(m["sha256"],hashlib.sha256(data).hexdigest())
        self.assertEqual(m["source_sha256"],hashlib.sha256(self.raw).hexdigest())
        self.assertEqual(m["bounds"],BOUNDS)
        with Image.open(io.BytesIO(data)) as a, Image.open(io.BytesIO(self.raw)) as b:
            self.assertEqual(a.convert("RGBA").tobytes(),b.convert("RGBA").tobytes())

    def test_explicit_and_unadvertised(self):
        time="2026-12-29T20:20:00Z"
        self.assertEqual(self.acquire(choice=time)[0]["requested_observation_at"],time)
        with self.assertRaisesRegex(sat.SatelliteError,"not advertised"):
            self.acquire(choice="2026-12-29T20:21:00Z")

    def test_stale(self):
        with self.assertRaisesRegex(sat.SatelliteError,"stale"):
            sat.advertised_time(self.cap,"mtg_fd:ir105_hrfi","latest",datetime(2026,12,30,1,tzinfo=timezone.utc))

    def test_bad_image(self):
        self.raw=b"not png"
        with self.assertRaisesRegex(sat.SatelliteError,"decoding"):
            self.acquire()

    def test_budget(self):
        with self.assertRaisesRegex(sat.SatelliteError,"byte budget"):
            self.acquire(max_bytes=1)

    def test_bounds_and_dimension_validation(self):
        for bounds,w in (([0,30,-20,65],130),(BOUNDS,3000)):
            with self.assertRaises(sat.SatelliteError):
                sat.acquire("mtg-infrared",bounds,w,70,loader=self.load,now=NOW)
        self.assertEqual(self.calls,[])

    def test_png_representation(self):
        m,data=self.acquire(representation="original_png")
        self.assertEqual(data,self.raw)
        self.assertEqual(m["media_type"],"image/png")

    def test_unknown_layer_and_unsafe_xml(self):
        for cap in (capabilities(layer="bad"),b'<!DOCTYPE WMS_Capabilities []>'+self.cap):
            self.cap=cap
            with self.assertRaises(sat.SatelliteError):
                self.acquire()

if __name__=="__main__":
    unittest.main()

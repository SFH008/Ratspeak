import os
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, MagicMock, patch
from urllib.parse import urlparse, parse_qs
from urllib.error import HTTPError

from services.maritime import weather_meteofrance as mf, weather_acquisition as acq
from services.maritime import service_capabilities as caps, weather_grib as grib

NOW = datetime(2026,12,28,17,5,tzinfo=timezone.utc)
FIELDS = tuple(sorted(grib.FIELDS["wind"]+grib.FIELDS["pressure"]))

def request(model="AROME", parameters=None):
    return {"type":"maritime.weather.request","version":1,"request_id":"a"*32,
            "weather":{"model":model,"bounds":{"west":-5,"south":46,"east":-4.5,"north":46.5},
            "parameters":parameters or ["wind","pressure"],"forecastHours":1,"stepHours":1,
            "resolutionDegrees":mf.MODELS[model][2],"maxBytes":65536,"format":"grib2"}}

def catalogue():
    ids = []
    for field in FIELDS:
        for run in ("2026-12-27T12.00.00Z","2026-12-28T09.00.00Z","2026-12-28T12.00.00Z"):
            ids.append(f"<wcs:CoverageId>{mf.COVERAGES[field][0]}___{run}</wcs:CoverageId>")
    # Incomplete later run: only U, never eligible for all three fields.
    ids.append(f"<wcs:CoverageId>{mf.COVERAGES[FIELDS[0]][0]}___2026-12-28T15.00.00Z</wcs:CoverageId>")
    return ('<wcs:Capabilities xmlns:wcs="http://www.opengis.net/wcs/2.0">'+''.join(ids)+'</wcs:Capabilities>').encode()

def frame():
    return b"GRIB"+b"\0\0\0\2"+(20).to_bytes(8,"big")+b"7777"


class MeteoFranceTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.key = self.root/"key"
        self.key.write_text("test-only-api-key\n")
        self.key.chmod(0o600)

    def test_exact_common_runs_and_url(self):
        for model in mf.MODELS:
            source = mf.MeteoFranceSource(model,self.key)
            source.fetch = Mock(return_value=catalogue())
            plans = list(source.plans(request(model),NOW))
            self.assertEqual([p.run.hour for p in plans],[12,9])
            plan=plans[0]
            self.assertEqual([t.hour for t in plan.times],[18,19])
            parsed=urlparse(mf.coverage_url(plan,FIELDS[0],plan.times[0]))
            self.assertEqual(parsed.hostname,"public-api.meteofrance.fr")
            self.assertIn(mf.MODELS[model][1],parsed.path)
            q=parse_qs(parsed.query)
            self.assertEqual(q["coverageid"],[mf.COVERAGES[FIELDS[0]][0]+"___2026-12-28T12.00.00Z"])
            self.assertEqual(q["subset"],["long(-5,-4.5)","lat(46,46.5)","time(2026-12-28T18:00:00Z)","height(10)"])
            self.assertEqual(q["format"],["application/wmo-grib"])
            pressure=parse_qs(urlparse(mf.coverage_url(plan,FIELDS[2],plan.times[0])).query)
            self.assertFalse(any("height" in item for item in pressure["subset"]))
            self.assertNotIn("apikey",parsed.query)

    def test_decimal_alignment_and_invalid_config_never_fetches(self):
        source=mf.MeteoFranceSource("ARPEGE",self.key)
        source.fetch=Mock(return_value=catalogue())
        req=request("ARPEGE")
        req["weather"]["bounds"]={"west":-5.3,"south":46.1,"east":-5.2,"north":46.2}
        self.assertTrue(list(source.plans(req,NOW)))
        for key,value in (("resolutionDegrees",.025),("model","AROME"),("forecastHours",9),
                          ("bounds",{"west":-5.31,"south":46.1,"east":-5.2,"north":46.2})):
            source.fetch.reset_mock()
            invalid=request("ARPEGE")
            invalid["weather"][key]=value
            with self.assertRaises(grib.AcquisitionRejected):
                list(source.plans(invalid,NOW))
            source.fetch.assert_not_called()

    def test_capabilities_no_network_and_key_permissions(self):
        source=mf.MeteoFranceSource("AROME",self.key,opener=Mock())
        worker=acq.AcquisitionBackend(source,acq.SubsetCache(self.root/"cache"))
        result=caps.response(worker,{"type":caps.REQUEST,"version":1,"request_id":"a"*32},65536,NOW)
        self.assertEqual(result["services"][0]["sources"][0]["model"],"AROME")
        self.assertNotIn("test-only-api-key",str(result))
        source.opener.open.assert_not_called()
        self.key.chmod(0o644)
        with self.assertRaises(ValueError):
            mf.read_key(self.key)
        self.key.chmod(0o600)
        link=self.root/"link"
        link.symlink_to(self.key)
        with self.assertRaises(ValueError):
            mf.read_key(link)

    def test_headers_bounded_download_and_status(self):
        opener=MagicMock()
        response=opener.open.return_value.__enter__.return_value
        response.read.return_value=frame()
        response.headers={"Content-Length":"20"}
        source=mf.MeteoFranceSource("AROME",self.key,opener=opener,sleep=Mock())
        url=mf.endpoint("AROME","GetCoverage")
        self.assertEqual(source.fetch(url,20),frame())
        sent=opener.open.call_args.args[0]
        self.assertEqual(sent.get_header("Apikey"),"test-only-api-key")
        self.assertNotIn("test-only-api-key",sent.full_url)
        self.assertEqual(response.read.call_args.args,(21,))
        with self.assertRaises(grib.AcquisitionRejected) as cm:
            source.fetch(url,19)
        self.assertEqual(cm.exception.code,"file_limit")
        opener.open.side_effect=HTTPError(url,404,"missing",{},None)
        with self.assertRaises(acq.SourceUnavailable):
            source.fetch(url,20)
        opener.open.side_effect=HTTPError(url,401,"unauthorized",{},None)
        with self.assertRaises(grib.AcquisitionRejected) as cm:
            source.fetch(url,20)
        self.assertEqual(cm.exception.code,"source_unavailable")

    def test_order_cache_and_no_partial_publish(self):
        source=mf.MeteoFranceSource("ARPEGE",self.key)
        source.fetch=Mock(return_value=catalogue())
        plan=next(source.plans(request("ARPEGE"),NOW))
        source.fetch=Mock(return_value=frame())
        self.assertEqual(source.acquire(plan,120).raw,frame()*6)
        self.assertIn("19%3A00%3A00Z",source.fetch.call_args_list[0].args[0])
        self.assertIn("18%3A00%3A00Z",source.fetch.call_args_list[-1].args[0])
        with self.assertRaises(grib.AcquisitionRejected):
            source.acquire(plan,119)
        source.fetch.return_value=b"not GRIB"
        with self.assertRaises(grib.AcquisitionRejected) as cm:
            source.acquire(plan,120)
        self.assertEqual(cm.exception.code,"validation_failed")
        source.fetch.side_effect=lambda url,budget,**kw: catalogue() if kw.get("catalogue") else frame()
        cache=acq.SubsetCache(self.root/"cache")
        worker=acq.AcquisitionBackend(source,cache,clock=lambda:NOW)
        with patch.object(grib,"validate_grib",return_value=6):
            a=worker.fulfil(request("ARPEGE"),self.root/"first.grib2")
            b=worker.fulfil(request("ARPEGE"),self.root/"second.grib2")
        self.assertEqual(a["model"],"ARPEGE")
        self.assertEqual(a["processing"]["method"],"native-wcs-subset")
        self.assertEqual(b["processing"]["acquisition"],"cached_subset")
        self.assertEqual(a["sha256"],b["sha256"])


if __name__=="__main__":
    unittest.main()

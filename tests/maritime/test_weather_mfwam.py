from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.parse import parse_qs,urlparse
import json

from services.maritime import weather_mfwam as m, weather_acquisition as a
from services.maritime import weather_backend as b, weather_grib as g, weather_multi as multi

NOW=datetime(2026,12,29,17,5,tzinfo=timezone.utc)

def request(model,params=None):
    return {"type":"maritime.weather.request","version":1,"request_id":"a"*32,
       "weather":{"model":model,"bounds":{"west":-5,"south":46,"east":-4.5,"north":46.5},
                  "parameters":list(m.PARAMETERS) if params is None else params,"forecastHours":1,"stepHours":1,
                  "resolutionDegrees":m.MODELS[model][2],"maxBytes":65536,"format":"grib2"}}

def cat(fields):
    return ("<Capabilities>"+"".join("<CoverageId>"+m.COVERAGES[f][0]
       +"___2026-12-29T12.00.00Z</CoverageId>" for f in fields)+"</Capabilities>").encode()

class MfwamTests(TestCase):
    def setUp(self):
        temp=TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.directory=Path(temp.name);self.key=self.directory/"key"
        self.key.write_text("test-only");self.key.chmod(0o600)

    def test_plans_and_no_credentials_in_capabilities(self):
        for model in m.MODELS:
            source=m.MfwamSource(model,self.key)
            self.assertEqual(len(source.capabilities()[0]["parameters"]),10)
            self.assertNotIn("wave_energy_period",source.capabilities()[0]["parameters"])
            self.assertNotIn(str(self.key),json.dumps(source.capabilities()))
            source.fetch=Mock(return_value=cat(m.PRODUCT_BY_FIELD))
            req=request(model)
            plan=next(source.plans(req,NOW))
            self.assertEqual(plan.resolution,m.MODELS[model][2])
            self.assertEqual([x.hour for x in plan.times],[18,19])
            self.assertEqual(len(plan.fields),10)
            for field in plan.fields:
                query=parse_qs(urlparse(m.mf.coverage_url(plan,field,plan.times[0],m.MODELS,m.COVERAGES)).query)
                self.assertEqual(query["subset"],["long(-5,-4.5)","lat(46,46.5)","time(2026-12-29T18:00:00Z)"])
                self.assertTrue(query["coverageid"][0].startswith(m.COVERAGES[field][0]))
            for param in ("wave_energy_period","swell_1_height","wind"):
                source.fetch.reset_mock()
                with self.assertRaises(g.AcquisitionRejected):
                    list(source.plans(request(model,[param]),NOW))
                source.fetch.assert_not_called()
            for h in (3,49):
                too_many=request(model);too_many["weather"]["forecastHours"]=h
                source.fetch.reset_mock()
                with self.assertRaises(g.AcquisitionRejected):
                    list(source.plans(too_many,NOW))
                source.fetch.assert_not_called()

    def test_exact_model_period_mapping_and_cache_provenance(self):
        for model in m.MODELS:
            source=m.MfwamSource(model,self.key)
            field=("mwp","meanSea",0)
            source.fetch=Mock(return_value=cat([field]))
            req=request(model,["wave_mean_period"])
            plan=next(source.plans(req,NOW))
            self.assertEqual(plan.fields,(field,))
            self.assertEqual(g.fields_for_model(model)["wave_mean_period"],(field,))
            self.assertNotIn("wave_energy_period",g.fields_for_model(model))
            self.assertNotIn("wave_mean_period",g.fields_for_model("GWAM"))
            source.fetch=Mock(return_value=b"source bytes")
            with patch.object(m,"convert",return_value=(b"encoded",0.000001)) as converter:
                acquired=source.acquire(plan,64)
                self.assertEqual(acquired.raw,b"encodedencoded")
                self.assertEqual(acquired.processing["source_edition"],1)
                self.assertFalse(acquired.processing["interpolation"])
                self.assertEqual(len(acquired.processing["source_sha256"]),2)
                self.assertEqual(converter.call_count,2)
            with patch.object(m,"convert",return_value=(b"x"*65,0)):
                with self.assertRaises(g.AcquisitionRejected) as cm:
                    source.acquire(plan,64)
                self.assertEqual(cm.exception.code,"file_limit")

    def test_source_frame_and_worker_registration(self):
        frame=b"GRIB"+(12).to_bytes(3,"big")+b"\x01"+b"7777"
        self.assertTrue(m.source_frame(frame))
        for bad in (frame+frame,frame[:-1],frame[:7]+b"\x02"+frame[8:]):
            self.assertFalse(m.source_frame(bad))
        config=self.directory/"sources.json"
        config.write_text(json.dumps({"version":1,"sources":[{"model":model,"apiKeyFile":str(self.key)} for model in m.MODELS]}))
        config.chmod(0o600)
        with patch("urllib.request.OpenerDirector.open") as network:
            worker=multi.configured_backend(config,self.directory/"cache")
            self.assertEqual(list(worker.workers),list(m.MODELS))
            self.assertTrue(all(isinstance(w,m.SystemMfwamBackend) for w in worker.workers.values()))
            network.assert_not_called()

    def test_numeric_conversion_with_bitmap_when_eccodes_available(self):
        try:
            import eccodes as ec
            import numpy as np
        except ImportError:
            self.skipTest("system scientific dependencies unavailable")
        model="MFWAM-FRANCE"
        field=("swh","meanSea",0)
        plan=a.Plan(m.MODELS[model][-1],model,NOW.replace(hour=12,minute=0),
                    (NOW.replace(hour=18,minute=0),),(-5,46,-4.975,46.025),(field,),.025)
        gid=ec.codes_grib_new_from_samples("regular_ll_sfc_grib1")
        try:
            for k,v in {
                "centre":"lfpw","subCentre":30,"table2Version":2,"indicatorOfParameter":100,
                "typeOfLevel":"meanSea","level":0,"dataDate":20261229,"dataTime":1200,
                "stepUnits":1,"P1":6,"timeRangeIndicator":0,
                "Ni":2,"Nj":2,"latitudeOfFirstGridPointInDegrees":46.025,
                "longitudeOfFirstGridPointInDegrees":355,
                "latitudeOfLastGridPointInDegrees":46,"longitudeOfLastGridPointInDegrees":355.025,
                "iDirectionIncrementInDegrees":.025,"jDirectionIncrementInDegrees":.025,
                "scanningMode":0,"bitmapPresent":1,"missingValue":9999,"bitsPerValue":16
            }.items():
                ec.codes_set(gid,k,v)
            ec.codes_set_values(gid,np.array([1.25,9999,2.5,3.75]))
            raw=ec.codes_get_message(gid)
            out,error=m.convert(raw,plan,field,plan.times[0])
            self.assertLessEqual(error,1e-4)
            self.assertEqual(b.count_frames(out),1)
            decoded=ec.codes_new_from_message(out)
            try:
                self.assertEqual(ec.codes_get_long(decoded,"numberOfMissing"),1)
                self.assertEqual(ec.codes_get_long(decoded,"parameterNumber"),3)
            finally: ec.codes_release(decoded)
        finally: ec.codes_release(gid)

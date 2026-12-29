import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from services.maritime import weather_multi as multi, weather_grib as grib
from services.maritime import service_capabilities as caps, weather_provider as provider
from services.maritime import weather_icon as icon


def request(model, resolution=.25):
    weather={"bounds":{"west":-5,"south":46,"east":-4.5,"north":46.5},
             "parameters":["wind","pressure"],"forecastHours":1,"stepHours":1,
             "resolutionDegrees":resolution,"maxBytes":65536,"format":"grib2"}
    if model is not None:
        weather["model"]=model
    return {"type":"maritime.weather.request","version":1,"request_id":"a"*32,"weather":weather}


class MultiTests(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.config=self.root/"multi.json"
        self.key=self.root/"api.key"
        self.key.write_text("test-only-key")
        self.key.chmod(0o600)
        self.sources=[{"model":"GFS"},{"model":"ICON-EU"},
                      {"model":"AROME","apiKeyFile":str(self.key)},
                      {"model":"ARPEGE","apiKeyFile":str(self.key)}]

    def write_config(self,sources):
        self.config.write_text(json.dumps({"version":1,"sources":sources}))
        self.config.chmod(0o600)

    def test_strict_versioned_config_and_secret_references(self):
        self.write_config(self.sources)
        self.assertEqual(list(multi.read_config(self.config)),list(multi.MODELS[:4]))
        for bad in ([], self.sources+[self.sources[0]], [{"model":"IFS"}],
                    [{"model":"GFS","apiKeyFile":str(self.key)}],
                    [{"model":"AROME"}], [{"model":"ARPEGE","apiKeyFile":"relative.key"}],
                    [{"model":"AROME","apiKey":"test-only-key"}], [{"model":[]}]):
            self.write_config(bad)
            with self.assertRaises(ValueError):
                multi.read_config(self.config)
        self.config.write_text('{"version":1,"version":1,"sources":[{"model":"GFS"}]}')
        with self.assertRaises(ValueError):
            multi.read_config(self.config)
        self.write_config(self.sources)
        self.config.chmod(0o644)
        with self.assertRaises(ValueError):
            multi.read_config(self.config)
        link=self.root/"link.json"
        self.config.chmod(0o600)
        link.symlink_to(self.config)
        with self.assertRaises(ValueError):
            multi.read_config(link)

    def test_four_sources_no_network_and_separate_caches(self):
        self.write_config(self.sources)
        with patch("urllib.request.OpenerDirector.open") as network, patch.object(icon.subprocess,"run") as process:
            worker=multi.configured_backend(self.config,self.root/"cache")
            reply=caps.response(worker,{"type":caps.REQUEST,"version":1,"request_id":"a"*32},65536)
            service=reply["services"][0]
            self.assertEqual(service["inventory"],"on_demand")
            self.assertTrue(service["requiresModel"])
            self.assertEqual(service["datasets"],[])
            self.assertEqual([(x["model"],x["resolutionDegrees"]) for x in service["sources"]],
                             [("GFS",.25),("ICON-EU",.0625),("AROME",.025),("ARPEGE",.1)])
            self.assertEqual(len({w.cache.directory for w in worker.workers.values()}),4)
            self.assertNotIn(str(self.key),json.dumps(reply))
            self.assertNotIn("test-only-key",json.dumps(reply))
            self.assertIsInstance(worker.workers["ICON-EU"],icon.SystemIconBackend)
            network.assert_not_called()
            process.assert_not_called()
        self.write_config([{"model":"GFS"}])
        self.assertEqual(len(multi.configured_backend(self.config,self.root/"other-cache").capabilities()),1)
        self.write_config([{"model":"AROME","apiKeyFile":str(self.key)}])
        self.key.chmod(0o644)
        with self.assertRaises(ValueError):
            multi.configured_backend(self.config,self.root/"bad-cache")

    def test_wave_is_optional_and_has_distinct_cache(self):
        self.write_config(self.sources+[{"model":"GFS-WAVE"}])
        with patch("urllib.request.OpenerDirector.open") as network:
            worker=multi.configured_backend(self.config,self.root/"wave-cache")
            self.assertEqual(len(worker.capabilities()),5)
            self.assertEqual(worker.capabilities()[-1]["model"],"GFS-WAVE")
            self.assertIn("wave_height_significant",worker.capabilities()[-1]["parameters"])
            self.assertNotIn("wind",worker.capabilities()[-1]["parameters"])
            self.assertNotEqual(worker.workers["GFS"].cache.directory,
                                worker.workers["GFS-WAVE"].cache.directory)
            network.assert_not_called()

    def workers(self):
        workers={}
        for model in multi.MODELS:
            w=Mock()
            w.source.capabilities.return_value=[{"model":model}]
            w.fulfil.return_value={"model":model}
            workers[model]=w
        return workers

    def test_explicit_dispatch_no_other_source_on_error(self):
        workers=self.workers()
        backend=multi.MultiModelBackend(workers)
        for model,res in zip(multi.MODELS,(.25,.0625,.025,.1,.25,.25,None,.1,.025)):
            for worker in workers.values():
                worker.fulfil.reset_mock()
            req=request(model,res)
            if model=="EWAM":
                del req["weather"]["resolutionDegrees"]
                req["weather"]["gridResolutionDegrees"]={"longitude":.1,"latitude":.05}
                req["weather"]["parameters"]=["wave_height_significant"]
            path=self.root/"forecast.grib2"
            self.assertEqual(backend.fulfil(req,path),{"model":model})
            workers[model].fulfil.assert_called_once_with(req,path)
            for other in workers:
                if other!=model:
                    workers[other].fulfil.assert_not_called()
        for worker in workers.values():
            worker.fulfil.reset_mock()
        workers["AROME"].fulfil.side_effect=grib.AcquisitionRejected("source_unavailable")
        with self.assertRaises(grib.AcquisitionRejected) as cm:
            backend.fulfil(request("AROME",.025),path)
        self.assertEqual(cm.exception.code,"source_unavailable")
        for model in workers:
            if model!="AROME":
                workers[model].fulfil.assert_not_called()

    def test_missing_model_and_unsupported_model_rejected_without_fetch(self):
        workers=self.workers()
        backend=multi.MultiModelBackend(workers)
        for model,code in [(None,"model_required"),("AUTO","model_required"),("IFS","unsupported_model")]:
            with self.assertRaises(grib.AcquisitionRejected) as cm:
                backend.fulfil(request(model),self.root/"forecast.grib2")
            self.assertEqual(cm.exception.code,code)
        for worker in workers.values():
            worker.fulfil.assert_not_called()
        ledger=provider.Ledger(self.root/"jobs.sqlite3")
        send=Mock(return_value="delivered")
        try:
            req=request("AUTO")
            self.assertEqual(provider.handle_job(ledger,backend,self.root,
                ("b"*32,req["request_id"],json.dumps(req)),65536,send),"delivered")
            self.assertEqual(send.call_args.args[1]["code"],"model_required")
            self.assertIsNone(send.call_args.args[2])
        finally:
            ledger.close()

if __name__=="__main__":
    unittest.main()

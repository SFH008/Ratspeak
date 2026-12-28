import copy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from services.maritime import weather_backend as backend
from services.maritime import weather_provider as provider

SENDER = "a"*32
DEST = "b"*32
RID = "c"*32


def request():
    return {"type":"maritime.weather.request","version":1,"request_id":RID,
            "weather":{"bounds":{"west":-5,"south":46,"east":-4.75,"north":46.25},
                 "parameters":["wind","pressure"],"forecastHours":1,"stepHours":1,
                 "resolutionDegrees":0.025,"maxBytes":65536,"format":"grib2"}}


def synthetic_frames():
    frame = b"GRIB"+b"\x00\x00\x00\x02"+(20).to_bytes(8,"big")+b"7777"
    return frame*6  # Framing-only fixture, not a meteorologically valid GRIB file.


def manifest(data, filename="forecast.grib2"):
    now = datetime.now(timezone.utc)
    first = now.replace(minute=0,second=0,microsecond=0)+timedelta(hours=1)
    return {"type":"maritime.weather.response","version":1,"request_id":RID,
            "model":"TEST","run":backend.grib.iso(first-timedelta(hours=2)),"source_id":"local",
            "source_version":"e"*64,"bounds":[-5,46,-4.75,46.25],
            "forecast_times":[backend.grib.iso(first),backend.grib.iso(first+timedelta(hours=1))],
            "fields":[["10u","heightAboveGround",10],["10v","heightAboveGround",10],["prmsl","meanSea",0]],
            "resolutionDegrees":0.025,"message_count":6,"size":len(data),
            "sha256":hashlib.sha256(data).hexdigest(),"filename":filename}


class BackendTests(unittest.TestCase):
    def test_request_constraints(self):
        value=request()
        self.assertEqual(value,backend.parse_request(json.dumps(value),65536))
        for change in ({"maxBytes":65537},{"forecastHours":3,"stepHours":2},{"resolutionDegrees":0.0001},
                       {"parameters":["wave"]},{"bounds":{"west":-180,"east":179,"south":-90,"north":90}},
                       {"parameters":["wind","wind"]},{"forecastHours":True},{"format":"zip"}):
            bad=copy.deepcopy(value)
            bad["weather"].update(change)
            with self.subTest(change=change),self.assertRaises(ValueError):
                backend.parse_request(json.dumps(bad),65536)
        with self.assertRaises(ValueError):
            backend.parse_request(" "*4097,65536)

    def test_local_backend_works_without_signalk(self):
        data=synthetic_frames()
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            (root/"cached.grib2").write_bytes(data)
            (root/"cached.json").write_text(json.dumps(manifest(data,"cached.grib2")))
            out=root/"output.grib2"
            with patch.object(backend.grib,"validate_grib",return_value=6) as decode:
                m=backend.LocalBackend(root).fulfil(request(),out)
                self.assertEqual(backend.verify_file(request(),m,out,datetime.now(timezone.utc)),data)
            self.assertEqual(m["request_id"],RID)
            self.assertEqual(m["filename"],out.name)
            self.assertEqual(decode.call_count,2)

    def test_local_mismatch_and_path_escape(self):
        data=synthetic_frames()
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            for change in ({"filename":"../outside.grib2"},{"filename":"cached.grib2","resolutionDegrees":1},
                           {"filename":"cached.grib2","run":"2000-01-01T00:00:00Z"}):
                m=manifest(data)
                m.update(change)
                (root/"cached.grib2").write_bytes(data)
                (root/"cached.json").write_text(json.dumps(m))
                with self.assertRaises(ValueError):
                    backend.LocalBackend(root).fulfil(request(),root/"out.grib2")

    def test_corrupted_file_refused_even_when_decoder_mocked(self):
        data=synthetic_frames()
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"forecast.grib2"
            p.write_bytes(data+b"trailing")
            m=manifest(data+b"trailing")
            with patch.object(backend.grib,"validate_grib",return_value=6) as decoder:
                with self.assertRaises(ValueError):
                    backend.verify_file(request(),m,p,datetime.now(timezone.utc))
                decoder.assert_not_called()


class ProviderTests(unittest.TestCase):
    def test_signature_sender_destination_and_size(self):
        good=SimpleNamespace(signature_validated=True,destination_hash=bytes.fromhex(DEST),
                             source_hash=bytes.fromhex(SENDER),content=json.dumps(request()).encode())
        def check(m):
            return provider.auth_request(m,bytes.fromhex(DEST),{bytes.fromhex(SENDER)})
        self.assertEqual(check(good)[:2],(SENDER,RID))
        for changes in ({"signature_validated":False},{"signature_validated":None},
                        {"source_hash":bytes.fromhex("d"*32)},{"destination_hash":bytes.fromhex(SENDER)},
                        {"content":b"x"*4097},{"content":b"{}"}):
            self.assertIsNone(check(SimpleNamespace(**{**vars(good),**changes})))

    def test_success_and_dedup_across_restart(self):
        data=synthetic_frames()
        def fulfil(_req,path):
            path.write_bytes(data)
            return manifest(data)
        worker=Mock()
        worker.fulfil.side_effect=fulfil
        send=Mock(return_value="delivered")
        item=(SENDER,RID,json.dumps(request()))
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            ledger=provider.Ledger(root/"jobs.sqlite3")
            with patch.object(backend.grib,"validate_grib",return_value=6):
                self.assertEqual(provider.handle_job(ledger,worker,root,item,65536,send),"delivered")
            self.assertEqual(send.call_args.args[2],data)
            self.assertEqual(ledger.db.execute("SELECT status FROM requests").fetchone()[0],"delivered")
            ledger.close()
            ledger=provider.Ledger(root/"jobs.sqlite3")
            self.assertEqual(provider.handle_job(ledger,worker,root,item,65536,send),"duplicate")
            self.assertEqual(provider.handle_job(ledger,worker,root,(SENDER,RID,item[2]+" "),65536,send),"conflict")
            ledger.close()
        self.assertEqual(worker.fulfil.call_count,1)
        self.assertEqual(send.call_count,1)

    def test_correlated_error_before_backend_access(self):
        bad=request()
        bad["weather"]["maxBytes"]=65537
        send=Mock(return_value="delivered")
        worker=Mock()
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            ledger=provider.Ledger(root/"jobs.sqlite3")
            provider.handle_job(ledger,worker,root,(SENDER,RID,json.dumps(bad)),65536,send)
            ledger.close()
        worker.fulfil.assert_not_called()
        sender,m,data=send.call_args.args
        self.assertEqual((sender,m["request_id"],m["code"],data),(SENDER,RID,"invalid_request",None))

    def test_backend_failure_no_credentials_in_reply(self):
        worker=Mock()
        worker.fulfil.side_effect=RuntimeError("secret token")
        send=Mock(return_value="unconfirmed")
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            ledger=provider.Ledger(root/"jobs.sqlite3")
            self.assertEqual(provider.handle_job(ledger,worker,root,(SENDER,RID,json.dumps(request())),65536,send),"unconfirmed")
            ledger.close()
        self.assertEqual(send.call_args.args[1]["code"],"provider_error")
        self.assertNotIn("secret",json.dumps(send.call_args.args[1]))

    def test_listener_only_loopback(self):
        config=provider.config_text(18425)
        self.assertIn("listen_ip = 127.0.0.1",config)
        self.assertIn("share_instance = No",config)
        self.assertIn("enable_transport = No",config)

class ModelTests(unittest.TestCase):
    def test_explicit_and_legacy_request_models(self):
        for model in ("GFS", "ICON-EU", "AROME", "AUTO"):
            req=request()
            req["weather"]["model"]=model
            self.assertEqual(backend.parse_request(json.dumps(req),65536),req)
        for model in (None, 42, "", "GFS\nICON", "x"*65):
            req=request()
            req["weather"]["model"]=model
            with self.assertRaises(ValueError):
                backend.parse_request(json.dumps(req),65536)

    def test_backend_rejects_substitution_and_filters_local_models(self):
        raw=synthetic_frames()
        req=request()
        req["weather"]["model"]="ICON"
        now=datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            for name in ("GFS","ICON-EU","ICON"):
                m=manifest(raw,name+".grib2")
                m["model"]=name
                (root/m["filename"]).write_bytes(raw)
                (root/(name+".json")).write_text(json.dumps(m))
                if name!="ICON":
                    with self.assertRaisesRegex(ValueError,"model differs"):
                        backend.plan_for_manifest(req,m,now)
            with patch.object(backend.grib,"validate_grib",return_value=6):
                result=backend.LocalBackend(root).fulfil(req,root/"out.grib2")
                self.assertEqual(result["model"],"ICON")
                req["weather"]["model"]="AROME"
                with self.assertRaisesRegex(ValueError,"No compatible"):
                    backend.LocalBackend(root).fulfil(req,root/"other.grib2")

if __name__=="__main__":
    unittest.main()

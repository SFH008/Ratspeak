import copy
from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from services.maritime import weather_signalk as service


class WeatherTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 27, 19, 30, tzinfo=timezone.utc)
        self.start = self.now.replace(hour=20, minute=0)
        self.request = {
            "type": "maritime.weather.request", "version": 1, "request_id": "a" * 32,
            "weather": {"bounds": {"west": -5, "south": 46, "east": -4.75, "north": 46.25},
                        "format": "grib2", "parameters": ["wind", "pressure"],
                        "forecastHours": 1, "stepHours": 1, "resolutionDegrees": .025,
                        "maxBytes": 65536},
        }
        self.dataset = {
            "id": "test", "version": "b" * 64, "model": "AROME", "kind": "forecast",
            "format": "grib2", "state": "complete", "producer": "signalk-grib-downloader",
            "run": "2026-12-27T12:00:00Z", "bounds": [-12, 37.5, 16, 55.4],
            "forecast": {"stepSeconds": 3600, "times": [
                service.iso(self.start + timedelta(hours=i)) for i in range(3)]},
            "capabilities": {"operations": [{"operation": "export",
                "output": {"format": "grib2", "layout": "single-file"},
                "selectors": ["bbox", "fields", "from", "to"],
                "maxOutputBytes": 1073741824, "href": service.PREFIX + "/datasets/test/requests"}]},
        }
        self.plan = service.prepare(self.dataset, self.request, self.now)
        self.raw = b"mock bytes for hash/unit testing, not real GRIB"
        self.result = {
            "state": "complete", "format": "grib2", "model": "AROME",
            "run": self.dataset["run"], "provenance": {"source": {
                "id": self.dataset["id"], "version": self.dataset["version"]}},
            "actual": {"bounds": self.plan["box"], "forecastTimes": [
                service.iso(t) for t in self.plan["times"]], "messageCount": 6},
            "assets": [{"size": len(self.raw), "sha256": hashlib.sha256(self.raw).hexdigest(),
                        "href": service.PREFIX + "/assets/test"}],
        }

    def test_request_selection(self):
        self.assertEqual(self.plan["times"], [self.start, self.start + timedelta(hours=1)])
        self.assertEqual(self.plan["fields"], [("10u", "heightAboveGround", 10),
                         ("10v", "heightAboveGround", 10), ("prmsl", "meanSea", 0)])
        self.assertEqual(self.plan["selection"]["bbox"], [-5, 46, -4.75, 46.25])

    def test_reject_unsupported_request(self):
        for key, value in [("maxBytes", 0), ("parameters", ["waves"]), ("stepHours", 2),
                           ("bounds", {"west": -20, "south": 46, "east": -4, "north": 47}),
                           ("forecastHours", 4)]:
            req = copy.deepcopy(self.request)
            req["weather"][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                service.prepare(self.dataset, req, self.now)
        with self.assertRaises(ValueError):
            service.prepare(self.dataset, self.request, self.now + timedelta(days=2))

    def test_reject_incomplete_or_wrong_result(self):
        self.assertEqual(service.validate_result(self.result, self.plan)["size"], len(self.raw))
        for mutate in [
            lambda r: r["provenance"]["source"].update(version="c" * 64),
            lambda r: r["actual"].update(messageCount=5),
            lambda r: r["actual"].update(forecastTimes=[]),
            lambda r: r["assets"][0].update(size=65537),
            lambda r: r["actual"].update(bounds=[-6, 46, -4.75, 46.25]),
        ]:
            result = copy.deepcopy(self.result)
            mutate(result)
            with self.assertRaises(ValueError):
                service.validate_result(result, self.plan)

    def test_decoder_inventory_and_resolution(self):
        rows = ["2 %s %s %d 11 11 0.025 0.025 46.25 355 46 355.25 20261227 1200 20261227 %s"
                % (*f, t.strftime("%H%M")) for f in self.plan["fields"] for t in self.plan["times"]]
        with patch.object(service.subprocess, "run") as run:
            run.return_value.stdout = "\n".join(rows)
            self.assertEqual(service.validate_grib(Path("mock.grib2"), self.plan), 6)
            run.return_value.stdout += "\n" + rows[0]
            with self.assertRaises(ValueError):
                service.validate_grib(Path("mock.grib2"), self.plan)
            run.return_value.stdout = "\n".join(rows).replace("0.025", "0.05")
            with self.assertRaises(ValueError):
                service.validate_grib(Path("mock.grib2"), self.plan)

    def test_atomic_publication_requires_hash_and_decode(self):
        catalogue = Mock()
        catalogue.export.return_value = self.result
        catalogue.read.return_value = self.raw + b"bad"
        with tempfile.TemporaryDirectory() as temp, \
             patch.object(service, "prepare", return_value=self.plan), \
             patch.object(service, "validate_grib", return_value=6) as decode:
            output = Path(temp) / "forecast.grib2"
            with self.assertRaises(ValueError):
                service.fulfil(catalogue, self.dataset, self.request, output)
            self.assertFalse(output.exists())
            decode.assert_not_called()
            catalogue.read.return_value = self.raw
            decode.side_effect = ValueError("bad GRIB")
            with self.assertRaises(ValueError):
                service.fulfil(catalogue, self.dataset, self.request, output)
            self.assertFalse(output.exists())
            decode.side_effect = None
            manifest = service.fulfil(catalogue, self.dataset, self.request, output)
            self.assertEqual(output.read_bytes(), self.raw)
            self.assertEqual(manifest["request_id"], self.request["request_id"])
            self.assertEqual(manifest["message_count"], 6)
            with self.assertRaises(ValueError):
                service.fulfil(catalogue, self.dataset, self.request, output)

    def auto_sources(self):
        old = copy.deepcopy(self.dataset)
        old["id"] = "previous"
        old["version"] = "c" * 64
        newer = copy.deepcopy(self.dataset)
        newer["id"] = "newest"
        newer["run"] = "2026-12-27T15:00:00Z"
        derived = copy.deepcopy(newer)
        derived.update(id="derived", producer="signalk-grib-processor")
        remote = copy.deepcopy(newer)
        remote.update(id="remote", bounds=[-90, -40, -60, -10])
        remote["run"] = "2026-12-27T18:00:00Z"
        listing = {d["id"]: d for d in (old, newer, derived, remote)}
        def get(href):
            if href.endswith("?format=grib2"):
                # Reproduce real catalogue summary: forecast times only in detail.
                summaries = copy.deepcopy(listing)
                for d in summaries.values():
                    d["forecast"].pop("times", None)
                return summaries
            return listing[href.split("/")[-3]]
        catalogue = Mock()
        catalogue.json.side_effect = get
        return catalogue, newer, old

    def test_auto_selection_prefers_freshest_suitable_original(self):
        catalogue, newer, old = self.auto_sources()
        with patch.object(service, "datetime", wraps=datetime) as clock, \
             patch.object(service, "fulfil_plan", return_value={"result": "ok"}) as deliver:
            clock.now.return_value = self.now
            self.assertEqual(service.fulfil_auto(catalogue, self.request, "new.grib2"),
                             {"result": "ok"})
            plan = deliver.call_args.args[1]
            self.assertEqual(plan["source_id"], newer["id"])
            self.assertEqual(plan["source_version"], newer["version"])
            requests = [c.args[0] for c in catalogue.json.call_args_list]
            self.assertFalse(any("/derived/" in r for r in requests))
            self.assertTrue(any("/newest/versions/" in r for r in requests))

    def test_auto_fallback_when_actual_grid_or_budget_incompatible(self):
        catalogue, newer, old = self.auto_sources()
        with patch.object(service, "datetime", wraps=datetime) as clock, \
             patch.object(service, "fulfil_plan", side_effect=[
                 service.CandidateUnsuitable("grid mismatch"), {"result": "ok"}]) as deliver:
            clock.now.return_value = self.now
            self.assertEqual(service.fulfil_auto(catalogue, self.request, "new.grib2"),
                             {"result": "ok"})
            self.assertEqual([c.args[1]["source_id"] for c in deliver.call_args_list],
                             [newer["id"], old["id"]])

    def test_auto_does_not_hide_integrity_failure(self):
        catalogue, _, _ = self.auto_sources()
        with patch.object(service, "datetime", wraps=datetime) as clock, \
             patch.object(service, "fulfil_plan", side_effect=ValueError("checksum differs")) as deliver:
            clock.now.return_value = self.now
            with self.assertRaisesRegex(ValueError, "checksum differs"):
                service.fulfil_auto(catalogue, self.request, "new.grib2")
            deliver.assert_called_once()

    def test_auto_refreshes_after_source_rotation(self):
        from urllib.error import HTTPError
        catalogue, newer, old = self.auto_sources()
        catalogue.json.side_effect = [
            {"previous": old}, HTTPError("http://localhost", 404, "gone", {}, None),
            {"newest": newer}, newer,
        ]
        with patch.object(service, "datetime", wraps=datetime) as clock, \
             patch.object(service, "fulfil_plan", return_value={"result": "ok"}) as deliver:
            clock.now.return_value = self.now
            service.fulfil_auto(catalogue, self.request, "new.grib2")
            self.assertEqual(deliver.call_args.args[1]["source_id"], "newest")

    def test_advertised_fields_and_budget(self):
        data = copy.deepcopy(self.dataset)
        operation = data["capabilities"]["operations"][0]
        operation["fields"] = [{"parameter": "10u", "level": {"type": "heightAboveGround", "value": 10}}]
        with self.assertRaisesRegex(ValueError, "not advertised"):
            service.prepare(data, self.request, self.now)
        del operation["fields"]
        operation["maxOutputBytes"] = 1024
        plan = service.prepare(data, self.request, self.now)
        self.assertEqual(plan["budget"], 1024)

    def test_catalogue_rejects_external_urls(self):
        client = service.Catalogue("http://127.0.0.1:3000", "test-token")
        with patch.object(client.opener, "open") as opener:
            for href in ["https://other.invalid/file", "//other.invalid/file",
                         service.PREFIX + "/../other", service.PREFIX + "/%2e%2e/other"]:
                with self.assertRaises(ValueError):
                    client.read(href)
            opener.assert_not_called()
        with self.assertRaises(ValueError):
            service.Catalogue("http://example.invalid", "test-token")

    def test_export_uses_version_bound_selection_and_polls(self):
        client = service.Catalogue("http://localhost:3000", "test-token")
        job_href = service.PREFIX + "/requests/job"
        with patch.object(client, "json", side_effect=[
            {"state": "running", "href": job_href},
            {"state": "complete", "result": self.result}
        ]) as call, patch.object(service.time, "sleep"):
            self.assertEqual(client.export(self.plan), self.result)
            self.assertEqual(call.call_args_list[0].args, (self.plan["href"],
                {"selection": self.plan["selection"], "expiresInSeconds": 1200}))
            self.assertEqual(call.call_args_list[1].args, (job_href,))

    def test_selected_model_is_not_substituted(self):
        req=copy.deepcopy(self.request)
        req["weather"]["model"]="GFS"
        with self.assertRaisesRegex(ValueError,"Requested model"):
            service.prepare(self.dataset,req,self.now)
        source=copy.deepcopy(self.dataset)
        source["model"]="GFS"
        self.assertEqual(service.prepare(source,req,self.now)["model"],"GFS")
        catalogue,newer,old=self.auto_sources()
        with patch.object(service,"datetime",wraps=datetime) as clock, \
             patch.object(service,"fulfil_plan") as deliver:
            clock.now.return_value=self.now
            with self.assertRaisesRegex(ValueError,"No compatible"):
                service.fulfil_auto(catalogue,req,"new.grib2")
            deliver.assert_not_called()
            old["model"]="GFS"
            deliver.return_value={"result":"ok"}
            self.assertEqual(service.fulfil_auto(catalogue,req,"new.grib2"),{"result":"ok"})
            self.assertEqual(deliver.call_args.args[1]["model"],"GFS")
            self.assertEqual(deliver.call_args.args[1]["source_id"],old["id"])
            deliver.reset_mock()
            deliver.side_effect=service.CandidateUnsuitable("grid mismatch")
            with self.assertRaisesRegex(ValueError,"No compatible"):
                service.fulfil_auto(catalogue,req,"new.grib2")
            deliver.assert_called_once()

if __name__ == "__main__":
    unittest.main()

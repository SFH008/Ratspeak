import copy
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from services.maritime import weather_signalk as service

spec = importlib.util.spec_from_file_location("weather_live",
    Path(__file__).resolve().parents[1] / "ws3-weather-live.py")
live = importlib.util.module_from_spec(spec)
spec.loader.exec_module(live)


class LiveReceiptTests(unittest.TestCase):
    def setUp(self):
        now = datetime.now(timezone.utc)
        self.earliest = now.replace(microsecond=0)
        start = self.earliest + timedelta(hours=1)
        self.payload = {"request_id": "a" * 32, "weather": live.EXPECTED_WEATHER}
        self.data = b"mock GRIB data"
        self.manifest = {
            "type": "maritime.weather.response", "version": 1, "request_id": "a" * 32,
            "source_id": "test", "source_version": "b" * 64, "model": "AROME",
            "run": service.iso(now - timedelta(hours=3)),
            "forecast_times": [service.iso(start), service.iso(start + timedelta(hours=1))],
            "bounds": [-5, 46, -4.75, 46.25], "resolutionDegrees": .025,
            "fields": [["10u", "heightAboveGround", 10], ["10v", "heightAboveGround", 10],
                       ["prmsl", "meanSea", 0]],
            "message_count": 6, "size": len(self.data),
            "sha256": hashlib.sha256(self.data).hexdigest(),
        }

    def test_receipt_requires_correlated_and_validated_content(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "forecast.grib2"
            path.write_bytes(self.data)
            with patch.object(service, "validate_grib", return_value=6) as decode:
                self.assertEqual(live.verify_forecast(service, path, self.manifest, self.payload,
                                                      self.earliest), self.data)
                decode.assert_called_once()
                for change in ({"request_id": "c" * 32}, {"size": 1},
                               {"sha256": "0" * 64}, {"resolutionDegrees": .1},
                               {"message_count": 3}, {"forecast_times": []}):
                    manifest = copy.deepcopy(self.manifest)
                    manifest.update(change)
                    with self.subTest(change=change), self.assertRaises(RuntimeError):
                        live.verify_forecast(service, path, manifest, self.payload, self.earliest)
                decode.assert_called_once()

    def test_receipt_requires_decoder_success(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "forecast.grib2"
            path.write_bytes(self.data)
            with patch.object(service, "validate_grib", side_effect=ValueError("bad GRIB")):
                with self.assertRaisesRegex(ValueError, "bad GRIB"):
                    live.verify_forecast(service, path, self.manifest, self.payload, self.earliest)


if __name__ == "__main__":
    unittest.main()

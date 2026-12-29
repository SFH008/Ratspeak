#!/usr/bin/env python3
"""Transport-independent Signal K catalogue export backend for maritime LXMF.

This increment selects complete original model datasets, using native grid
forecasts and exact compatible bounds. AROME is the live reference model. It does not listen for
LXMF messages, download model runs, resample, or accept unverified senders.
"""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile
import time
from urllib.parse import quote, urlsplit
from urllib.error import HTTPError
from urllib.request import (HTTPRedirectHandler, Request, build_opener)

PREFIX = "/plugins/signalk-forecast-dataset-provider"
# Retain the public helpers used by the CLI and existing regression tests.
if __package__:
    from .weather_grib import (FIELDS, fields_for_model, MAX_RESPONSE_BYTES, CandidateUnsuitable,
        suitable, require, utc, iso, finite_number, hash_ok, validate_grib, model_matches, requested_model)
else:
    from weather_grib import (FIELDS, fields_for_model, MAX_RESPONSE_BYTES, CandidateUnsuitable,
        suitable, require, utc, iso, finite_number, hash_ok, validate_grib, model_matches, requested_model)

MAX_CANDIDATES = 5


def original(dataset):
    # The current service only trusts the configured original acquisition
    # producer, not derived exports or unknown catalogue publishers.
    return (isinstance(dataset, dict) and dataset.get("producer") == "signalk-grib-downloader"
            and dataset.get("kind") == "forecast" and dataset.get("format") == "grib2"
            and dataset.get("state") == "complete" and isinstance(dataset.get("model"), str)
            and bool(dataset["model"].strip()))



def prepare(dataset, request, now, start=None):
    """Compile the native application request to the existing export API."""
    require(isinstance(request, dict) and request.get("type") == "maritime.weather.request"
            and request.get("version") == 1, "Unsupported weather request")
    rid = request.get("request_id")
    require(isinstance(rid, str) and len(rid) == 32 and
            all(c in "0123456789abcdef" for c in rid), "Invalid request ID")
    w = request.get("weather")
    require(isinstance(w, dict) and w.get("format") == "grib2", "GRIB2 weather request required")
    require(original(dataset), "Select a complete original forecast from the configured downloader")
    require(model_matches(w, dataset.get("model")), "Requested model is not available in this dataset")
    bounds = w.get("bounds") or {}
    box = [bounds.get(k) for k in ("west", "south", "east", "north")]
    require(all(finite_number(v) for v in box), "Invalid coordinates")
    west, south, east, north = box
    require(-180 <= west < east <= 180 and -90 <= south < north <= 90,
            "This initial backend requires a non-antimeridian bounding box")
    source_box = dataset.get("bounds", [])
    require(len(source_box) == 4 and source_box[0] <= west < east <= source_box[2]
            and source_box[1] <= south < north <= source_box[3], "Insufficient source coverage")
    params = w.get("parameters")
    require(isinstance(params, list) and params and all(
        isinstance(p, str) and p in FIELDS for p in params), "Unsupported weather parameter")
    model_fields = fields_for_model(dataset.get("model"))
    fields = sorted({f for p in params for f in model_fields[p]})
    require("gridResolutionDegrees" not in w, "Signal K export does not support two-axis grids")
    resolution = w.get("resolutionDegrees")
    require(finite_number(resolution) and 0 < resolution <= 180, "Invalid resolution")
    hours, step, budget = (w.get(k) for k in ("forecastHours", "stepHours", "maxBytes"))
    require(type(hours) is int and type(step) is int and 0 < step <= hours <= 384
            and hours % step == 0, "Invalid forecast duration or cadence")
    require(type(budget) is int and 0 < budget <= MAX_RESPONSE_BYTES, "Invalid response byte budget")
    forecast = dataset.get("forecast") or {}
    require(forecast.get("stepSeconds") == step * 3600,
            "Requested cadence differs from original grid forecast; no resampling")
    require(hash_ok(dataset.get("version")) and isinstance(dataset.get("id"), str),
            "Missing source version or identity")
    run = utc(dataset["run"])
    require(run <= now and now - run <= timedelta(hours=24),
            "Source model run is in the future or older than 24 hours")
    available = sorted({utc(v) for v in forecast.get("times", [])})
    if start is None:
        start = next((t for t in available if t >= now), None)
    require(start is not None and start >= now,
            "No current/future forecast start is available")
    end = start + timedelta(hours=hours)
    expected_times = [start + timedelta(hours=i) for i in range(0, hours + 1, step)]
    require([t for t in available if start <= t <= end] == expected_times,
            "Requested complete time range is not available")
    operation = next((op for op in dataset.get("capabilities", {}).get("operations", [])
                      if op.get("operation") == "export"
                      and set(("bbox", "fields", "from", "to")) <= set(op.get("selectors", []))
                      and op.get("output") == {"format": "grib2", "layout": "single-file"}), None)
    require(operation is not None, "Dataset does not advertise the required GRIB export")
    require(type(operation.get("maxOutputBytes")) is int and operation["maxOutputBytes"] > 0,
            "Missing export byte limit")
    budget = min(budget, operation["maxOutputBytes"])
    advertised = operation.get("fields")
    if isinstance(advertised, list) and advertised:
        available_fields = {(f.get("parameter"), f.get("level", {}).get("type"),
                             f.get("level", {}).get("value")) for f in advertised}
        require(set(fields) <= available_fields, "Requested fields are not advertised")
    selection = {
        "bbox": box, "fields": [
            {"parameter": name, "level": {"type": layer, "value": level}}
            for name, layer, level in fields],
        "from": iso(start), "to": iso(end),
    }
    return {
        "request_id": rid, "source_id": dataset["id"], "source_version": dataset["version"],
        "model": dataset["model"], "run": iso(run), "resolution": resolution, "fields": fields,
        "times": expected_times, "box": box, "budget": budget, "href": operation["href"],
        "selection": selection,
    }


class RefuseRedirects(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Catalogue:
    def __init__(self, base, token):
        parsed = urlsplit(base)
        require(parsed.scheme == "https" or (parsed.scheme == "http" and
                parsed.hostname in ("127.0.0.1", "localhost", "::1")),
                "Use HTTPS or a local loopback catalogue")
        require(parsed.hostname and not parsed.username and not parsed.password and
                parsed.path in ("", "/") and not parsed.query and not parsed.fragment,
                "Invalid catalogue base URL")
        require(isinstance(token, str) and token and "\n" not in token and "\r" not in token,
                "Missing Signal K token")
        self.base = base.rstrip("/")
        self.token = token
        self.opener = build_opener(RefuseRedirects())

    def read(self, href, body=None, limit=8 * 1024 * 1024):
        parsed = urlsplit(href)
        require(not parsed.scheme and not parsed.netloc and not parsed.fragment and
                parsed.path.startswith(PREFIX + "/") and "%" not in parsed.path and
                all(x not in (".", "..") for x in parsed.path.split("/")),
                "Refusing unexpected catalogue URL")
        data = None if body is None else json.dumps(body).encode()
        headers = {"Authorization": "Bearer " + self.token}
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = Request(self.base + href, data=data, headers=headers)
        with self.opener.open(request, timeout=30) as response:
            value = response.read(limit + 1)
        require(len(value) <= limit, "Response exceeds byte budget")
        return value

    def json(self, href, body=None):
        return json.loads(self.read(href, body))

    def export(self, plan):
        job = self.json(plan["href"], {"selection": plan["selection"], "expiresInSeconds": 1200})
        end = time.monotonic() + 180
        while job.get("state") == "running":
            require(time.monotonic() < end, "Export processing timed out")
            time.sleep(2)
            job = self.json(job["href"])
        suitable(job.get("state") == "complete", "Export did not complete")
        return job["result"]


def validate_result(result, plan):
    require(result.get("state") == "complete" and result.get("format") == "grib2",
            "Invalid completed export")
    provenance = result.get("provenance", {}).get("source", {})
    require(provenance.get("id") == plan["source_id"] and
            provenance.get("version") == plan["source_version"], "Source version mismatch")
    require(result.get("model") == plan["model"] and
            iso(utc(result["run"])) == plan["run"], "Model or run mismatch")
    actual = result.get("actual", {})
    suitable(len(actual.get("bounds", [])) == 4 and all(
        abs(a - b) <= 1e-6 for a, b in zip(actual["bounds"], plan["box"])),
        "Exported bounds differ from request (initial backend requires grid-aligned bounds)")
    suitable([utc(t) for t in actual.get("forecastTimes", [])] == plan["times"],
            "Exported forecast times differ from request")
    assets = result.get("assets", [])
    require(len(assets) == 1, "Single GRIB2 asset required")
    asset = assets[0]
    size = asset.get("size")
    require(type(size) is int and size > 0 and hash_ok(asset.get("sha256")),
            "Export has no valid size or content hash")
    suitable(size <= plan["budget"], "Export exceeds byte budget")
    suitable(actual.get("messageCount") == len(plan["fields"]) * len(plan["times"]),
            "Unexpected exported field/time count")
    return asset


def fulfil(catalogue, dataset, request, output, start=None):
    plan = prepare(dataset, request, datetime.now(timezone.utc), start)
    return fulfil_plan(catalogue, plan, output)


def fulfil_plan(catalogue, plan, output):
    output = Path(output)
    require(not output.exists(), "Refusing to overwrite an existing forecast")
    result = catalogue.export(plan)
    asset = validate_result(result, plan)
    raw = catalogue.read(asset["href"], limit=plan["budget"])
    require(len(raw) == asset["size"] and hashlib.sha256(raw).hexdigest() == asset["sha256"],
            "Exported asset length or checksum differs")
    output = Path(output)
    require(not output.exists(), "Refusing to overwrite an existing forecast")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        path = Path(temp) / "forecast.grib2"
        path.write_bytes(raw)
        count = validate_grib(path, plan)
        os.link(path, output)  # Atomic, fails if an output appeared concurrently.
    return {
        "type": "maritime.weather.response", "version": 1, "request_id": plan["request_id"],
        "model": plan["model"], "run": plan["run"], "source_id": plan["source_id"],
        "source_version": plan["source_version"],
        "bounds": plan["box"], "forecast_times": [iso(t) for t in plan["times"]],
        "fields": plan["fields"], "resolutionDegrees": plan["resolution"],
        "message_count": count, "size": len(raw), "sha256": asset["sha256"],
        "filename": output.name,
    }


def catalogue_candidates(catalogue, now):
    """Read the current catalogue; summaries are keyed by dataset ID in v0.4.1."""
    listing = catalogue.json(PREFIX + "/datasets?format=grib2")
    records = listing.values() if isinstance(listing, dict) else listing
    require(isinstance(listing, (dict, list)), "Invalid catalogue listing")
    candidates = []
    for dataset in records:
        if not original(dataset) or not hash_ok(dataset.get("version")):
            continue
        if not isinstance(dataset.get("id"), str) or not dataset["id"]:
            continue
        try:
            run = utc(dataset["run"])
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        if now - timedelta(hours=24) <= run <= now:
            candidates.append((run, dataset))
    return [d for _, d in sorted(candidates, key=lambda x: (x[0], x[1]["id"]), reverse=True)]


def fulfil_auto(catalogue, request, output, start=None):
    """Prefer freshest compatible original; never relax the request or integrity checks."""
    now = datetime.now(timezone.utc)
    require(not Path(output).exists(), "Refusing to overwrite an existing forecast")
    weather = request.get("weather") or {}
    requested_model(weather)
    tried, reasons = set(), []
    exports = 0
    # One refresh covers a forecast rotation between listing and retrieval.
    for _ in range(2):
        rotated = False
        for summary in catalogue_candidates(catalogue, now):
            if not model_matches(weather, summary.get("model")):
                continue
            key = (summary["id"], summary["version"])
            if key in tried:
                continue
            tried.add(key)
            href = PREFIX + "/datasets/" + quote(key[0], safe="") + "/versions/" + key[1]
            try:
                dataset = catalogue.json(href)
                require(dataset.get("id") == key[0] and dataset.get("version") == key[1],
                        "Catalogue returned a different source version")
                try:
                    plan = prepare(dataset, request, now, start)
                except (ValueError, KeyError, TypeError, AttributeError) as error:
                    reasons.append(f"{key[0]}: {error}")
                    continue
                require(exports < MAX_CANDIDATES, "Automatic export attempt limit reached")
                exports += 1
                return fulfil_plan(catalogue, plan, output)
            except CandidateUnsuitable as error:
                reasons.append(f"{key[0]}: {error}")
            except HTTPError as error:
                if error.code != 404:
                    raise
                rotated = True
                reasons.append(f"{key[0]}: source or export no longer available")
        if not rotated:
            break
    raise ValueError("No compatible original forecast: " + ("; ".join(reasons) or "no current sources"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="http://127.0.0.1:3000")
    parser.add_argument("--token-file", type=Path, required=True)
    parser.add_argument("--dataset-id", help="Optional explicit source override; default: automatic selection")
    parser.add_argument("--request", type=Path)
    parser.add_argument("--sample", action="store_true", help="Explicit AROME Bay of Biscay test request")
    parser.add_argument("--start", help="Optional explicit forecast start UTC")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    require(bool(args.request) != args.sample, "Use --request or --sample, not both")
    if args.sample:
        import uuid
        request = {"type": "maritime.weather.request", "version": 1,
                   "request_id": uuid.uuid4().hex,
                   "weather": {"bounds": {"west": -5, "south": 46, "east": -4.75, "north": 46.25},
                               "parameters": ["wind", "pressure"], "forecastHours": 1,
                               "stepHours": 1, "resolutionDegrees": .025,
                               "maxBytes": 65536, "format": "grib2"}}
    else:
        request = json.loads(args.request.read_text())
    catalogue = Catalogue(args.base, args.token_file.read_text().strip())
    start = utc(args.start) if args.start else None
    if args.dataset_id:
        dataset = catalogue.json(PREFIX + "/datasets/" + quote(args.dataset_id, safe=""))
        manifest = fulfil(catalogue, dataset, request, args.output, start)
    else:
        manifest = fulfil_auto(catalogue, request, args.output, start)
    print(json.dumps(manifest, indent=2))
    print("WS3 SIGNAL K WEATHER REQUEST: PASS")


if __name__ == "__main__":
    main()

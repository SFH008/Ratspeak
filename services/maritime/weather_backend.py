"""Backend contract and independent validation of exact portable GRIB2 replies.

No Signal K, RNS or LXMF imports. Backends implement fulfil(request, output)
and return the version-1 response manifest. Output is a new, private path.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
from typing import Protocol

if __package__:
    from . import weather_grib as grib
else:
    import weather_grib as grib

HEX32 = re.compile(r"[0-9a-f]{32}\Z")
FILENAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,120}\.grib2\Z")
MAX_REQUEST_BYTES = 4096
MAX_GRID_VALUES = 2_000_000


class Backend(Protocol):
    def fulfil(self, request: dict, output: Path) -> dict: ...


def request_id(value):
    return isinstance(value, str) and HEX32.fullmatch(value) is not None


def parse_request(raw, max_bytes):
    """Bounded, exact version-1 request. No implicit relaxation or resampling."""
    grib.require(isinstance(raw, str) and len(raw.encode("utf-8")) <= MAX_REQUEST_BYTES,
                 "Request too large")
    obj = json.loads(raw)
    grib.require(isinstance(obj, dict) and obj.get("type") == "maritime.weather.request"
                 and type(obj.get("version")) is int and obj["version"] == 1
                 and request_id(obj.get("request_id"))
                 and set(obj) == {"type","version","request_id","weather"}, "Unsupported request envelope")
    w = obj.get("weather")
    grib.require(isinstance(w, dict) and w.get("format") == "grib2"
                 and set(w) - {"model","resolutionDegrees","gridResolutionDegrees"} == {"bounds","parameters","forecastHours","stepHours","maxBytes","format"}, "GRIB2 required")
    grib.requested_model(w)
    b = w.get("bounds")
    grib.require(isinstance(b, dict) and set(b) == {"west","south","east","north"}, "Missing bounds")
    box = [b.get(k) for k in ("west", "south", "east", "north")]
    grib.require(all(grib.finite_number(v) for v in box), "Invalid bounds")
    west, south, east, north = box
    grib.require(-180 <= west < east <= 180 and -90 <= south < north <= 90, "Invalid bounds")
    params = w.get("parameters")
    grib.require(isinstance(params, list) and 0 < len(params) <= len(grib.FIELDS)
                 and all(isinstance(p, str) and p in grib.FIELDS for p in params)
                 and len(set(params)) == len(params), "Unsupported parameters")
    h, step, size = (w.get(k) for k in ("forecastHours", "stepHours", "maxBytes"))
    grib.require(type(h) is int and type(step) is int and 0 < step <= h <= 384
                 and h % step == 0, "Invalid duration or step")
    grib.require(type(size) is int and 0 < size <= min(max_bytes, grib.MAX_RESPONSE_BYTES),
                 "Requested budget exceeds provider limit")
    dx,dy = grib.grid_axes(w)
    count = sum(len(grib.FIELDS[p]) for p in params)
    values = ((east-west)/dx+1) * ((north-south)/dy+1) * (h//step+1) * count
    grib.require(values <= MAX_GRID_VALUES, "Requested grid exceeds provider resource limit")
    return obj


def plan_for_manifest(request, manifest, now):
    """Check correlation, provenance and exact forecast parameters before decoding."""
    w = request["weather"]
    grib.require(isinstance(manifest, dict)
                 and manifest.get("type") == "maritime.weather.response"
                 and type(manifest.get("version")) is int and manifest["version"] == 1
                 and manifest.get("request_id") == request["request_id"]
                 and not manifest.get("fixture_only"), "Invalid response envelope")
    grib.require(grib.model_matches(w, manifest.get("model")), "Response model differs from request")
    box = [w["bounds"][k] for k in ("west", "south", "east", "north")]
    model_fields = grib.fields_for_model(manifest.get("model"))
    grib.require(all(p in model_fields for p in w["parameters"]), "Requested parameters differ from model")
    fields = sorted({f for p in w["parameters"] for f in model_fields[p]})
    grib.require(manifest.get("bounds") == box
                 and grib.grid_definition(manifest) == grib.grid_definition(w)
                 and manifest.get("fields") == [list(f) for f in fields],
                 "Response does not match area, grid or requested fields")
    times = [grib.utc(t) for t in manifest["forecast_times"]]
    grib.require(times and times[0] >= now and times == [
        times[0] + timedelta(hours=i)
        for i in range(0, w["forecastHours"]+1, w["stepHours"])],
        "Forecast times do not match request or are stale")
    run = grib.utc(manifest["run"])
    grib.require(now-timedelta(hours=24) <= run <= now and run <= times[0],
                 "Source model run is stale or invalid")
    grib.require(isinstance(manifest.get("model"), str) and 0 < len(manifest["model"]) <= 128
                 and isinstance(manifest.get("source_id"), str) and 0 < len(manifest["source_id"]) <= 256
                 and grib.hash_ok(manifest.get("source_version"))
                 and grib.hash_ok(manifest.get("sha256"))
                 and type(manifest.get("size")) is int and 0 < manifest["size"] <= w["maxBytes"]
                 and type(manifest.get("message_count")) is int
                 and manifest["message_count"] == len(fields)*len(times),
                 "Invalid provenance, size or inventory")
    return {"fields":fields,"times":times,"box":box,"run":grib.iso(run),
            "resolution":w["resolutionDegrees"] if "resolutionDegrees" in w else grib.grid_axes(w)}


def count_frames(raw):
    pos, count = 0, 0
    while pos < len(raw):
        grib.require(len(raw)-pos >= 20 and raw[pos:pos+4] == b"GRIB"
                     and raw[pos+7] == 2, "Invalid GRIB2 framing")
        size = int.from_bytes(raw[pos+8:pos+16],"big")
        grib.require(20 <= size <= len(raw)-pos and raw[pos+size-4:pos+size] == b"7777",
                     "Incomplete GRIB2 frame")
        pos += size
        count += 1
    return count


def verify_file(request, manifest, path, now):
    plan = plan_for_manifest(request, manifest, now)
    grib.require(manifest.get("filename") == path.name and FILENAME.fullmatch(path.name),
                 "Unexpected forecast filename")
    with path.open("rb") as stream:
        raw = stream.read(manifest["size"]+1)
    grib.require(len(raw) == manifest["size"] and hashlib.sha256(raw).hexdigest() == manifest["sha256"],
                 "Forecast size or checksum mismatch")
    grib.require(count_frames(raw) == manifest["message_count"], "GRIB2 frame count mismatch")
    grib.require(grib.validate_grib(path, plan) == manifest["message_count"],
                 "GRIB2 inventory mismatch")
    return raw


class LocalBackend:
    """Serve exact, operator-prepared GRIB2 + JSON manifest pairs. No network."""
    def __init__(self, directory):
        self.directory = Path(directory).resolve(strict=True)
        grib.require(self.directory.is_dir(), "Local forecast directory required")

    def fulfil(self, request, output):
        now = datetime.now(timezone.utc)
        candidates = []
        # Local operator controls the files; inspect bounded metadata only.
        for meta in sorted(self.directory.glob("*.json"))[:128]:
            try:
                if meta.is_symlink() or meta.stat().st_size > 65536:
                    continue
                m = json.loads(meta.read_text())
                original_name = m.get("filename")
                if not isinstance(original_name, str) or not FILENAME.fullmatch(original_name):
                    continue
                source = self.directory / original_name
                if source.is_symlink() or not source.is_file():
                    continue
                m["request_id"] = request["request_id"]
                plan_for_manifest(request, m, now)
                candidates.append((grib.utc(m["run"]), source, m))
            except (ValueError, KeyError, TypeError, AttributeError, OSError):
                continue
        for _, source, m in sorted(candidates, key=lambda x:x[0], reverse=True):
            try:
                raw = verify_file(request, m, source, now)
            except (ValueError, KeyError, TypeError, AttributeError, OSError):
                continue
            with output.open("xb") as stream:
                stream.write(raw)
            return {**m, "filename":output.name}
        raise ValueError("No compatible current local forecast")


class SignalKBackend:
    """Optional adapter. Import the Signal K implementation only when selected."""
    def __init__(self, base, token_file):
        if __package__:
            from . import weather_signalk
        else:
            import weather_signalk
        self.service = weather_signalk
        self.catalogue = weather_signalk.Catalogue(base, Path(token_file).read_text().strip())

    def fulfil(self, request, output):
        return json.loads(json.dumps(self.service.fulfil_auto(self.catalogue, request, output)))

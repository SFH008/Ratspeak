"""Common acquisition and exact-subset cache for provider-independent weather.

The existing Backend.fulfil(request, output) interface is preserved. Sources
plan a portable-grid response and acquire its exact bytes. No network occurs in
the cache or validation layer. No partial data or automatic relaxed request.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
from tempfile import NamedTemporaryFile, TemporaryDirectory
from typing import Protocol

if __package__:
    from . import weather_backend as backend
    from . import weather_grib as grib
else:
    import weather_backend as backend
    import weather_grib as grib

CACHE_NAME = re.compile(r"[0-9a-f]{64}\.cache\Z")
MAX_CACHE_RECORD = (grib.MAX_RESPONSE_BYTES * 4 // 3) + 128 * 1024


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


class SourceUnavailable(ValueError):
    """A specific model run is unavailable; try another eligible run."""


@dataclass(frozen=True)
class Plan:
    source_id: str
    model: str
    run: datetime
    times: tuple
    bounds: tuple
    fields: tuple
    resolution: float | tuple

    def identity(self):
        return {"source_id": self.source_id, "model": self.model,
                "run": grib.iso(self.run), "forecast_times": [grib.iso(t) for t in self.times],
                "bounds": list(self.bounds), "fields": [list(f) for f in self.fields],
                **({"gridResolutionDegrees":{"longitude":self.resolution[0],"latitude":self.resolution[1]}}
                   if isinstance(self.resolution,tuple) else {"resolutionDegrees":self.resolution})}

    def manifest(self, request_id, raw, filename):
        identity = self.identity()
        digest = sha(raw)
        return {"type": "maritime.weather.response", "version": 1,
                "request_id": request_id, **identity,
                "source_version": sha(canonical({"identity": identity, "sha256": digest})),
                "message_count": len(self.fields) * len(self.times),
                "size": len(raw), "sha256": digest, "filename": filename}


@dataclass(frozen=True)
class Acquired:
    """Bytes plus bounded source-processing evidence; retained on cache hits."""
    raw: bytes
    processing: dict

    def __post_init__(self):
        grib.require(isinstance(self.raw, bytes) and isinstance(self.processing, dict)
                     and "acquisition" not in self.processing
                     and len(canonical(self.processing)) <= 65536,
                     "Invalid acquisition processing evidence")


class AcquisitionSource(Protocol):
    def plans(self, request: dict, now: datetime): ...
    def acquire(self, plan: Plan, max_bytes: int) -> bytes | Acquired: ...


class SubsetCache:
    """Single-writer exact-subset disk cache, bounded by entries and disk bytes.

    A cache entry includes expected digest and bytes in a single atomically
    replaced record. The enclosing provider owns its private cache directory.
    Identical selections can reuse bytes even with different request IDs.
    """
    def __init__(self, directory, max_bytes=64 * 1024 * 1024, max_entries=64):
        self.directory = Path(directory)
        grib.require(max_bytes > 0 and max_entries > 0, "Invalid cache limits")
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        grib.require(not self.directory.is_symlink() and self.directory.is_dir(),
                     "Private cache directory required")
        self.max_bytes = max_bytes
        self.max_entries = max_entries

    def _path(self, plan):
        return self.directory / (sha(canonical(plan.identity())) + ".cache")

    def get(self, plan, budget):
        path = self._path(plan)
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_CACHE_RECORD:
                return None
            with path.open("rb") as stream:
                encoded = stream.read(MAX_CACHE_RECORD + 1)
            if len(encoded) > MAX_CACHE_RECORD:
                return None
            entry = json.loads(encoded)
            if entry["identity"] != plan.identity() or not 0 < entry["size"] <= budget:
                return None
            raw = base64.b64decode(entry["bytes"], validate=True)
            if len(raw) != entry["size"] or sha(raw) != entry["sha256"]:
                return None
            processing = entry.get("processing")
            if processing is not None:
                if entry.get("processing_sha256") != sha(canonical(processing)):
                    return None
                return Acquired(raw, processing)
            return raw
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            return None

    def put(self, plan, raw):
        extra = {}
        if isinstance(raw, Acquired):
            extra = {"processing": raw.processing,
                     "processing_sha256": sha(canonical(raw.processing))}
            raw = raw.raw
        grib.require(0 < len(raw) <= grib.MAX_RESPONSE_BYTES, "Invalid cached size")
        payload = canonical({"identity": plan.identity(), "size": len(raw),
                             "sha256": sha(raw), "bytes": base64.b64encode(raw).decode("ascii"), **extra})
        if len(payload) > min(self.max_bytes, MAX_CACHE_RECORD):
            return
        path = self._path(plan)
        entries = []
        for candidate in self.directory.iterdir():
            if not CACHE_NAME.fullmatch(candidate.name) or candidate == path:
                continue
            meta = candidate.lstat()
            if stat.S_ISREG(meta.st_mode):
                entries.append((meta.st_mtime_ns, meta.st_size, candidate))
        total = sum(row[1] for row in entries)
        for _, size, candidate in sorted(entries):
            if total + len(payload) <= self.max_bytes and len(entries) < self.max_entries:
                break
            candidate.unlink()
            entries = [row for row in entries if row[2] != candidate]
            total -= size
        # The provider uses this cache with a single writer. Never follow a
        # symlink when publishing; replace only this generated cache key.
        tmp = None
        try:
            with NamedTemporaryFile(dir=self.directory, prefix=".acquire-", delete=False) as stream:
                tmp = Path(stream.name)
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, path)
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)


class AcquisitionBackend:
    """Backend-compatible source boundary, independent of RNS or Signal K."""
    def __init__(self, source: AcquisitionSource, cache: SubsetCache, clock=None):
        self.source = source
        self.cache = cache
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    def fulfil(self, request, output):
        request = backend.parse_request(json.dumps(request), grib.MAX_RESPONSE_BYTES)
        output = Path(output)
        grib.require(backend.FILENAME.fullmatch(output.name) and not output.exists(),
                     "New GRIB2 output path required")
        now = self.clock()
        budget = request["weather"]["maxBytes"]
        for plan in self.source.plans(request, now):
            grib.require(grib.model_matches(request["weather"], plan.model), "Source model differs")
            raw = self.cache.get(plan, budget)
            from_cache = raw is not None
            if raw is None:
                try:
                    raw = self.source.acquire(plan, budget)
                except SourceUnavailable:
                    continue
            captured = raw
            processing = {}
            if isinstance(captured, Acquired):
                raw, processing = captured.raw, captured.processing
            grib.require_acquisition(isinstance(raw, bytes) and len(raw)>0,"validation_failed")
            grib.require_acquisition(len(raw)<=budget,"file_limit")
            manifest = plan.manifest(request["request_id"], raw, "forecast.grib2")
            if processing:
                manifest["source_version"] = sha(canonical({"identity": plan.identity(),
                    "sha256": manifest["sha256"], "processing": processing}))
            # Decode independently on both fresh and cached paths before writing
            # any caller-visible file. Source version identifies this exact subset,
            # not a purported checksum of the entire upstream global cycle.
            with TemporaryDirectory() as temp:
                staged = Path(temp) / "forecast.grib2"
                staged.write_bytes(raw)
                try:
                    backend.verify_file(request, manifest, staged, now)
                except (ValueError, OSError, subprocess.SubprocessError) as exc:
                    if from_cache:
                        # Invalid cached content is never delivered; acquire afresh
                        # on an explicit subsequent request or after cache cleanup.
                        raise grib.AcquisitionRejected("validation_failed") from exc
                    raise grib.AcquisitionRejected("validation_failed") from exc
            if not from_cache:
                self.cache.put(plan, captured)
            with output.open("xb") as stream:
                stream.write(raw)
            return {**manifest, "filename": output.name,
                    "processing": {**processing, "acquisition": "cached_subset" if from_cache else "on_demand"}}
        raise grib.AcquisitionRejected("source_unavailable")

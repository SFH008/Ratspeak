"""Authenticated Météo-France WCS native GRIB2 subsets (AROME and ARPEGE).

Provider-only API key; no Signal K, no model substitution, no remapping.
Only explicit forecast requests contact the upstream service.
"""
from datetime import datetime, timedelta, timezone
import os
import http.client
from pathlib import Path
import stat
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

if __package__:
    from . import weather_acquisition as acquisition, weather_backend as backend, weather_grib as grib
else:
    import weather_acquisition as acquisition
    import weather_backend as backend
    import weather_grib as grib

BASE = "https://public-api.meteofrance.fr/public"
MODELS = {
    "AROME": ("arome", "MF-NWP-HIGHRES-AROME-0025-FRANCE-WCS", .025, 42,
              "METEO-FRANCE:AROME-0.025"),
    "ARPEGE": ("arpege", "MF-NWP-GLOBAL-ARPEGE-01-GLOBE-WCS", .1, 102,
               "METEO-FRANCE:ARPEGE-0.1-GLOBAL"),
}
COVERAGES = {
    ("10u", "heightAboveGround", 10): ("U_COMPONENT_OF_WIND__SPECIFIC_HEIGHT_LEVEL_ABOVE_GROUND", 10),
    ("10v", "heightAboveGround", 10): ("V_COMPONENT_OF_WIND__SPECIFIC_HEIGHT_LEVEL_ABOVE_GROUND", 10),
    ("prmsl", "meanSea", 0): ("PRESSURE__MEAN_SEA_LEVEL", None),
    ("max_i10fg", "heightAboveGround", 10): ("WIND_SPEED_GUST__SPECIFIC_HEIGHT_LEVEL_ABOVE_GROUND", 10),
    ("2t", "heightAboveGround", 2): ("TEMPERATURE__SPECIFIC_HEIGHT_LEVEL_ABOVE_GROUND", 2),
}
SUPPORTED = {
    "AROME": ("wind", "pressure", "gust_10m_1h_max"),
    "ARPEGE": ("wind", "pressure", "gust_10m_1h_max", "air_temperature_2m"),
}
MAX_TIMES = 9
MAX_RUNS = 3
MAX_FETCHES = 1 + MAX_RUNS * MAX_TIMES * len(COVERAGES)
MAX_CATALOGUE_BYTES = 16 * 1024 * 1024
MIN_PAUSE = 0.75
KEY_LIMIT = 4096


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def read_key(path):
    """Read an owner-only regular file, never symlinks, arguments or LXMF."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            meta = os.fstat(stream.fileno())
            if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid()
                    or meta.st_mode & 0o077 or not 0 < meta.st_size <= KEY_LIMIT):
                raise ValueError("Private API key file required")
            raw = stream.read(KEY_LIMIT + 1)
        key = raw.decode("ascii").strip()
        if len(raw) > KEY_LIMIT or not key or not all(33 <= ord(c) <= 126 for c in key):
            raise ValueError("Invalid API key file")
        return key
    except (OSError, UnicodeError, ValueError):
        # Never disclose key, path or file contents in protocol/log errors.
        raise ValueError("Readable owner-only Météo-France API key file required") from None


def aligned(value, resolution):
    return abs(value / resolution - round(value / resolution)) <= 1e-8


def request_settings(model, request, now):
    w = request["weather"]
    _, _, resolution, max_hour, _ = MODELS[model]
    grib.require_acquisition(grib.requested_model(w) in (None, model), "unsupported_model")
    grib.require_acquisition(w["resolutionDegrees"] == resolution, "unsupported_grid")
    box = tuple(float(w["bounds"][k]) for k in ("west", "south", "east", "north"))
    west, south, east, north = box
    grib.require_acquisition(-180 <= west < east < 180 and -90 <= south < north <= 90
        and east-west < 180 and all(aligned(v, resolution) for v in box)
        and round((east-west)/resolution) >= 1 and round((north-south)/resolution) >= 1,
        "unsupported_area")
    grib.require_acquisition(set(w["parameters"]) <= set(SUPPORTED[model]), "unsupported_parameters")
    count = w["forecastHours"] // w["stepHours"] + 1
    grib.require_acquisition(count <= MAX_TIMES and w["forecastHours"] <= max_hour, "unsupported_times")
    fields = tuple(sorted({field for param in w["parameters"] for field in grib.FIELDS[param]}))
    start = now.replace(minute=0, second=0, microsecond=0)
    if start < now:
        start += timedelta(hours=1)
    times = tuple(start + timedelta(hours=h) for h in range(0, w["forecastHours"]+1, w["stepHours"]))
    return box, fields, times


def common_runs(raw, fields, now, coverages=COVERAGES):
    """Only choose actual advertised runs common to every requested field."""
    try:
        root = ET.fromstring(raw)
        grib.require(root.tag.rsplit("}",1)[-1] == "Capabilities", "Invalid WCS catalogue")
        runs = {coverages[field][0]: set() for field in fields}
        for node in root.iter():
            if node.tag.rsplit("}",1)[-1] != "CoverageId" or not node.text:
                continue
            prefix, sep, suffix = node.text.strip().partition("___")
            if not sep or prefix not in runs:
                continue
            try:
                run = datetime.strptime(suffix, "%Y-%m-%dT%H.%M.%SZ").replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            if now-timedelta(hours=24) <= run <= now:
                runs[prefix].add(run)
        return sorted(set.intersection(*runs.values()), reverse=True)
    except (ET.ParseError, ValueError):
        raise grib.AcquisitionRejected("validation_failed") from None


def endpoint(model, operation, params=(), models=MODELS):
    api, service, _, _, _ = models[model]
    query = [("service","WCS"), ("version","2.0.1"), *params]
    return f"{BASE}/{api}/1.0/wcs/{service}/{operation}?" + urllib.parse.urlencode(query)


def coverage_url(plan, field, valid, models=MODELS, coverages=COVERAGES):
    name, height = coverages[field]
    west, south, east, north = plan.bounds
    params = [
        ("coverageid", f"{name}___{plan.run:%Y-%m-%dT%H.%M.%SZ}"),
        ("subset", f"long({west:g},{east:g})"),
        ("subset", f"lat({south:g},{north:g})"),
        ("subset", f"time({grib.iso(valid)})"),
        ("format", "application/wmo-grib"),
    ]
    if height is not None:
        params.append(("subset", f"height({height})"))
    return endpoint(plan.model, "GetCoverage", params, models)


class MeteoFranceSource:
    models = MODELS
    def __init__(self, model, key_file, opener=None, clock=time.monotonic, sleep=time.sleep):
        grib.require(model in self.models, "Unsupported Météo-France model")
        self.model = model
        self.key_file = Path(key_file)
        read_key(self.key_file)  # fail at startup without contacting upstream
        self.opener = opener or urllib.request.build_opener(NoRedirect())
        self.clock, self.sleep = clock, sleep
        self.last_fetch = None
        self.fetches_left = MAX_FETCHES

    def capabilities(self):
        _, _, resolution, horizon, source_id = MODELS[self.model]
        # Nominal model horizons, not a promise of availability on every run.
        # Coverage/time/size are independently checked for every request.
        return [{"model":self.model,"sourceId":source_id,"parameters":list(SUPPORTED[self.model]),
                 "resolutionDegrees":resolution,"maxTimes":MAX_TIMES,
                 "maxForecastHour":horizon,"hourlyThrough":horizon,
                 "maxGridValues":backend.MAX_GRID_VALUES,
                 "coverage":"aligned_nonwrapping_regional"}]

    def fetch(self, url, budget, *, catalogue=False):
        grib.require_acquisition(self.fetches_left > 0, "source_unavailable")
        self.fetches_left -= 1
        if self.last_fetch is not None:
            self.sleep(max(0, MIN_PAUSE-(self.clock()-self.last_fetch)))
        try:
            key = read_key(self.key_file)
            req = urllib.request.Request(url, headers={"apikey":key,
                "Accept":"application/xml" if catalogue else "application/octet-stream",
                "User-Agent":"Ratspeak-Maritime/WS3-MeteoFrance"})
            with self.opener.open(req, timeout=30) as reply:
                raw = reply.read(budget + 1)
                grib.require_acquisition(0 < len(raw) <= budget,
                    "source_unavailable" if catalogue else "file_limit")
                length = reply.headers.get("Content-Length")
                if length is not None:
                    grib.require_acquisition(length.isdecimal() and len(raw)==int(length), "validation_failed")
                return raw
        except urllib.error.HTTPError as error:
            if not catalogue and error.code == 404:
                raise acquisition.SourceUnavailable("Requested WCS field or time unavailable") from None
            raise grib.AcquisitionRejected("source_unavailable") from None
        except (OSError, http.client.HTTPException, ValueError) as error:
            if isinstance(error, grib.AcquisitionRejected):
                raise
            raise grib.AcquisitionRejected("source_unavailable") from None
        finally:
            self.last_fetch = self.clock()

    def plans(self, request, now):
        self.fetches_left = MAX_FETCHES
        box, fields, times = request_settings(self.model, request, now)
        _, _, resolution, horizon, source_id = MODELS[self.model]
        raw = self.fetch(endpoint(self.model,"GetCapabilities"),MAX_CATALOGUE_BYTES,catalogue=True)
        eligible = [r for r in common_runs(raw,fields,now)
                    if r <= times[0] and times[-1]-r <= timedelta(hours=horizon)
                    and (("max_i10fg","heightAboveGround",10) not in fields
                         or times[0]-r >= timedelta(hours=1))]
        for run in eligible[:MAX_RUNS]:
            yield acquisition.Plan(source_id,self.model,run,times,box,fields,resolution)

    def acquire(self, plan, max_bytes):
        remaining = max_bytes
        pieces = {}
        # Check latest requested time first; accumulate only one complete run.
        for valid in (plan.times[-1],) + plan.times[:-1]:
            for field in plan.fields:
                grib.require_acquisition(remaining >= 20, "file_limit")
                raw = self.fetch(coverage_url(plan,field,valid),remaining)
                try:
                    count = backend.count_frames(raw)
                except ValueError:
                    raise grib.AcquisitionRejected("validation_failed") from None
                grib.require_acquisition(count==1,"validation_failed")
                pieces[valid,field] = raw
                remaining -= len(raw)
        return acquisition.Acquired(b"".join(pieces[t,f] for t in plan.times for f in plan.fields),
             {"source_catalogue":endpoint(self.model,"GetCapabilities"),
              "method":"native-wcs-subset"})

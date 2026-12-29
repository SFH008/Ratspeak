"""Independent NOAA NOMADS GFS 0.25° regional subset acquisition.

No Signal K, RNS or LXMF dependency. Initial scope: exact wind and pressure
on aligned 0.25° grids, at most 25 time steps per request. No interpolation.
"""
from datetime import datetime, timedelta, timezone
import argparse
import json
from pathlib import Path
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

if __package__:
    from . import weather_acquisition as acquisition, weather_backend as backend, weather_grib as grib
else:
    import weather_acquisition as acquisition
    import weather_backend as backend
    import weather_grib as grib

URL = "https://nomads.ncep.noaa.gov/cgi-bin/filter_gfs_0p25.pl"
SOURCE = "NOAA:NCEP:GFS-0.25"
MAX_TIMES = 25
MAX_FETCHES = MAX_TIMES + 4
# Independent level groups avoid NOMADS variable/level cross-products.
PARAMETERS = ("wind","pressure","gust_instant","air_temperature_2m","cape_surface")
GROUPS = (
    (("10u","heightAboveGround",10),("10v","heightAboveGround",10),("prmsl","meanSea",0)),
    (("gust","surface",0),("cape","surface",0)),
    (("2t","heightAboveGround",2),),
)

def field_groups(fields):
    return [tuple(f for f in group if f in fields) for group in GROUPS
            if any(f in fields for f in group)]
MIN_PAUSE = 10.0


def ceil_hour(now):
    hour = now.replace(minute=0, second=0, microsecond=0)
    return hour if now == hour else hour + timedelta(hours=1)


def plans(request, now):
    w = request["weather"]
    grib.require_acquisition(grib.requested_model(w) in (None, "GFS"), "unsupported_model")
    grib.require_acquisition(w["resolutionDegrees"] == 0.25, "unsupported_grid")
    box = tuple(float(w["bounds"][k]) for k in ("west", "south", "east", "north"))
    west, south, east, north = box
    # The common decoder currently handles non-wrapping regions only.
    grib.require_acquisition(-180 <= west < east < 180 and -90 <= south < north <= 90
                 and east - west >= .25 and north - south >= .25
                 and east - west < 180
                 and all(v * 4 == round(v * 4) for v in box),
                 "unsupported_area")
    grib.require_acquisition(set(w["parameters"]) <= set(PARAMETERS), "unsupported_parameters")
    count = w["forecastHours"] // w["stepHours"] + 1
    grib.require_acquisition(count <= MAX_TIMES, "unsupported_times")
    fields = tuple(sorted({field for param in w["parameters"] for field in grib.FIELDS[param]}))
    grib.require_acquisition(count * len(field_groups(fields)) <= MAX_TIMES, "unsupported_times")
    start = ceil_hour(now)
    # Requests with regular 3h-multiple intervals use the next UTC 3h valid
    # time so the same requested interval remains possible beyond f120.
    if w["stepHours"] % 3 == 0:
        start += timedelta(hours=(-start.hour) % 3)
    times = tuple(start + timedelta(hours=i) for i in
                  range(0, w["forecastHours"] + 1, w["stepHours"]))
    # Conservative publication lag; subsequent candidates are older *GFS*
    # cycles only. No fallback to a different model or reduced time span.
    available = now - timedelta(hours=4)
    latest = available.replace(hour=(available.hour // 6) * 6,
                               minute=0, second=0, microsecond=0)
    for i in range(4):
        run = latest - timedelta(hours=6*i)
        if now-run > timedelta(hours=24):
            continue
        hours = [int((valid-run).total_seconds() // 3600) for valid in times]
        if all(0 <= h <= 384 and (h <= 120 or h % 3 == 0) for h in hours):
            yield acquisition.Plan(SOURCE, "GFS", run, times, box, fields, .25)


def filter_url(plan, valid, fields=None):
    fields = plan.fields if fields is None else fields
    grib.require(len(field_groups(fields)) == 1, "GFS query requires one compatible field group")
    h = int((valid-plan.run).total_seconds() // 3600)
    west, south, east, north = plan.bounds
    variables = {}
    if ("10u", "heightAboveGround", 10) in fields:
        variables.update(var_UGRD="on", var_VGRD="on", lev_10_m_above_ground="on")
    if ("prmsl", "meanSea", 0) in fields:
        variables.update(var_PRMSL="on", lev_mean_sea_level="on")
    if ("gust","surface",0) in fields:
        variables.update(var_GUST="on",lev_surface="on")
    if ("cape","surface",0) in fields:
        variables.update(var_CAPE="on",lev_surface="on")
    if ("2t","heightAboveGround",2) in fields:
        variables.update(var_TMP="on",lev_2_m_above_ground="on")
    query = {"file": f"gfs.t{plan.run:%H}z.pgrb2.0p25.f{h:03d}", **variables,
             "subregion": "", "leftlon": west, "rightlon": east,
             "toplat": north, "bottomlat": south,
             "dir": f"/gfs.{plan.run:%Y%m%d}/{plan.run:%H}/atmos"}
    return URL + "?" + urllib.parse.urlencode(query)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class GfsSource:
    def __init__(self, opener=None, clock=time.monotonic, sleep=time.sleep):
        self.opener = opener or urllib.request.build_opener(NoRedirect())
        self.clock, self.sleep = clock, sleep
        self.last_fetch = None
        self.fetches_left = MAX_FETCHES

    def capabilities(self):
        # Static source constraints, not evidence that a specific run exists.
        return [{"model":"GFS","sourceId":SOURCE,"parameters":list(PARAMETERS),
                 "resolutionDegrees":.25,"maxTimes":MAX_TIMES,
                 "maxForecastHour":384,"hourlyThrough":120,
                 "maxGridValues":backend.MAX_GRID_VALUES,
                 "coverage":"aligned_nonwrapping_regional"}]

    def plans(self, request, now):
        self.fetches_left = MAX_FETCHES
        return plans(request, now)

    def fetch(self, url, budget):
        grib.require(self.fetches_left > 0, "GFS acquisition fetch budget exhausted")
        self.fetches_left -= 1
        if self.last_fetch is not None:
            self.sleep(max(0, MIN_PAUSE-(self.clock()-self.last_fetch)))
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Ratspeak-Maritime/WS3-GFS"})
            with self.opener.open(req, timeout=30) as reply:
                length = reply.headers.get("Content-Length")
                if length is not None:
                    grib.require_acquisition(0 < int(length) <= budget, "file_limit")
                raw = reply.read(budget + 1)
                grib.require_acquisition(0 < len(raw) <= budget, "file_limit")
                if length is not None:
                    grib.require(len(raw) == int(length), "Incomplete GFS response")
                return raw
        except urllib.error.HTTPError as error:
            if error.code == 404:
                raise acquisition.SourceUnavailable("GFS cycle or forecast step unavailable") from error
            raise grib.AcquisitionRejected("source_unavailable") from error
        except urllib.error.URLError as error:
            raise grib.AcquisitionRejected("source_unavailable") from error
        finally:
            self.last_fetch = self.clock()

    def acquire(self, plan, max_bytes):
        # Fetch the last requested step first to detect a not-yet-complete cycle
        # before fetching the remaining steps. Output order remains chronological.
        parts = {}
        remaining = max_bytes
        order = (plan.times[-1],) + plan.times[:-1]
        for valid in order:
            chunks = []
            for fields in field_groups(plan.fields):
                grib.require_acquisition(remaining >= 20 * len(fields), "file_limit")
                raw = self.fetch(filter_url(plan, valid, fields), remaining)
                grib.require(backend.count_frames(raw) == len(fields), "GFS field count differs")
                chunks.append(raw)
                remaining -= len(raw)
            parts[valid] = b"".join(chunks)
        return b"".join(parts[t] for t in plan.times)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--bounds", nargs=4, type=float, required=True, metavar=("W","S","E","N"))
    parser.add_argument("--hours", type=int, default=1)
    parser.add_argument("--step", type=int, default=1)
    parser.add_argument("--parameters", nargs="+", choices=PARAMETERS, default=["wind","pressure"])
    parser.add_argument("--max-bytes", type=int, default=65536)
    args = parser.parse_args()
    sidecar = args.output.with_suffix(".json")
    if args.output.exists() or sidecar.exists():
        parser.error("Use a new output filename; existing files are not overwritten")
    request = {"type":"maritime.weather.request","version":1,"request_id":uuid.uuid4().hex,
               "weather":{"model":"GFS","bounds":dict(zip(("west","south","east","north"), args.bounds)),
                          "parameters":args.parameters,"forecastHours":args.hours,"stepHours":args.step,
                          "resolutionDegrees":.25,"maxBytes":args.max_bytes,"format":"grib2"}}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    worker = acquisition.AcquisitionBackend(GfsSource(), acquisition.SubsetCache(args.cache))
    result = worker.fulfil(request,args.output)
    with sidecar.open("x") as stream:
        json.dump(result,stream,indent=2)
    print(json.dumps(result,indent=2))
    print("GFS ON-DEMAND SUBSET: PASS")


if __name__ == "__main__":
    main()

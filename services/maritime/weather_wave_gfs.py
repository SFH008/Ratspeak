"""NOAA global GFS-Wave 0.25 degree native regional subset adapter.

Do not interpolate, zero-fill, or reinterpret source wave partitions.
The atmospheric GFS adapter supplies only the bounded NOMADS HTTP fetcher.
"""
from datetime import timedelta, datetime, timezone
import argparse
import json
from pathlib import Path
import urllib.parse
import uuid

if __package__:
    from . import weather_acquisition as acquisition, weather_backend as backend
    from . import weather_grib as grib, weather_gfs as gfs
    from .weather_parameters import WAVE_PRODUCTS
else:
    import weather_acquisition as acquisition
    import weather_backend as backend
    import weather_grib as grib
    import weather_gfs as gfs
    from weather_parameters import WAVE_PRODUCTS

URL = "https://nomads.ncep.noaa.gov/cgi-bin/filter_gfswave.pl"
MODEL = "GFS-WAVE"
SOURCE = "NOAA:NCEP:GFS-WAVE-0.25"
RES = .25
PARAMETERS = tuple(WAVE_PRODUCTS)
VAR_NAMES = ("HTSGW","PERPW","DIRPW","WVHGT","WVPER","WVDIR","SWELL","SWPER","SWDIR")
VARIABLES = {WAVE_PRODUCTS[p][0]: var for p,var in zip(PARAMETERS,VAR_NAMES)}
MAX_TIMES = gfs.MAX_TIMES

def plans(request, now):
    w = request["weather"]
    grib.require_acquisition(grib.requested_model(w) in (None,MODEL),"unsupported_model")
    grib.require_acquisition(w["resolutionDegrees"]==RES,"unsupported_grid")
    box = tuple(float(w["bounds"][k]) for k in ("west","south","east","north"))
    west,south,east,north = box
    grib.require_acquisition(-180<=west<east<=179.75 and -90<=south<north<=90
        and east-west>=RES and north-south>=RES and east-west<180
        and all(v/RES==round(v/RES) for v in box),"unsupported_area")
    grib.require_acquisition(set(w["parameters"])<=set(PARAMETERS),"unsupported_parameters")
    count = w["forecastHours"]//w["stepHours"]+1
    grib.require_acquisition(count<=MAX_TIMES,"unsupported_times")
    fields = tuple(sorted({field for p in w["parameters"] for field in grib.FIELDS[p]}))
    start = gfs.ceil_hour(now)
    if w["stepHours"]%3==0:
        start += timedelta(hours=(-start.hour)%3)
    times = tuple(start+timedelta(hours=i) for i in
                  range(0,w["forecastHours"]+1,w["stepHours"]))
    available = now-timedelta(hours=6)
    latest = available.replace(hour=available.hour//6*6,minute=0,second=0,microsecond=0)
    for i in range(4):
        run = latest-timedelta(hours=6*i)
        if now-run>timedelta(hours=24):
            continue
        hours = [int((valid-run).total_seconds()//3600) for valid in times]
        if all(0<=h<=384 and (h<=120 or h%3==0) for h in hours):
            yield acquisition.Plan(SOURCE,MODEL,run,times,box,fields,RES)

def filter_url(plan, valid):
    h = int((valid-plan.run).total_seconds()//3600)
    west,south,east,north = plan.bounds
    # Live probe: requested -10..-8 yielded -10..-8.25, while latitude
    # endpoints were inclusive. Extend only the upstream selection by one
    # native column; exact decoded final bounds remain compulsory.
    query = {"file":f"gfswave.t{plan.run:%H}z.global.0p25.f{h:03d}.grib2",
             "dir":f"/gfs.{plan.run:%Y%m%d}/{plan.run:%H}/wave/gridded",
             "subregion":"","leftlon":west,"rightlon":east+RES,
             "bottomlat":south,"toplat":north}
    for field in plan.fields:
        query["var_"+VARIABLES[field]] = "on"
        query["lev_surface" if field[1]=="surface" else "lev_1_in_sequence"] = "on"
    return URL+"?"+urllib.parse.urlencode(query)

class GfsWaveSource(gfs.GfsSource):
    def capabilities(self):
        return [{"model":MODEL,"sourceId":SOURCE,"parameters":list(PARAMETERS),
                 "resolutionDegrees":RES,"maxTimes":MAX_TIMES,
                 "maxForecastHour":384,"hourlyThrough":120,
                 "maxGridValues":backend.MAX_GRID_VALUES,
                 "coverage":"aligned_nonwrapping_regional"}]

    def plans(self,request,now):
        self.fetches_left = gfs.MAX_FETCHES
        return plans(request,now)

    def acquire(self,plan,max_bytes):
        remaining = max_bytes
        parts = {}
        # Check last valid time first, preserving original bytes and bitmaps.
        for valid in (plan.times[-1],)+plan.times[:-1]:
            grib.require_acquisition(remaining>=20*len(plan.fields),"file_limit")
            raw = self.fetch(filter_url(plan,valid),remaining)
            grib.require(backend.count_frames(raw)==len(plan.fields),"Wave field count differs")
            parts[valid] = raw
            remaining -= len(raw)
        return acquisition.Acquired(b"".join(parts[t] for t in plan.times),
            {"method":"native_subset","missing_values":"preserved",
             "upstream_east_padding_degrees":RES})

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache",required=True,type=Path)
    parser.add_argument("--output",required=True,type=Path)
    parser.add_argument("--bounds",nargs=4,required=True,type=float,metavar=("W","S","E","N"))
    parser.add_argument("--hours",type=int,default=1)
    parser.add_argument("--step",type=int,default=1)
    parser.add_argument("--parameters",nargs="+",choices=PARAMETERS,default=list(PARAMETERS))
    parser.add_argument("--max-bytes",type=int,default=65536)
    args = parser.parse_args()
    sidecar = args.output.with_suffix(".json")
    if args.output.exists() or sidecar.exists():
        parser.error("Use a new output filename; existing files are not overwritten")
    request = {"type":"maritime.weather.request","version":1,"request_id":uuid.uuid4().hex,
               "weather":{"model":MODEL,"bounds":dict(zip(("west","south","east","north"),args.bounds)),
                          "parameters":args.parameters,"forecastHours":args.hours,"stepHours":args.step,
                          "resolutionDegrees":RES,"maxBytes":args.max_bytes,"format":"grib2"}}
    args.output.parent.mkdir(parents=True,exist_ok=True)
    worker = acquisition.AcquisitionBackend(GfsWaveSource(),acquisition.SubsetCache(args.cache))
    result = worker.fulfil(request,args.output)
    with sidecar.open("x") as stream:
        json.dump(result,stream,indent=2)
    print(json.dumps(result,indent=2))
    print("GFS-WAVE ON-DEMAND SUBSET: PASS")

if __name__=="__main__":
    main()

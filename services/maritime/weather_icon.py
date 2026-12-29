"""DWD ICON-EU v1 acquisition and explicit nearest-neighbour GRIB2 remapping.

Initial gate: independently acquired small regional subsets. The known source
grid UUID and count are pinned until a new grid is independently validated.
"""
import argparse
from datetime import datetime, timedelta, timezone
import io
import json
import os
import subprocess
import sys
from pathlib import Path
import urllib.error
import urllib.request
import uuid

if __package__:
    from . import weather_acquisition as acquisition, weather_backend as backend, weather_grib as grib
else:
    import weather_acquisition as acquisition
    import weather_backend as backend
    import weather_grib as grib

BASE = "https://opendata.dwd.de/weather/nwp/v1/m/icon-eu/p/"
SOURCE = "DWD:ICON-EU"
GRID = "832c1507fbc73eb384139890094d2c60"
COUNT = 768608
RES = .0625
MAX_TIMES = 9
MAX_LEAD = 48
MAX_FILE = 4 * 1024 * 1024
MAX_DOWNLOAD = 128 * 1024 * 1024
MAX_FETCHES = 40
MAX_DISTANCE_KM = 10
COVERAGE_BOUNDS = (-25.5,24.8,64,71.7)
SYSTEM_PYTHON = "/usr/bin/python3"
WORKER_TIMEOUT = 600
PARAMS = {("10u","heightAboveGround",10):"U_10M",
          ("10v","heightAboveGround",10):"V_10M",
          ("prmsl","meanSea",0):"PMSL",
          ("max_i10fg","heightAboveGround",10):"VMAX_10M",
          ("2t","heightAboveGround",2):"T_2M",
          ("CAPE_ML","unknown",0):"CAPE_ML"}
PARAMETERS = ("wind","pressure","gust_10m_1h_max","air_temperature_2m","cape_mean_layer")


def plans(request, now):
    w = request["weather"]
    grib.require_acquisition(grib.requested_model(w) in (None,"ICON-EU"), "unsupported_model")
    grib.require_acquisition(w["resolutionDegrees"] == RES, "unsupported_grid")
    box = tuple(float(w["bounds"][k]) for k in ("west","south","east","north"))
    west,south,east,north = box
    # Coordinate extrema are only a rough rejection gate, not true coverage.
    w0,s0,e0,n0 = COVERAGE_BOUNDS
    grib.require_acquisition(w0 <= west < east <= e0 and s0 <= south < north <= n0
                 and east-west >= RES and north-south >= RES
                 and all(v/RES == round(v/RES) for v in box),
                 "unsupported_area")
    fields = tuple(sorted({field for param in w["parameters"] for field in grib.FIELDS[param]}))
    grib.require_acquisition(all(f in PARAMS for f in fields), "unsupported_parameters")
    grib.require_acquisition(w["forecastHours"]//w["stepHours"]+1 <= MAX_TIMES, "unsupported_times")
    grib.require_acquisition((w["forecastHours"]//w["stepHours"]+1)*len(fields)+2 <= MAX_FETCHES, "unsupported_times")
    start = now.replace(minute=0,second=0,microsecond=0)
    if start < now:
        start += timedelta(hours=1)
    times = tuple(start+timedelta(hours=h) for h in range(0,w["forecastHours"]+1,w["stepHours"]))
    latest = now-timedelta(hours=3)
    latest = latest.replace(hour=latest.hour//3*3,minute=0,second=0,microsecond=0)
    for i in range(3):
        run = latest-timedelta(hours=3*i)
        if now-run <= timedelta(hours=24) and all(0 <= (t-run).total_seconds() <= MAX_LEAD*3600 for t in times):
            yield acquisition.Plan(SOURCE,"ICON-EU",run,times,box,fields,RES)


def field_url(run, parameter, lead):
    grib.require(parameter in (*PARAMS.values(),"CLAT","CLON") and type(lead) is int
                 and 0 <= lead <= MAX_LEAD, "Invalid DWD file selection")
    return f"{BASE}{parameter}/r/{run:%Y-%m-%dT%H}%3A00/s/PT{lead:03d}H00M.grib2"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None


class IconSource:
    def __init__(self, opener=None):
        self.opener = opener or urllib.request.build_opener(NoRedirect())
        self.remaining = MAX_DOWNLOAD
        self.fetches = MAX_FETCHES

    def capabilities(self):
        return [{"model":"ICON-EU","sourceId":SOURCE,"parameters":list(PARAMETERS),
                 "resolutionDegrees":RES,"maxTimes":MAX_TIMES,
                 "maxForecastHour":MAX_LEAD,"hourlyThrough":MAX_LEAD,
                 "maxGridValues":backend.MAX_GRID_VALUES,
                 "coverage":"aligned_nonwrapping_regional",
                 "coverageBounds":list(COVERAGE_BOUNDS),"gridProcessing":"nearest-neighbour"}]

    def plans(self,request,now):
        self.remaining = MAX_DOWNLOAD
        self.fetches = MAX_FETCHES
        return plans(request,now)

    def fetch(self,run,parameter,lead):
        grib.require(self.fetches > 0 and self.remaining > 0, "ICON-EU upstream budget exhausted")
        self.fetches -= 1
        limit = min(MAX_FILE,self.remaining)
        url = field_url(run,parameter,lead)
        try:
            request = urllib.request.Request(url,headers={"User-Agent":"Ratspeak-Maritime/WS3-ICON"})
            with self.opener.open(request,timeout=30) as reply:
                length = reply.headers.get("Content-Length")
                if length is not None:
                    grib.require(0 < int(length) <= limit,"ICON-EU source file exceeds upstream budget")
                raw = reply.read(limit+1)
                self.remaining -= len(raw)
                grib.require(0 < len(raw) <= limit,"ICON-EU source file exceeds upstream budget")
                if length is not None:
                    grib.require(len(raw)==int(length),"Incomplete ICON-EU source file")
        except urllib.error.HTTPError as error:
            if error.code == 404:
                raise acquisition.SourceUnavailable("DWD run or forecast step unavailable") from error
            raise grib.AcquisitionRejected("source_unavailable") from error
        except urllib.error.URLError as error:
            raise grib.AcquisitionRejected("source_unavailable") from error
        grib.require(backend.count_frames(raw)==1,"Expected one DWD GRIB2 message")
        return raw

    def acquire(self,plan,max_bytes):
        # Scientific dependencies are local to this adapter; GFS needs neither.
        os.environ.setdefault("ECCODES_DEFINITION_PATH","/usr/share/eccodes/definitions")
        import numpy as np
        import eccodes as ec
        inputs = {}
        def get(param,lead):
            raw = self.fetch(plan.run,param,lead)
            inputs[f"{param}-{lead:03d}.grib2"] = acquisition.sha(raw)
            return raw
        coords = []
        for param,name,units in (("CLAT","tlat","Degree N"),("CLON","tlon","Degree E")):
            g = one(ec,get(param,0))
            try:
                grib.require(ec.codes_get(g,"shortName")==name and ec.codes_get(g,"units")==units,
                             "Unexpected ICON-EU coordinate field")
                check_times(ec,g,plan.run,plan.run)
                coords.append(values(ec,np,g))
            finally:
                ec.codes_release(g)
        lat,lon = coords
        ix,distance,ni,nj = mapping(lat,lon,plan.bounds,plan.resolution)
        output = io.BytesIO()
        # Last requested step first, fail before fetching the other valid times.
        for valid in (plan.times[-1],)+plan.times[:-1]:
            lead = int((valid-plan.run).total_seconds()//3600)
            for field in plan.fields:
                g = one(ec,get(PARAMS[field],lead))
                try:
                    grib.require(tuple(ec.codes_get(g,k) for k in ("shortName","typeOfLevel","level"))==field,
                                 "ICON-EU field mismatch")
                    check_times(ec,g,plan.run,valid)
                    if field in grib.STATISTICS:
                        grib.require(grib.matches_statistics(field, *(ec.codes_get(g,k) for k in
                            ("paramId","stepType","startStep","endStep","stepUnits")))
                            and grib.matches_units(field,ec.codes_get(g,"units")),
                            "ICON-EU source field statistics differ")
                    if field[0]=="CAPE_ML":
                        grib.require(ec.codes_get(g,"centre")=="edzw" and
                            tuple(ec.codes_get(g,k) for k in ("discipline","parameterCategory","parameterNumber"))==(0,7,6)
                            and ec.codes_get(g,"typeOfFirstFixedSurface",str)=="ML"
                            and ec.codes_get(g,"typeOfSecondFixedSurface",str)=="255",
                            "ICON-EU mean-layer CAPE identity differs")
                    # DWD U_10M/V_10M are zonal/meridional winds. The
                    # unstructured template need not define this flag; reject
                    # an explicitly grid-relative vector rather than rotating it.
                    if field[0] in ("10u","10v") and ec.codes_is_defined(g,"uvRelativeToGrid"):
                        grib.require(ec.codes_get(g,"uvRelativeToGrid")==0,
                                     "Grid-relative wind not supported")
                    picked = values(ec,np,g)[ix]
                    encode(ec,np,g,plan,ni,nj,picked)
                    raw = ec.codes_get_message(g)
                    grib.require_acquisition(output.tell()+len(raw)<=max_bytes,"file_limit")
                    output.write(raw)
                finally:
                    ec.codes_release(g)
        return acquisition.Acquired(output.getvalue(),{
            "method":"nearest-neighbour","source_grid":"unstructured_grid",
            "source_grid_uuid":GRID,"source_grid_points":COUNT,"output_grid":"regular_ll",
            "max_source_distance_km":round(distance,6),"source_sha256":inputs,
            "source_catalogue":BASE})


def one(ec,raw):
    g = ec.codes_new_from_message(raw)
    try:
        grib.require(ec.codes_get(g,"edition")==2 and ec.codes_get(g,"gridType")=="unstructured_grid"
                     and ec.codes_get(g,"uuidOfHGrid").lower()==GRID and ec.codes_get(g,"numberOfPoints")==COUNT,
                     "Unknown ICON-EU grid UUID or point count")
        return g
    except Exception:
        ec.codes_release(g)
        raise


def values(ec,np,g):
    v = np.asarray(ec.codes_get_values(g))
    grib.require(v.size==COUNT and np.isfinite(v).all() and
                 (not ec.codes_is_defined(g,"numberOfMissing") or ec.codes_get(g,"numberOfMissing")==0),
                 "Invalid or missing ICON-EU data")
    return v


def check_times(ec,g,run,valid):
    for date,time,expected in (("dataDate","dataTime",run),("validityDate","validityTime",valid)):
        grib.require(ec.codes_get(g,date)==int(expected.strftime("%Y%m%d")) and
                     ec.codes_get(g,time)==int(expected.strftime("%H%M")),"ICON-EU run or validity differs")


def mapping(lat,lon,bounds,res):
    import numpy as np
    from scipy.spatial import cKDTree
    grib.require(len(lat)==len(lon) and len(lat)>0 and np.isfinite(lat).all() and np.isfinite(lon).all()
                 and np.max(np.abs(lat))<=90 and np.max(np.abs(lon))<=360,"Invalid source coordinates")
    west,south,east,north = bounds
    ni,nj = round((east-west)/res)+1,round((north-south)/res)+1
    grib.require(ni>=2 and nj>=2 and ni*nj<=backend.MAX_GRID_VALUES,"Invalid ICON-EU remapping grid")
    def xyz(a,b):
        a,b = np.radians(a),np.radians(b)
        return np.stack((np.cos(a)*np.cos(b),np.cos(a)*np.sin(b),np.sin(a)),axis=-1)
    x,y = np.meshgrid(np.linspace(west,east,ni),np.linspace(south,north,nj))
    chord,ix = cKDTree(xyz(lat,lon)).query(xyz(y.ravel(),x.ravel()),k=1)
    distance = float(np.max(6371*2*np.arcsin(np.minimum(1,chord/2))))
    grib.require_acquisition(distance<=MAX_DISTANCE_KM,"unsupported_area")
    return ix,distance,ni,nj


def encode(ec,np,g,plan,ni,nj,picked):
    west,south,east,north = plan.bounds
    ec.codes_set(g,"gridType","regular_ll")
    for k,v in {"Ni":ni,"Nj":nj,"latitudeOfFirstGridPointInDegrees":south,
                "longitudeOfFirstGridPointInDegrees":west%360,"latitudeOfLastGridPointInDegrees":north,
                "longitudeOfLastGridPointInDegrees":east%360,"iDirectionIncrementInDegrees":plan.resolution,
                "jDirectionIncrementInDegrees":plan.resolution,"iScansNegatively":0,"jScansPositively":1,
                "jPointsAreConsecutive":0,"alternativeRowScanning":0,"uvRelativeToGrid":0,
                "bitmapPresent":0,"packingType":"grid_simple","bitsPerValue":24}.items():
        ec.codes_set(g,k,v)
    ec.codes_set_values(g,picked)
    grib.require(ec.codes_get(g,"numberOfPoints")==ni*nj and
                 np.allclose(ec.codes_get_values(g),picked,rtol=0,atol=.01),"ICON-EU output packing error")


class SystemIconBackend(acquisition.AcquisitionBackend):
    """Run the validated scientific adapter in Debian's system Python.

    The native provider retains request authentication, ledger and delivery.
    Only the explicit acquisition job is delegated, with exact request JSON.
    This avoids installing scientific packages into the existing RNS venv.
    """
    def __init__(self, cache):
        super().__init__(IconSource(),cache)

    def fulfil(self,request,output):
        request = backend.parse_request(json.dumps(request),grib.MAX_RESPONSE_BYTES)
        output = Path(output)
        grib.require(backend.FILENAME.fullmatch(output.name) and not output.exists(),
                     "New GRIB2 output path required")
        try:
            result = subprocess.run(
                [SYSTEM_PYTHON,str(Path(__file__).resolve()),"--worker",
                 "--cache",str(self.cache.directory.resolve()),"--output",str(output.resolve())],
                input=json.dumps(request),text=True,capture_output=True,timeout=WORKER_TIMEOUT,check=False)
        except subprocess.TimeoutExpired as exc:
            output.unlink(missing_ok=True)
            raise grib.AcquisitionRejected("source_unavailable") from exc
        if result.returncode != 0:
            output.unlink(missing_ok=True)
            # Do not echo arbitrary subprocess or upstream content to LXMF.
            if result.returncode == 2:
                try:
                    code=json.loads(result.stdout).get("code")
                    if code in grib.REJECTION_MESSAGES:
                        raise grib.AcquisitionRejected(code)
                except grib.AcquisitionRejected:
                    raise
                except (ValueError,AttributeError,TypeError):
                    pass
                raise ValueError("ICON-EU acquisition unavailable")
            raise RuntimeError("ICON-EU acquisition worker failed")
        try:
            envelope = json.loads(result.stdout)
            grib.require(isinstance(envelope,dict) and envelope.get("request_id")==request["request_id"],
                         "ICON-EU worker request correlation failed")
            return envelope  # provider independently verifies bytes and request
        except (ValueError,TypeError):
            output.unlink(missing_ok=True)
            raise


def worker(argv):
    parser = argparse.ArgumentParser(description="Internal ICON-EU worker")
    parser.add_argument("--cache",required=True,type=Path)
    parser.add_argument("--output",required=True,type=Path)
    args = parser.parse_args(argv)
    try:
        raw = sys.stdin.read(backend.MAX_REQUEST_BYTES+1)
        request = backend.parse_request(raw,grib.MAX_RESPONSE_BYTES)
        result = acquisition.AcquisitionBackend(IconSource(),acquisition.SubsetCache(args.cache)).fulfil(request,args.output)
    except grib.AcquisitionRejected as error:
        print(json.dumps({"code":error.code}))
        return 2
    except ValueError:
        print(json.dumps({"code":"forecast_unavailable"}))
        return 2
    print(json.dumps(result))
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache",required=True,type=Path)
    parser.add_argument("--output",required=True,type=Path)
    parser.add_argument("--bounds",nargs=4,required=True,type=float,metavar=("W","S","E","N"))
    parser.add_argument("--hours",type=int,default=1)
    parser.add_argument("--step",type=int,default=1)
    parser.add_argument("--parameters",nargs="+",choices=PARAMETERS,default=["wind","pressure"])
    parser.add_argument("--max-bytes",type=int,default=65536)
    args = parser.parse_args()
    sidecar = args.output.with_suffix(".json")
    if args.output.exists() or sidecar.exists():
        parser.error("Use a new output filename; existing files are not overwritten")
    request = {"type":"maritime.weather.request","version":1,"request_id":uuid.uuid4().hex,
               "weather":{"model":"ICON-EU","bounds":dict(zip(("west","south","east","north"),args.bounds)),
                  "parameters":args.parameters,"forecastHours":args.hours,"stepHours":args.step,
                  "resolutionDegrees":RES,"maxBytes":args.max_bytes,"format":"grib2"}}
    args.output.parent.mkdir(parents=True,exist_ok=True)
    worker = acquisition.AcquisitionBackend(IconSource(),acquisition.SubsetCache(args.cache))
    result = worker.fulfil(request,args.output)
    with sidecar.open("x") as stream:
        json.dump(result,stream,indent=2)
    print(json.dumps(result,indent=2))
    print("ICON-EU ON-DEMAND SUBSET: PASS")


if __name__=="__main__":
    if len(sys.argv)>1 and sys.argv[1]=="--worker":
        sys.exit(worker(sys.argv[2:]))
    main()

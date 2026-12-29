"""DWD GWAM/EWAM on-demand adapter, independent of transport."""
import argparse
from datetime import timedelta
import json
from pathlib import Path
import subprocess
import sys
import urllib.error

if __package__:
    from . import weather_wave_dwd as dwd, weather_acquisition as acquisition
    from . import weather_backend as backend, weather_grib as grib
    from .weather_parameters import DWD_WAVE_PRODUCTS
else:
    import weather_wave_dwd as dwd
    import weather_acquisition as acquisition
    import weather_backend as backend
    import weather_grib as grib
    from weather_parameters import DWD_WAVE_PRODUCTS

MODEL = "GWAM"
SOURCE = "DWD:GWAM"
RES = .25
PARAMETERS = tuple(DWD_WAVE_PRODUCTS)
FIELDS = {v[0]: k for k,v in dwd.PRODUCTS.items()} # product -> native URL field
NATIVE = {DWD_WAVE_PRODUCTS[p][0]: FIELDS[p] for p in PARAMETERS}
MAX_TIMES = 11
MAX_FETCHES = 64

class GwamSource:
    model = MODEL

    def capabilities(self):
        ew = self.model=="EWAM"
        model = self.model
        limit = dwd.MODELS[model][-1]
        step = dwd.MODELS[model][-2]
        return [{"model":model,"sourceId":"DWD:"+model,"parameters":list(PARAMETERS),
                 **({"gridResolutionDegrees":{"longitude":.1,"latitude":.05}} if ew else {"resolutionDegrees":RES}),"maxTimes":MAX_TIMES,
                 "maxForecastHour":limit,"hourlyThrough":limit if ew else 0,"stepHoursMultiple":step,
                 "maxFieldTimes":dwd.MAX_FILES,
                 "maxGridValues":dwd.MAX_GRID_VALUES,
                 "coverage":"aligned_nonwrapping_regional",
                 "coverageBounds":[-10.5,30,42,66] if ew else [-180,-85.25,179.75,89.25]}]

    def plans(self,request,now):
        w=request["weather"]
        model=self.model
        step,limit=dwd.MODELS[model][-2:]
        grid=(.1,.05) if model=="EWAM" else (RES,RES)
        self.fetches_left=MAX_FETCHES
        grib.require_acquisition(grib.requested_model(w) in (None,model),"unsupported_model")
        grib.require_acquisition(grib.grid_axes(w)==grid,"unsupported_grid")
        grib.require_acquisition(set(w["parameters"])<=set(PARAMETERS),"unsupported_parameters")
        bounds=tuple(float(w["bounds"][k]) for k in ("west","south","east","north"))
        try:
            x,y=dwd.selection(model,bounds)
        except ValueError as exc:
            raise grib.AcquisitionRejected("unsupported_area") from exc
        count=w["forecastHours"]//w["stepHours"]+1
        fields=tuple(sorted(DWD_WAVE_PRODUCTS[p][0] for p in w["parameters"]))
        grib.require_acquisition(w["stepHours"]%step==0 and count<=MAX_TIMES
            and count*len(fields)<=dwd.MAX_FILES,"unsupported_times")
        grib.require_acquisition(len(x)*len(y)*count*len(fields)<=dwd.MAX_GRID_VALUES,"unsupported_area")
        start=now.replace(minute=0,second=0,microsecond=0)
        if start<now:
            start+=timedelta(hours=1)
        start+=timedelta(hours=(-start.hour)%step)
        times=tuple(start+timedelta(hours=h) for h in range(0,w["forecastHours"]+1,w["stepHours"]))
        latest=now.replace(hour=now.hour//12*12,minute=0,second=0,microsecond=0)
        for i in range(2):
            run=latest-timedelta(hours=12*i)
            if now-run<=timedelta(hours=24) and times[-1]-run<=timedelta(hours=limit):
                yield acquisition.Plan("DWD:"+model,model,run,times,bounds,fields,grid if model=="EWAM" else RES)

    def acquire(self,plan,max_bytes):
        def loader(model,run,lead,field):
            if self.fetches_left<=0:
                raise acquisition.SourceUnavailable()
            self.fetches_left-=1
            try:
                return dwd.fetch(model,run,lead,field)
            except (urllib.error.URLError,TimeoutError,OSError) as exc:
                raise acquisition.SourceUnavailable() from exc
        leads=[int((t-plan.run).total_seconds()//3600) for t in plan.times]
        try:
            raw,meta=dwd.acquire(self.model,plan.run,leads,[NATIVE[f] for f in plan.fields],
                                  plan.bounds,max_bytes,loader)
        except acquisition.SourceUnavailable:
            raise
        except ValueError as exc:
            code="file_limit" if str(exc)=="Output exceeds file budget" else "validation_failed"
            raise grib.AcquisitionRejected(code) from exc
        return acquisition.Acquired(raw,{**meta["processing"],"source_inventory":meta["inventory"]})

class EwamSource(GwamSource):
    model = "EWAM"

class SystemGwamBackend(acquisition.AcquisitionBackend):
    """Use the host's scientific Python, not the RNS virtual environment."""
    def __init__(self,cache,model=MODEL):
        if model not in ("GWAM","EWAM"):
            raise ValueError("Unsupported DWD wave model")
        super().__init__(EwamSource() if model=="EWAM" else GwamSource(),cache)

    def fulfil(self,request,output):
        request=backend.parse_request(json.dumps(request),grib.MAX_RESPONSE_BYTES)
        output=Path(output)
        grib.require(backend.FILENAME.fullmatch(output.name) and not output.exists(),
                     "New GRIB2 output path required")
        try:
            result=subprocess.run(["/usr/bin/python3",str(Path(__file__).resolve()),
                "--model",self.source.model,"--cache",str(self.cache.directory.resolve()),"--output",str(output.resolve())],
                input=json.dumps(request),text=True,capture_output=True,timeout=600,check=False)
            reply=json.loads(result.stdout)
            if result.returncode==2 and isinstance(reply,dict) and reply.get("code") in grib.REJECTION_MESSAGES:
                raise grib.AcquisitionRejected(reply["code"])
            grib.require(result.returncode==0 and isinstance(reply,dict)
                 and reply.get("request_id")==request["request_id"],"DWD wave worker failed")
            return reply
        except subprocess.TimeoutExpired as exc:
            output.unlink(missing_ok=True)
            raise grib.AcquisitionRejected("source_unavailable") from exc
        except (ValueError,OSError,subprocess.SubprocessError):
            output.unlink(missing_ok=True)
            raise

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model",choices=("GWAM","EWAM"),default=MODEL)
    parser.add_argument("--cache",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    try:
        request=backend.parse_request(sys.stdin.read(backend.MAX_REQUEST_BYTES+1),grib.MAX_RESPONSE_BYTES)
        reply=acquisition.AcquisitionBackend(EwamSource() if args.model=="EWAM" else GwamSource(),acquisition.SubsetCache(args.cache)).fulfil(request,args.output)
    except grib.AcquisitionRejected as exc:
        print(json.dumps({"code":exc.code}))
        return 2
    except (ValueError,OSError,subprocess.SubprocessError):
        print(json.dumps({"code":"validation_failed"}))
        return 2
    print(json.dumps(reply))
    return 0

if __name__=="__main__":
    sys.exit(main())

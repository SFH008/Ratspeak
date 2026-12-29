"""MFWAM WCS GRIB1 -> verified standard GRIB2, without spatial interpolation.

Source codes validated against a same-run native Météo-France GRIB2 package.
Six local primary/secondary swell codes are intentionally not advertised.
The scientific worker is isolated from RNS and the desktop.
"""
import argparse
from datetime import timedelta
import json
import os
from pathlib import Path
import subprocess
import sys

if __package__:
    from . import weather_acquisition as acquisition, weather_backend as backend
    from . import weather_grib as grib, weather_meteofrance as mf
    from .weather_parameters import MFWAM_WAVE_PRODUCTS
else:
    import weather_acquisition as acquisition
    import weather_backend as backend
    import weather_grib as grib
    import weather_meteofrance as mf
    from weather_parameters import MFWAM_WAVE_PRODUCTS

MODELS = {
    "MFWAM-GLOB01": ("wavesmodels","MF-NWP-GLOBAL-MFWAM-01-GLOBE-WCS",.1,48,"METEO-FRANCE:MFWAM-GLOB01"),
    "MFWAM-FRANCE": ("wavesmodels","MF-NWP-HIGHRES-MFWAM-0025-FRANCE-WCS",.025,42,"METEO-FRANCE:MFWAM-FRANCE"),
}
BOUNDS = {"MFWAM-GLOB01":(-180,-90,179.9,90),"MFWAM-FRANCE":(-8,38,12,53)}
SUBCENTRE = {"MFWAM-GLOB01":10,"MFWAM-FRANCE":30}
# Product -> exact WCS name, GRIB1 parameter number (lfpw table 2).
SOURCE_FIELDS = {
    "wave_height_significant":("SIGNIFICANT_HEIGHT_OF_COMBINED_WIND_WAVES_AND_SWELL",100),
    "wave_mean_period":("MEAN_PERIOD_OF_COMBINED_WIND_WAVES_AND_SWELL",201),
    "wave_mean_direction":("DIRECTION_OF_COMBINED_WIND_WAVES_AND_SWELL",200),
    "wave_peak_period":("PEAK_WAVE_PERIOD",204),
    "wind_wave_height":("SIGNIFICANT_HEIGHT_OF_WIND_WAVES",102),
    "wind_wave_mean_period":("MEAN_PERIOD_OF_WIND_WAVES",103),
    "wind_wave_direction":("DIRECTION_OF_WIND_WAVES",101),
    "swell_total_height":("SIGNIFICANT_HEIGHT_OF_SWELL_WAVES",105),
    "swell_total_mean_period":("MEAN_PERIOD_OF_SWELL_WAVES",106),
    "swell_total_direction":("DIRECTION_OF_SWELL_WAVES",104),
}
PARAMETERS = tuple(SOURCE_FIELDS)
PRODUCT_BY_FIELD = {MFWAM_WAVE_PRODUCTS[p][0]:p for p in PARAMETERS}
COVERAGES = {field:(SOURCE_FIELDS[p][0]+"__WATER_SURFACE",None) for field,p in PRODUCT_BY_FIELD.items()}
MAX_TIMES = 9
MAX_FIELD_TIMES = 32
MAX_RUNS = 2
MAX_SOURCE_BYTES = 16*1024*1024
MAX_FETCHES = 1+MAX_RUNS*MAX_FIELD_TIMES

def source_frame(raw):
    return (len(raw)>=12 and raw[:4]==b"GRIB" and raw[7]==1
            and int.from_bytes(raw[4:7],"big")==len(raw) and raw[-4:]==b"7777")

def require(condition):
    grib.require_acquisition(condition,"validation_failed")

def stamp(ec,gid,when,valid=False):
    key = "validity" if valid else "data"
    return (ec.codes_get_long(gid,key+"Date")==int(when.strftime("%Y%m%d"))
            and ec.codes_get_long(gid,key+"Time")==int(when.strftime("%H%M")))

def convert(raw,plan,field,valid):
    """Check original identity, values, geometry and decoded output before return."""
    os.environ.setdefault("ECCODES_DEFINITION_PATH","/usr/share/eccodes/definitions")
    import eccodes as ec
    import numpy as np
    require(source_frame(raw))
    src = ec.codes_new_from_message(raw)
    dst = decoded = None
    get = ec.codes_get
    integer = ec.codes_get_long
    try:
        product = PRODUCT_BY_FIELD[field]
        _,pid,code,unit = MFWAM_WAVE_PRODUCTS[product]
        require(get(src,"edition")==1 and get(src,"centre")=="lfpw"
            and integer(src,"subCentre")==SUBCENTRE[plan.model]
            and integer(src,"table2Version")==2
            and integer(src,"indicatorOfParameter")==SOURCE_FIELDS[product][1]
            and get(src,"typeOfLevel")=="meanSea" and integer(src,"level")==0
            and get(src,"stepType")=="instant" and stamp(ec,src,plan.run)
            and stamp(ec,src,valid,True) and get(src,"gridType")=="regular_ll")
        west,south,east,north = plan.bounds
        res = plan.resolution
        ni,nj = round((east-west)/res)+1,round((north-south)/res)+1
        require(integer(src,"Ni")==ni and integer(src,"Nj")==nj
            and integer(src,"numberOfPoints")==ni*nj
            and abs(float(get(src,"iDirectionIncrementInDegrees"))-res)<1e-8
            and abs(float(get(src,"jDirectionIncrementInDegrees"))-res)<1e-8)
        # Verify all expected geographic points exactly once, regardless of scanning order.
        def coords(gid):
            lat = np.asarray(ec.codes_get_array(gid,"latitudes"))
            lon = (np.asarray(ec.codes_get_array(gid,"longitudes"))+180)%360-180
            x = np.rint((lon-west)/res).astype(np.int64)
            y = np.rint((lat-south)/res).astype(np.int64)
            require(lat.size==ni*nj and lon.size==ni*nj
                and np.all((x>=0)&(x<ni)&(y>=0)&(y<nj))
                and np.allclose(lon,west+x*res,rtol=0,atol=1e-7)
                and np.allclose(lat,south+y*res,rtol=0,atol=1e-7))
            return x+y*ni
        order = coords(src)
        require(np.array_equal(np.sort(order),np.arange(ni*nj)))
        values = np.asarray(ec.codes_get_values(src),dtype=np.float64)
        bitmap = integer(src,"bitmapPresent")
        require(bitmap in (0,1))
        bits = np.asarray(ec.codes_get_array(src,"bitmap")) if bitmap else np.ones(ni*nj,dtype=int)
        require(np.isin(bits,[0,1]).all())
        mask = bits==0
        require(values.size==mask.size==ni*nj
            and int(mask.sum())==integer(src,"numberOfMissing"))
        good = values[~mask]
        require(np.all(np.isfinite(good)) and np.all(good>=0)
            and (unit!="Degree true" or np.all(good<=360.01))
            and np.all(good!=9999))
        # Standard GRIB2 codes only. Use reference table version 32, no local table.
        # Canonical row-major scanning: north to south, west to east. Reorder only.
        canonical = np.empty(ni*nj,dtype=np.float64)
        canonical[(nj-1-order//ni)*ni+order%ni] = np.where(mask,9999,values)
        dst = ec.codes_grib_new_from_samples("regular_ll_sfc_grib2")
        lead = int((valid-plan.run).total_seconds()//3600)
        require(0<=lead and plan.run+timedelta(hours=lead)==valid)
        settings = {
            "centre":"lfpw","subCentre":SUBCENTRE[plan.model],"tablesVersion":32,
            "localTablesVersion":0,"discipline":code[0],"parameterCategory":code[1],
            "parameterNumber":code[2],"typeOfLevel":"meanSea","level":0,
            "dataDate":int(plan.run.strftime("%Y%m%d")),"dataTime":int(plan.run.strftime("%H%M")),
            "stepUnits":1,"forecastTime":lead,"Ni":ni,"Nj":nj,
            "latitudeOfFirstGridPointInDegrees":north,"longitudeOfFirstGridPointInDegrees":west%360,
            "latitudeOfLastGridPointInDegrees":south,"longitudeOfLastGridPointInDegrees":east%360,
            "iDirectionIncrementInDegrees":res,"jDirectionIncrementInDegrees":res,
            "scanningMode":0,"packingType":"grid_simple","bitsPerValue":24,
            "missingValue":9999,"bitmapPresent":1,
        }
        for k,v in settings.items():
            ec.codes_set(dst,k,v)
        ec.codes_set_values(dst,canonical)
        converted = ec.codes_get_message(dst)
        require(backend.count_frames(converted)==1)
        decoded = ec.codes_new_from_message(converted)
        require(get(decoded,"shortName")==field[0] and integer(decoded,"paramId")==pid
            and get(decoded,"typeOfLevel")==field[1] and integer(decoded,"level")==field[2]
            and get(decoded,"units")==unit and get(decoded,"stepType")=="instant"
            and stamp(ec,decoded,plan.run) and stamp(ec,decoded,valid,True)
            and integer(decoded,"bitmapPresent")==1)
        outorder = coords(decoded)
        require(np.array_equal(outorder.reshape(nj,ni),np.arange(ni*nj).reshape(nj,ni)[::-1]))
        outbits = np.asarray(ec.codes_get_array(decoded,"bitmap"))
        require(np.isin(outbits,[0,1]).all())
        outmask = outbits==0
        outvalues = np.asarray(ec.codes_get_values(decoded))
        require(np.array_equal(outmask,canonical==9999))
        # Bound additional quantization by the decoded source precision (and
        # an absolute ceiling); reject, never silently approximate.
        source_error=abs(float(get(src,"packingError")))
        require(np.isfinite(source_error))
        tolerance = min(1e-4,max(1e-7,source_error))
        differences = np.abs(outvalues[~outmask]-canonical[~outmask])
        error = float(differences.max()) if differences.size else 0.0
        require(np.isfinite(error) and error<=tolerance)
        return converted,error
    finally:
        for gid in (decoded,dst,src):
            if gid is not None:
                ec.codes_release(gid)


class MfwamSource(mf.MeteoFranceSource):
    models = MODELS
    def capabilities(self):
        _,_,res,horizon,source=MODELS[self.model]
        return [{"model":self.model,"sourceId":source,"parameters":list(PARAMETERS),
            "resolutionDegrees":res,"maxTimes":MAX_TIMES,"maxForecastHour":horizon,
            "hourlyThrough":horizon,"maxFieldTimes":MAX_FIELD_TIMES,
            "maxGridValues":backend.MAX_GRID_VALUES,"coverage":"aligned_nonwrapping_regional",
            "coverageBounds":list(BOUNDS[self.model])}]

    def plans(self,request,now):
        self.fetches_left=MAX_FETCHES
        w=request["weather"]
        _,_,res,horizon,source=MODELS[self.model]
        grib.require_acquisition(grib.requested_model(w)==self.model,"unsupported_model")
        grib.require_acquisition(w.get("resolutionDegrees")==res,"unsupported_grid")
        grib.require_acquisition(set(w["parameters"])<=set(PARAMETERS),"unsupported_parameters")
        box=tuple(float(w["bounds"][k]) for k in ("west","south","east","north"))
        west,south,east,north=box
        w0,s0,e0,n0=BOUNDS[self.model]
        grib.require_acquisition(w0<=west<east<=e0 and s0<=south<north<=n0
            and east-west<180 and all(mf.aligned(v,res) for v in box),"unsupported_area")
        count=w["forecastHours"]//w["stepHours"]+1
        fields=tuple(sorted(MFWAM_WAVE_PRODUCTS[p][0] for p in w["parameters"]))
        grib.require_acquisition(count<=MAX_TIMES and count*len(fields)<=MAX_FIELD_TIMES,"unsupported_times")
        grib.require_acquisition((round((east-west)/res)+1)*(round((north-south)/res)+1)
            *count*len(fields)<=backend.MAX_GRID_VALUES,"unsupported_area")
        start=now.replace(minute=0,second=0,microsecond=0)
        if start<now:
            start+=timedelta(hours=1)
        times=tuple(start+timedelta(hours=h) for h in range(0,w["forecastHours"]+1,w["stepHours"]))
        raw=self.fetch(mf.endpoint(self.model,"GetCapabilities",models=MODELS),
                       mf.MAX_CATALOGUE_BYTES,catalogue=True)
        for run in [r for r in mf.common_runs(raw,fields,now,COVERAGES)
                    if times[0]-r>=timedelta(hours=1) and times[-1]-r<=timedelta(hours=horizon)][:MAX_RUNS]:
            yield acquisition.Plan(source,self.model,run,times,box,fields,res)

    def acquire(self,plan,max_bytes):
        pieces={}; hashes={}; upstream=MAX_SOURCE_BYTES; remaining=max_bytes; max_error=0.
        for valid in (plan.times[-1],)+plan.times[:-1]:
            for field in plan.fields:
                grib.require_acquisition(upstream>0,"source_unavailable")
                raw=self.fetch(mf.coverage_url(plan,field,valid,MODELS,COVERAGES),upstream)
                upstream-=len(raw)
                try:
                    output,error=convert(raw,plan,field,valid)
                except grib.AcquisitionRejected:
                    raise
                except Exception:
                    raise grib.AcquisitionRejected("validation_failed") from None
                grib.require_acquisition(len(output)<=remaining,"file_limit")
                remaining-=len(output)
                pieces[valid,field]=output
                hashes[PRODUCT_BY_FIELD[field]+"/"+grib.iso(valid)]=acquisition.sha(raw)
                max_error=max(max_error,error)
        return acquisition.Acquired(b"".join(pieces[t,f] for t in plan.times for f in plan.fields),
            {"method":"wcs_grib1_to_grib2","source_edition":1,"output_edition":2,
             "mapping_version":1,"interpolation":False,"missing_values":"preserved",
             "max_conversion_absolute_difference":max_error,"source_sha256":hashes,
             "source_catalogue":mf.endpoint(self.model,"GetCapabilities",models=MODELS)})


class SystemMfwamBackend(acquisition.AcquisitionBackend):
    def __init__(self,cache,model,key_file):
        super().__init__(MfwamSource(model,key_file),cache)

    def fulfil(self,request,output):
        request=backend.parse_request(json.dumps(request),grib.MAX_RESPONSE_BYTES)
        output=Path(output)
        grib.require(backend.FILENAME.fullmatch(output.name) and not output.exists(),"New GRIB2 output path required")
        try:
            result=subprocess.run(["/usr/bin/python3",str(Path(__file__).resolve()),
                "--model",self.source.model,"--key-file",str(self.source.key_file),
                "--cache",str(self.cache.directory.resolve()),"--output",str(output.resolve())],
                input=json.dumps(request),text=True,capture_output=True,timeout=600,check=False)
            reply=json.loads(result.stdout)
            if result.returncode==2 and isinstance(reply,dict) and reply.get("code") in grib.REJECTION_MESSAGES:
                raise grib.AcquisitionRejected(reply["code"])
            grib.require(result.returncode==0 and isinstance(reply,dict)
                 and reply.get("request_id")==request["request_id"],"MFWAM worker failed")
            return reply
        except subprocess.TimeoutExpired:
            output.unlink(missing_ok=True)
            raise grib.AcquisitionRejected("source_unavailable") from None
        except (ValueError,OSError,subprocess.SubprocessError):
            output.unlink(missing_ok=True)
            raise

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model",choices=MODELS,required=True)
    parser.add_argument("--key-file",type=Path,required=True)
    parser.add_argument("--cache",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    try:
        request=backend.parse_request(sys.stdin.read(backend.MAX_REQUEST_BYTES+1),grib.MAX_RESPONSE_BYTES)
        reply=acquisition.AcquisitionBackend(MfwamSource(args.model,args.key_file),
            acquisition.SubsetCache(args.cache)).fulfil(request,args.output)
    except grib.AcquisitionRejected as error:
        print(json.dumps({"code":error.code})); return 2
    except (ValueError,OSError,subprocess.SubprocessError):
        print(json.dumps({"code":"validation_failed"})); return 2
    print(json.dumps(reply)); return 0

if __name__=="__main__":
    sys.exit(main())

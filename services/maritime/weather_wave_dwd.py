"""Portable DWD GWAM/EWAM native-grid subset acquisition.

No messenger, Core, LXMF or Signal K dependencies. This source gate returns
an explicit two-axis grid, not a version-1 maritime response manifest.
"""
import argparse
import bz2
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import urllib.error
import urllib.request

BASE = "https://opendata.dwd.de/weather/maritime/wave_models"
# Ni, Nj, north, west in signed degrees, south, east, dx, dy, lead step, max lead.
MODELS = {
    "GWAM": (1440,699,89.25,0,-85.25,359.75,.25,.25,3,174),
    "EWAM": (526,721,66,-10.5,30,42,.1,.05,1,78),
}
# Field ID, ecCodes name/paramId, GRIB2 discipline/category/number, native unit.
# The DWD TM10 is energy period, not the NOAA primary mean period.
PRODUCTS = {
    "swh": ("wave_height_significant","swh",140229,3,"m"),
    "tm10": ("wave_energy_period","mwp",140232,15,"s"),
    "mwd": ("wave_mean_direction","mwd",140230,14,"Degree true"),
    "shww": ("wind_wave_height","shww",140234,5,"m"),
    "mpww": ("wind_wave_mean_period","mpww",140236,6,"s"),
    "ppww": ("wind_wave_peak_period","pp1dw",140135,35,"s"),
    "mdww": ("wind_wave_direction","wvdir",260232,4,"Degree true"),
    "shts": ("swell_total_height","shts",140237,8,"m"),
    "mpts": ("swell_total_mean_period","mpts",140239,9,"s"),
    "ppts": ("swell_total_peak_period","pp1ds",140136,36,"s"),
    "mdts": ("swell_total_direction","swdir",3104,7,"Degree true"),
}
MAX_FILE = 4*1024*1024
MAX_DECODED = 16*1024*1024
MAX_FILES = 32
MAX_GRID_VALUES = 2_000_000

def require(condition, message):
    if not condition:
        raise ValueError(message)

def digest(raw):
    return hashlib.sha256(raw).hexdigest()

def close(a,b):
    return math.isclose(a,b,abs_tol=1e-6,rel_tol=0)

def index(value, origin, increment):
    n = round((value-origin)/increment)
    require(close(origin+n*increment,value), "Bounds not aligned to native grid")
    return n

def selection(model, bounds):
    ni,nj,n0,w0,s0,e0,dx,dy,_,_ = MODELS[model]
    west,south,east,north = bounds
    require(all(math.isfinite(x) for x in bounds) and -180<=west<east<180
            and s0<=south<north<=n0 and east-west<180, "Unsupported coverage")
    a,b=index(west,w0,dx),index(east,w0,dx)
    y0,y1=index(north,n0,-dy),index(south,n0,-dy)
    require(0<=y0<y1<nj and b>a, "Invalid native subset")
    if model=="EWAM":
        require(0<=a<b<ni, "Outside EWAM coverage")
    return tuple(i%ni for i in range(a,b+1)), tuple(range(y0,y1+1))

def validate_plan(model,run,leads,fields,bounds):
    require(model in MODELS and run.hour in (0,12) and run.minute==0
            and run.second==0 and run.tzinfo is not None, "Invalid source run")
    step,limit=MODELS[model][-2:]
    require(leads and len(set(leads))==len(leads)
            and all(type(h) is int and 0<=h<=limit and h%step==0 for h in leads),
            "Unsupported forecast leads")
    require(fields and len(set(fields))==len(fields) and set(fields)<=PRODUCTS.keys()
            and len(fields)*len(leads)<=MAX_FILES, "Unsupported field count")
    x,y=selection(model,bounds)
    require(len(x)*len(y)*len(fields)*len(leads)<=MAX_GRID_VALUES,"Subset exceeds grid budget")
    return x,y

def field_url(model,run,lead,field):
    require(model in MODELS and field in PRODUCTS and type(lead) is int
            and 0<=lead<=MODELS[model][-1] and lead%MODELS[model][-2]==0,
            "Invalid source selection")
    return f"{BASE}/{model.lower()}/grib/{run:%H}/{field}/{model}_{field.upper()}_{run:%Y%m%d%H}_{lead:03d}.grib2.bz2"

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None

def fetch(model,run,lead,field):
    opener=urllib.request.build_opener(NoRedirect())
    req=urllib.request.Request(field_url(model,run,lead,field),
                              headers={"User-Agent":"OMCN-Weather/WS3-DWD-Wave"})
    with opener.open(req,timeout=45) as response:
        packed=response.read(MAX_FILE+1)
    require(0<len(packed)<=MAX_FILE,"Source exceeds download limit")
    decoder=bz2.BZ2Decompressor()
    raw=decoder.decompress(packed,max_length=MAX_DECODED+1)
    require(decoder.eof and not decoder.unused_data and 0<len(raw)<=MAX_DECODED,
            "Invalid bounded bzip2 stream")
    return raw

def frame(raw):
    require(len(raw)>=20 and raw[:4]==b"GRIB" and raw[7]==2
            and int.from_bytes(raw[8:16],"big")==len(raw)
            and raw[-4:]==b"7777", "Expected one complete GRIB2 message")

def crop(raw,model,run,lead,field,bounds,x,y):
    # Imports are local so plan/catalogue tests need no scientific packages.
    os.environ.setdefault("ECCODES_DEFINITION_PATH","/usr/share/eccodes/definitions")
    import numpy as np
    import eccodes as ec
    frame(raw)
    g=ec.codes_new_from_message(raw)
    out=None
    try:
        ni,nj,n0,w0,s0,e0,dx,dy,_,_=MODELS[model]
        _,short,param,number,unit=PRODUCTS[field]
        get=lambda k:ec.codes_get(g,k)
        valid=run+timedelta(hours=lead)
        require(all(get(k)==v for k,v in {
            "edition":2,"gridType":"regular_ll","Ni":ni,"Nj":nj,
            "iScansNegatively":0,"jScansPositively":0,"jPointsAreConsecutive":0,
            "alternativeRowScanning":0,"shortName":short,"paramId":param,
            "discipline":10,"parameterCategory":0,"parameterNumber":number,
            "typeOfLevel":"meanSea","level":0,"units":unit,"stepType":"instant",
            "dataDate":int(run.strftime("%Y%m%d")),"dataTime":int(run.strftime("%H%M")),
            "validityDate":int(valid.strftime("%Y%m%d")),"validityTime":int(valid.strftime("%H%M")),
            "bitmapPresent":1,"numberOfPoints":ni*nj}.items()),"Unexpected source field, scan or time")
        for key,value in {
            "latitudeOfFirstGridPointInDegrees":n0,"longitudeOfFirstGridPointInDegrees":w0%360,
            "latitudeOfLastGridPointInDegrees":s0,"longitudeOfLastGridPointInDegrees":e0%360,
            "iDirectionIncrementInDegrees":dx,"jDirectionIncrementInDegrees":dy}.items():
            require(close(get(key),value),"Unexpected source geometry: "+key)
        vals=np.asarray(ec.codes_get_values(g)).reshape(nj,ni)
        bitmap=np.asarray(ec.codes_get_array(g,"bitmap")).reshape(nj,ni)
        require(np.isin(bitmap,[0,1]).all() and int(np.count_nonzero(bitmap==0))==get("numberOfMissing"),
                "Invalid source bitmap")
        chosen=vals[np.ix_(y,x)]
        mask=bitmap[np.ix_(y,x)].astype(bool)
        # Repack only the crop, without interpolation or replacing missing cells.
        require(np.isfinite(chosen[mask]).all() and (chosen[mask]>=0).all(),"Invalid physical values")
        if unit=="Degree true":
            # The verified native EWAM MWD can exceed 360 by ~0.002 degrees
            # because of packing. Preserve this small source quantisation error.
            require((chosen[mask]<=360.01).all(),"Invalid direction values")
        missing=9999.0
        packed=np.where(mask,chosen,missing).ravel()
        west,south,east,north=bounds
        for key,value in {
            "Ni":len(x),"Nj":len(y),
            "latitudeOfFirstGridPointInDegrees":north,"longitudeOfFirstGridPointInDegrees":west%360,
            "latitudeOfLastGridPointInDegrees":south,"longitudeOfLastGridPointInDegrees":east%360,
            "iDirectionIncrementInDegrees":dx,"jDirectionIncrementInDegrees":dy,
            "packingType":"grid_simple","bitsPerValue":24,"missingValue":missing,
            "bitmapPresent":1}.items():
            ec.codes_set(g,key,value)
        ec.codes_set_values(g,packed)
        result=ec.codes_get_message(g)
        frame(result)
        # Re-decode the actual serialised bytes and compare every selected cell.
        out=ec.codes_new_from_message(result)
        check=lambda k:ec.codes_get(out,k)
        require(check("Ni")==len(x) and check("Nj")==len(y)
                and check("numberOfPoints")==len(x)*len(y)
                and check("numberOfMissing")==int((~mask).sum())
                and check("bitmapPresent")==1,"Output geometry or bitmap differs")
        for key,value in {"latitudeOfFirstGridPointInDegrees":north,
                          "longitudeOfFirstGridPointInDegrees":west%360,
                          "latitudeOfLastGridPointInDegrees":south,
                          "longitudeOfLastGridPointInDegrees":east%360,
                          "iDirectionIncrementInDegrees":dx,
                          "jDirectionIncrementInDegrees":dy}.items():
            require(close(check(key),value),"Output grid mismatch: "+key)
        re_mask=np.asarray(ec.codes_get_array(out,"bitmap")).reshape(mask.shape).astype(bool)
        require(np.array_equal(re_mask,mask),"Output missing-value mask changed")
        re_vals=np.asarray(ec.codes_get_values(out)).reshape(mask.shape)
        require(np.allclose(re_vals[mask],chosen[mask],rtol=0,atol=.0002),
                "Output packing changed source values")
        for key,value in {"shortName":short,"paramId":param,"typeOfLevel":"meanSea","level":0,
                          "dataDate":int(run.strftime("%Y%m%d")),"dataTime":int(run.strftime("%H%M")),
                          "validityDate":int(valid.strftime("%Y%m%d")),"validityTime":int(valid.strftime("%H%M"))}.items():
            require(check(key)==value,"Output field or time changed")
        return result,int((~mask).sum())
    finally:
        if out is not None:
            ec.codes_release(out)
        ec.codes_release(g)

def acquire(model,run,leads,fields,bounds,max_bytes,loader=fetch):
    x,y=validate_plan(model,run,leads,fields,bounds)
    require(type(max_bytes) is int and 0<max_bytes<=16*1024*1024,"Invalid output budget")
    parts=[]
    inventory=[]
    total=0
    for lead in sorted(leads):
        for field in fields:
            raw=loader(model,run,lead,field)
            require(0<len(raw)<=MAX_DECODED,"Source exceeds decoded budget")
            subset,missing=crop(raw,model,run,lead,field,bounds,x,y)
            total+=len(subset)
            require(total<=max_bytes,"Output exceeds file budget")
            parts.append(subset)
            inventory.append({"product":PRODUCTS[field][0],"field":PRODUCTS[field][1],
                  "leadHours":lead,"missing":missing,"sourceSha256":digest(raw)})
    result=b"".join(parts)
    dx,dy=MODELS[model][6:8]
    manifest={"type":"maritime.weather.source_subset","version":1,"model":model,
        "source_id":"DWD:"+model,"run":run.isoformat(),"bounds":list(bounds),
        "grid":{"Ni":len(x),"Nj":len(y),"longitudeDegrees":dx,"latitudeDegrees":dy},
        "forecast_times":[(run+timedelta(hours=h)).isoformat() for h in sorted(leads)],
        "inventory":inventory,"message_count":len(parts),"size":len(result),"sha256":digest(result),
        "processing":{"method":"native_grid_crop","missing_values":"preserved","interpolation":False}}
    return result,manifest

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--model",required=True,choices=MODELS)
    p.add_argument("--run",required=True,help="UTC YYYYMMDDHH")
    p.add_argument("--leads",nargs="+",type=int,required=True)
    p.add_argument("--bounds",nargs=4,type=float,required=True,metavar=("W","S","E","N"))
    p.add_argument("--fields",nargs="+",choices=PRODUCTS,default=list(PRODUCTS))
    p.add_argument("--max-bytes",type=int,default=65536)
    p.add_argument("--output",type=Path,required=True)
    p.add_argument("--fixture-dir",type=Path,help="Existing lead-003 source fixtures only")
    args=p.parse_args()
    sidecar=args.output.with_suffix(".json")
    require(not args.output.exists() and not sidecar.exists(),"Use new output filenames")
    run=datetime.strptime(args.run,"%Y%m%d%H").replace(tzinfo=timezone.utc)
    loader=fetch
    if args.fixture_dir:
        require(args.leads==[3],"Fixture mode requires lead 003 only")
        def loader(model,run,lead,field):
            with (args.fixture_dir/f"{model.lower()}-{field}.grib2").open("rb") as f:
                return f.read(MAX_DECODED+1)
    raw,meta=acquire(args.model,run,args.leads,args.fields,args.bounds,args.max_bytes,loader)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    with args.output.open("xb") as f:
        f.write(raw)
    with sidecar.open("x") as f:
        json.dump(meta,f,indent=2)
    print(json.dumps({k:v for k,v in meta.items() if k!="inventory"},indent=2))
    print("DWD NATIVE SUBSET: PASS")
if __name__=="__main__":
    main()

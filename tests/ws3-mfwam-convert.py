"""One offline conversion acceptance gate on previously acquired MFWAM fixtures."""
import argparse
from datetime import datetime, timezone
from pathlib import Path
import sys
import tempfile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from services.maritime import weather_mfwam as m, weather_acquisition as a, weather_grib as g
import eccodes as ec

parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument("fixture_directory",type=Path)
args=parser.parse_args()
out=Path(tempfile.mkdtemp(prefix="mfwam-converted-",dir=args.fixture_directory))
run=datetime(2026,12,29,12,tzinfo=timezone.utc)
valid=datetime(2026,12,29,18,tzinfo=timezone.utc)
bounds=(-5,46,-4.5,46.5)
by_code={v[1]:field for field,p in m.PRODUCT_BY_FIELD.items() for v in [m.SOURCE_FIELDS[p]]}
for model in m.MODELS:
    raw=(args.fixture_directory/(model.lower()+".grib2")).read_bytes()
    pieces={};pos=0;maximum=0.
    while pos<len(raw):
        n=int.from_bytes(raw[pos+4:pos+7],"big")
        frame=raw[pos:pos+n]
        if not m.source_frame(frame):
            raise ValueError("Invalid input frame")
        pos+=n
        gid=ec.codes_new_from_message(frame)
        try:
            field=by_code.get(ec.codes_get_long(gid,"indicatorOfParameter"))
        finally: ec.codes_release(gid)
        if field is None: continue # local swell fields intentionally deferred
        if field in pieces: raise ValueError("Duplicate input field")
        plan=a.Plan(m.MODELS[model][-1],model,run,(valid,),bounds,(field,),m.MODELS[model][2])
        pieces[field],error=m.convert(frame,plan,field,valid)
        print(model,field[0],"conversion absolute difference",error)
        maximum=max(maximum,error)
    expected=set(m.PRODUCT_BY_FIELD)
    if model=="MFWAM-GLOB01": expected.remove(("mpts","meanSea",0))
    if set(pieces)!=expected:
        raise ValueError("Unexpected fixture inventory")
    path=out/(model.lower()+".grib2")
    path.write_bytes(b"".join(pieces[f] for f in sorted(pieces)))
    count=g.validate_grib(path,{"fields":sorted(pieces),"times":[valid],"box":bounds,
        "run":g.iso(run),"resolution":m.MODELS[model][2]})
    assert count==len(expected)
    print(model,"CONVERSION PASS",count,"messages",path.stat().st_size,"bytes; max difference",maximum)
print("OUTPUT:",out)

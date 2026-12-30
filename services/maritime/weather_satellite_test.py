"""WS3-16D synthetic-only imagery protocol. No upstream network access."""
import argparse
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import re
import struct
import subprocess
import sys

REQUEST = "maritime.satellite.request"
RESPONSE = "maritime.satellite.response"
ERROR = "maritime.satellite.error"
PRODUCT = "synthetic-europe"
SOURCE = "OMCN:synthetic"
PROFILES = {"compact": (325,175,96*1024), "standard": (650,350,320*1024),
            "detailed": (1300,700,1024*1024)}
BOUNDS = [-30,30,35,65]
MESSAGES = {
    "invalid_request": "Invalid synthetic image request or byte budget.",
    "imagery_disabled": "Synthetic imagery test service is disabled.",
    "imagery_too_large": "Image exceeds requested byte budget; choose a different profile explicitly.",
    "imagery_invalid": "Generated image failed integrity validation.",
    "imagery_processing_failed": "Synthetic image processing failed.",
}


class ImageryError(ValueError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def parse_request(obj, limit):
    if (not isinstance(obj,dict) or set(obj) != {"type","version","request_id","imagery"}
            or obj["type"] != REQUEST or type(obj["version"]) is not int or obj["version"] != 1
            or not isinstance(obj["request_id"],str) or not re.fullmatch(r"[a-f0-9]{32}",obj["request_id"])):
        raise ImageryError("invalid_request")
    c = obj["imagery"]
    if (not isinstance(c,dict) or set(c) != {"product","profile","maxBytes"}
            or c["product"] != PRODUCT or not isinstance(c["profile"],str) or c["profile"] not in PROFILES
            or type(c["maxBytes"]) is not int or not 1 <= c["maxBytes"] <= min(limit,PROFILES[c["profile"]][2])):
        raise ImageryError("invalid_request")
    return c


def capability(limit):
    return {"type":"weather","product":"satellite.test.image","inventory":"synthetic_only",
            "sourceId":SOURCE,"synthetic":True,"products":[PRODUCT],
            "profiles":[{"id":k,"width":w,"height":h,"maxBytes":min(limit,b)}
                        for k,(w,h,b) in PROFILES.items()],
            "representations":["lossless_webp"],"bounds":BOUNDS.copy(),"crs":"EPSG:4326"}


def error(rid, code):
    return {"type":ERROR,"version":1,"request_id":rid,"code":code,"message":MESSAGES[code]}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def manifest(req, data, generated_at):
    c = req["imagery"]
    w,h,_ = PROFILES[c["profile"]]
    return {"type":RESPONSE,"version":1,"request_id":req["request_id"],
            "product":PRODUCT,"source_id":SOURCE,"synthetic":True,"profile":c["profile"],
            "generated_at":generated_at,"time_evidence":"generated_not_observed",
            "crs":"EPSG:4326","bounds":BOUNDS.copy(),"width":w,"height":h,
            "representation":"lossless_webp","media_type":"image/webp",
            "size":len(data),"sha256":digest(data),"filename":PRODUCT+".webp",
            "processing":"synthetic_lossless_pixel_verified"}


def verify(req, data, m, limit):
    c = parse_request(req,limit)
    if not isinstance(data,bytes) or not 0 < len(data) <= c["maxBytes"]:
        raise ImageryError("imagery_invalid")
    if not isinstance(m,dict) or not isinstance(m.get("generated_at"),str):
        raise ImageryError("imagery_invalid")
    try:
        dt=datetime.strptime(m["generated_at"],"%Y-%m-%dT%H:%M:%SZ")
        if dt.strftime("%Y-%m-%dT%H:%M:%SZ") != m["generated_at"]:
            raise ValueError()
    except ValueError as exc:
        raise ImageryError("imagery_invalid") from exc
    if (m.get("synthetic") is not True or any(type(m.get(k)) is not int for k in ("version","size","width","height"))
            or m != manifest(req,data,m["generated_at"])):
        raise ImageryError("imagery_invalid")
    # Require exactly one simple, lossless WebP image (no animation or metadata).
    if len(data)<26 or data[:4]!=b"RIFF" or data[8:16]!=b"WEBPVP8L":
        raise ImageryError("imagery_invalid")
    riff,n=struct.unpack_from("<I",data,4)[0],struct.unpack_from("<I",data,16)[0]
    bits=struct.unpack_from("<I",data,21)[0]
    w,h,_=PROFILES[c["profile"]]
    if (riff!=len(data)-8 or n<5 or 20+n+(n%2)!=len(data) or data[20]!=0x2f
            or bits>>28!=0 or (bits&0x3fff)+1!=w or ((bits>>14)&0x3fff)+1!=h):
        raise ImageryError("imagery_invalid")
    return m,data


def generate(req, limit):
    c=parse_request(req,limit)
    from PIL import Image, ImageDraw
    w,h,_=PROFILES[c["profile"]]
    image=Image.new("RGB",(w,h),(24,38,61))
    d=ImageDraw.Draw(image)
    # Deliberately artificial checkerboard and calibration marks; no weather data.
    for y in range(0,h,25):
        for x in range(0,w,25):
            d.rectangle((x,y,x+24,y+24),fill=(43,67,95) if (x//25+y//25)%2 else (86,106,124))
    for y in (0,h//2,h-22):
        d.rectangle((0,y,w-1,y+21),fill=(255,225,0))
        d.text((5,y+5),"SYNTHETIC TEST - NOT WEATHER",fill=(0,0,0))
    d.text((5,30),f"{c['profile']} {w} x {h} / OMCN",fill="white")
    buf=io.BytesIO()
    image.save(buf,format="WEBP",lossless=True,quality=100,method=6)
    data=buf.getvalue()
    if len(data)>c["maxBytes"]:
        raise ImageryError("imagery_too_large")
    with Image.open(io.BytesIO(data)) as decoded:
        if decoded.format!="WEBP" or decoded.size!=image.size or decoded.convert("RGB").tobytes()!=image.tobytes():
            raise ImageryError("imagery_invalid")
    now=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return verify(req,data,manifest(req,data,now),limit)


def fulfil(req, limit, directory):
    c=parse_request(req,limit)
    try:
        directory.mkdir(mode=0o700)
        output=directory/(PRODUCT+".webp")
        proc=subprocess.run(["/usr/bin/python3",str(Path(__file__).resolve()),"--output",str(output),
                             "--limit",str(limit)],input=json.dumps(req),text=True,
                            capture_output=True,timeout=30,check=True)
        if len(proc.stdout)>8192:
            raise ImageryError("imagery_invalid")
        m=json.loads(proc.stdout)
        if isinstance(m,dict) and m.get("type")==ERROR and m.get("request_id")==req["request_id"] and m.get("code") in MESSAGES:
            raise ImageryError(m["code"])
        if output.is_symlink() or not output.is_file() or output.stat().st_size>c["maxBytes"]:
            raise ImageryError("imagery_invalid")
        with output.open("rb") as f:
            data=f.read(c["maxBytes"]+1)
        return verify(req,data,m,limit)
    except ImageryError:
        raise
    except (OSError,ValueError,TypeError,subprocess.SubprocessError) as exc:
        raise ImageryError("imagery_processing_failed") from exc


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--limit",type=int,required=True)
    args=parser.parse_args()
    req=json.loads(sys.stdin.read(4097))
    try:
        m,data=generate(req,args.limit)
        with args.output.open("xb") as f:
            f.write(data)
    except ImageryError as exc:
        m=error(req.get("request_id"),exc.code)
    print(json.dumps(m))


if __name__=="__main__":
    main()

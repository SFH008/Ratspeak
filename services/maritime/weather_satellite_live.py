"""WS3-16F public rendered EUMETView imagery, explicit opt-in, no Core dependency.

Separate live message types prevent older synthetic-only clients from treating
real observations as synthetic. Latest advertised time, not an independently
verified satellite scan. No numerical data or caller-controlled upstream URL.
"""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import struct
import subprocess
import sys

if __package__:
    from . import weather_satellite_eumetsat as sat
else:
    import weather_satellite_eumetsat as sat

REQUEST = "maritime.satellite.live.request"
RESPONSE = "maritime.satellite.live.response"
ERROR = "maritime.satellite.live.error"
SOURCE = "EUMETSAT:EUMETView"
PRODUCTS = {p: sat.PRODUCTS[p] for p in (
    "mtg-infrared", "mtg-geocolour", "msg-airmass", "msg-water-vapour")}
PROFILES = {"compact": (325,175,96*1024), "standard": (650,350,384*1024),
            "detailed": (1300,700,1024*1024)}
BOUNDS = [-30,30,35,65]
MAX_AGE = timedelta(hours=2)
FUTURE = timedelta(minutes=5)
LICENSE = "CC-BY-4.0"
LICENSE_URL = "https://creativecommons.org/licenses/by/4.0/"
CHANGES = "Regional WMS rendering; lossless PNG-to-WebP conversion."
EVIDENCE_ADVERTISED = "advertised_wms_time_not_independently_verified"
EVIDENCE_SELECTED = "wms_selected_time_not_independently_verified"
MESSAGES = {
    "invalid_request": "Invalid real imagery product, profile or byte budget.",
    "imagery_disabled": "Real satellite imagery service is disabled.",
    "imagery_too_large": "Image exceeds the requested byte budget; choose a different profile explicitly.",
    "imagery_unavailable": "Public satellite imagery is unavailable or invalid.",
    "imagery_time_unavailable": "Latest advertised time is stale, mismatched or unsupported.",
    "imagery_invalid": "Image or provenance failed integrity validation.",
    "imagery_processing_failed": "Satellite image processing failed.",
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
            or not isinstance(c["product"],str) or c["product"] not in PRODUCTS
            or not isinstance(c["profile"],str) or c["profile"] not in PROFILES
            or type(c["maxBytes"]) is not int or not 1 <= c["maxBytes"] <= min(limit,PROFILES[c["profile"]][2])):
        raise ImageryError("invalid_request")
    return c


def capability(limit):
    return {"type":"weather","product":"satellite.live.image","inventory":"on_demand",
            "sourceId":SOURCE,"synthetic":False,"products":list(PRODUCTS),
            "profiles":[{"id":k,"width":w,"height":h,"maxBytes":min(limit,b)}
                        for k,(w,h,b) in PROFILES.items()],
            "representations":["lossless_webp"],"bounds":BOUNDS.copy(),"crs":"EPSG:4326",
            "timeSelection":"latest_advertised","maxObservationAgeSeconds":7200,
            "licence":LICENSE}


def error(rid, code):
    return {"type":ERROR,"version":1,"request_id":rid,"code":code,"message":MESSAGES[code]}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def stamp(value):
    dt = sat.timestamp(value)
    if sat.iso(dt) != value:
        raise ValueError("Noncanonical UTC timestamp")
    return dt


def attribution(product, year):
    text = f"EUMETSAT Meteosat product {year}"
    if product == "mtg-geocolour":
        text += "; NASA Black Marble static background"
    return text


def time_evidence(warnings, layer, nominal):
    """Only accept absent Warning or a known, exact publisher-selected time.

    A nearest-match warning with a different time, or any unrecognised
    warning, fails closed. HTTP Date / Last-Modified do not establish scan time.
    """
    if not warnings:
        return EVIDENCE_ADVERTISED, None, None
    if len(warnings) != 1 or not isinstance(warnings[0],str) or len(warnings[0]) > 256:
        raise ImageryError("imagery_time_unavailable")
    warning = warnings[0]
    m = re.fullmatch(r"99 Nearest value used: time=(\S+) ISO8601 \(([^()]+)\)", warning)
    try:
        if not m or m[2] != layer or sat.iso(sat.timestamp(m[1])) != nominal:
            raise ImageryError("imagery_time_unavailable")
    except sat.SatelliteError as exc:
        raise ImageryError("imagery_time_unavailable") from exc
    return EVIDENCE_SELECTED, nominal, warning


def fresh(observation, retrieved, now):
    if not (retrieved - MAX_AGE <= observation <= retrieved + FUTURE
            and now - MAX_AGE <= observation <= now + FUTURE
            and now - timedelta(minutes=5) <= retrieved <= now + FUTURE):
        raise ImageryError("imagery_time_unavailable")


def verify(req, data, m, limit, now=None):
    c = parse_request(req,limit)
    now = now or datetime.now(timezone.utc)
    w,h,_ = PROFILES[c["profile"]]
    layer,name,cadence = PRODUCTS[c["product"]]
    try:
        if not isinstance(data,bytes) or not 0 < len(data) <= c["maxBytes"] or not isinstance(m,dict):
            raise ValueError()
        nominal = m["requested_observation_at"]
        retrieved = stamp(m["retrieved_at"])
        fresh(stamp(nominal),retrieved,now)
        evidence,selected,warning = time_evidence(
            [] if m["wms_warning"] is None else [m["wms_warning"]],layer,nominal)
        expected = {
            "type":RESPONSE,"version":1,"request_id":req["request_id"],"product":c["product"],
            "name":name,"source_id":SOURCE,"synthetic":False,"profile":c["profile"],
            "layer":layer,"source_url":sat.map_url(layer,BOUNDS,w,h,nominal),
            "source_sha256":m["source_sha256"],"source_size":m["source_size"],
            "capabilities_sha256":m["capabilities_sha256"],"requested_observation_at":nominal,
            "selected_observation_at":selected,"time_evidence":evidence,"wms_warning":warning,
            "nearest_value":m["nearest_value"],"advertised_cadence_minutes":cadence,
            "retrieved_at":m["retrieved_at"],"crs":"EPSG:4326","bounds":BOUNDS.copy(),
            "width":w,"height":h,"representation":"lossless_webp","media_type":"image/webp",
            "size":len(data),"sha256":digest(data),"filename":c["product"]+".webp",
            "attribution":attribution(c["product"],retrieved.year),"licence":LICENSE,
            "licence_url":LICENSE_URL,"changes":CHANGES,
            "processing":"wms_render_lossless_rgba_verified"}
        if (m.get("synthetic") is not False or m != expected
                or any(type(m[k]) is not int for k in ("version","size","source_size","width","height","advertised_cadence_minutes"))
                or not 0 < m["source_size"] <= sat.MAX_SOURCE
                or m["nearest_value"] not in (None,"0","1","true","false")
                or any(not isinstance(m[k],str) or not re.fullmatch(r"[a-f0-9]{64}",m[k])
                       for k in ("source_sha256","capabilities_sha256"))):
            raise ValueError()
        if len(data)<26 or data[:4]!=b"RIFF" or data[8:16]!=b"WEBPVP8L":
            raise ValueError()
        riff,n=struct.unpack_from("<I",data,4)[0],struct.unpack_from("<I",data,16)[0]
        bits=struct.unpack_from("<I",data,21)[0]
        if (riff!=len(data)-8 or n<5 or 20+n+(n%2)!=len(data) or data[20]!=0x2f
                or bits>>29!=0 or (bits&0x3fff)+1!=w or ((bits>>14)&0x3fff)+1!=h):
            raise ValueError()
    except ImageryError:
        raise
    except (ValueError,TypeError,KeyError,AttributeError) as exc:
        raise ImageryError("imagery_invalid") from exc
    return m,data


def generate(req, limit, fetcher=sat.fetch_with_headers):
    c = parse_request(req,limit)
    w,h,_ = PROFILES[c["profile"]]
    warnings = []
    def loader(url,limit,formats):
        data,headers = fetcher(url,limit,formats)
        if url != sat.CAPABILITIES_URL:
            warnings.extend(headers.get_all("Warning",[]))
        return data
    try:
        m,data = sat.acquire(c["product"],BOUNDS,w,h,choice="latest",
                             max_bytes=c["maxBytes"],loader=loader)
    except sat.SatelliteError as exc:
        message = str(exc)
        code = ("imagery_too_large" if "byte budget" in message
                else "imagery_time_unavailable" if any(k in message for k in
                    ("observation","time dimension","time interval","timestamp"))
                else "imagery_unavailable")
        raise ImageryError(code) from exc
    evidence,selected,warning = time_evidence(warnings,m["layer"],m["requested_observation_at"])
    m.pop("redistribution_status")
    m.update(type=RESPONSE,request_id=req["request_id"],synthetic=False,profile=c["profile"],
             selected_observation_at=selected,time_evidence=evidence,wms_warning=warning,
             attribution=attribution(c["product"],stamp(m["retrieved_at"]).year),
             licence=LICENSE,licence_url=LICENSE_URL,changes=CHANGES)
    return verify(req,data,m,limit)


def fulfil(req, limit, directory):
    c = parse_request(req,limit)
    try:
        directory.mkdir(mode=0o700)
        output=directory/(c["product"]+".webp")
        proc=subprocess.run(["/usr/bin/python3",str(Path(__file__).resolve()),"--output",str(output),
                             "--limit",str(limit)],input=json.dumps(req),text=True,
                            capture_output=True,timeout=150,check=True)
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

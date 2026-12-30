"""Portable DWD chart catalogue and bounded exact rendition acquisition.

Only provider-owned catalogue entries are resolvable. No arbitrary URL request.
Pillow is loaded in the scientific/system Python worker, not the LXMF runtime.
"""
import argparse
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import hashlib
from html.parser import HTMLParser
import io
import json
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import quote, unquote
from urllib.request import build_opener, HTTPRedirectHandler, Request

BASE = "https://opendata.dwd.de/weather/charts/"
REQUEST = "maritime.chart.request"
RESPONSE = "maritime.chart.response"
ERROR = "maritime.chart.error"
MAX_SOURCE = 8 * 1024 * 1024
MAX_OUTPUT = 16 * 1024 * 1024
MAX_PIXELS = 20_000_000
MAX_INDEX = 512 * 1024
FORMATS = {"original_png": ("png", "image/png"), "lossless_webp": ("webp", "image/webp")}
PRODUCTS = {
    "dwd-europe-analysis": ("European manual analysis (dwdc)", "analysis/",
        r"Z__C_EDZW_LATEST_tka01,ana_bwkman_dwdc_O_000000_000000_(\d{12})_WV12SW\.png_LATEST_WV12SW\.png"),
    "dwd-atlantic-analysis": ("North Atlantic manual analysis (dwdna)", "analysis/",
        r"Z__C_EDZW_LATEST_tka01,ana_bwkman_dwdna_O_000000_000000_(\d{12})_WV12SW\.png_LATEST_WV12SW\.png"),
    "dwd-regional-analysis": ("Regional manual analysis (dwdsk)", "analysis/",
        "Z__C_EDZW_LATEST_tka01,ana_bwkman_dwdsk_O_000000_000000_LATEST_WVHASW.png"),
    "dwd-icon-pressure": ("ICON North Atlantic pressure analysis", "analysis/",
        "Z__C_EDZW_LATEST_nwv01,ico_p00_na_N_000000_999999_LATEST_WV11.png"),
    "dwd-icon-forecast": ("ICON North Atlantic forecast (tkb)", "forecasts/icon/global/na/",
        "Z__C_EDZW_LATEST_nwv01,ico_tkb_na_N_000036_000000_LATEST_WV12.png"),
    "dwd-icon-eu-wind": ("ICON-EU regional wind forecast", "forecasts/icon/eu_nest/cex/",
        "Z__C_EDZW_LATEST_nwv01,icoeu_win_cex_N_018024_000010_LATEST_WV11.png"),
}


class ChartError(ValueError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


MESSAGES = {
    "invalid_request": "Invalid chart request or byte budget.",
    "chart_unavailable": "Requested DWD chart is unavailable or source freshness cannot be established.",
    "chart_too_large": "Requested representation exceeds the byte budget; choose another representation explicitly.",
    "chart_invalid": "Source chart or lossless rendition failed validation.",
    "chart_disabled": "Chart service is not enabled at this provider.",
    "chart_processing_failed": "Chart processing failed.",
}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_request(obj, limit):
    if (not isinstance(obj, dict) or set(obj) != {"type", "version", "request_id", "chart"}
        or obj["type"] != REQUEST or type(obj["version"]) is not int or obj["version"] != 1
        or not isinstance(obj["request_id"], str) or not re.fullmatch(r"[a-f0-9]{32}",obj["request_id"])):
        raise ChartError("invalid_request")
    c = obj["chart"]
    if (not isinstance(c, dict) or set(c) != {"product", "representation", "maxBytes"}
        or not isinstance(c["product"], str) or c["product"] not in PRODUCTS
        or not isinstance(c["representation"], str) or c["representation"] not in FORMATS
        or type(c["maxBytes"]) is not int or not 0 < c["maxBytes"] <= min(limit, MAX_OUTPUT)):
        raise ChartError("invalid_request")
    return obj


def capability(limit):
    return {"type": "weather", "product": "chart.image", "inventory": "on_demand",
            "sourceId": "DWD:charts", "maxBytes": min(limit,MAX_OUTPUT),
            "representations": list(FORMATS), "charts": [
                {"id": k, "name": v[0]} for k,v in PRODUCTS.items()]}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch(url, limit, content_type):
    """Fixed HTTPS endpoints only, explicit response bounds and MIME."""
    try:
        with build_opener(NoRedirect()).open(Request(url, headers={"User-Agent":"OMCN-chart/1"}),timeout=15) as r:
            if r.status != 200 or r.geturl() != url or r.headers.get_content_type() != content_type:
                raise ChartError("chart_invalid")
            length = r.headers.get("Content-Length")
            if length is not None and not 0 < int(length) <= limit:
                raise ChartError("chart_too_large")
            raw = r.read(limit+1)
            if not 0 < len(raw) <= limit:
                raise ChartError("chart_too_large")
            if length is not None and len(raw) != int(length):
                raise ChartError("chart_invalid")
            return raw, r.headers.get("Last-Modified")
    except ChartError:
        raise
    except (OSError,ValueError) as exc:
        raise ChartError("chart_unavailable") from exc


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.names = []
    def handle_starttag(self, tag, attrs):
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.names.append(unquote(href))


def select(product, now, loader):
    _, directory, pattern = PRODUCTS[product]
    if product not in ("dwd-europe-analysis","dwd-atlantic-analysis"):
        return BASE+directory+quote(pattern, safe=""), None
    raw,_ = loader(BASE+directory, MAX_INDEX, "text/html")
    links = Links()
    links.feed(raw.decode("utf-8",errors="strict"))
    choices = []
    for name in links.names:
        m = re.fullmatch(pattern, name)
        if not m:
            continue
        try:
            dt = datetime.strptime(m[1],"%Y%m%d%H%M").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if now-timedelta(hours=36) <= dt <= now+timedelta(minutes=5):
            choices.append((dt,name))
    if not choices:
        raise ChartError("chart_unavailable")
    dt,name = max(choices)
    return BASE+directory+quote(name,safe=""), iso(dt)


def rendition(source, representation):
    from PIL import Image, features
    try:
        with Image.open(io.BytesIO(source)) as im:
            if im.format != "PNG" or im.width * im.height > MAX_PIXELS or getattr(im,"n_frames",1) != 1:
                raise ChartError("chart_invalid")
            im.verify()
        with Image.open(io.BytesIO(source)) as im:
            rgba = im.convert("RGBA")
        if representation == "original_png":
            return source, rgba.size
        if not features.check("webp"):
            raise ChartError("chart_processing_failed")
        out = io.BytesIO()
        rgba.save(out,format="WEBP",lossless=True,quality=100,method=6,exact=True)
        data = out.getvalue()
        with Image.open(io.BytesIO(data)) as decoded:
            if decoded.format != "WEBP" or decoded.size != rgba.size or decoded.convert("RGBA").tobytes() != rgba.tobytes():
                raise ChartError("chart_invalid")
        return data,rgba.size
    except ChartError:
        raise
    except (OSError,ValueError,Image.DecompressionBombError) as exc:
        raise ChartError("chart_invalid") from exc


def acquire(request, limit, now=None, loader=fetch):
    parse_request(request,limit)
    now = now or datetime.now(timezone.utc)
    c = request["chart"]
    p,representation = c["product"],c["representation"]
    url,filename_time = select(p,now,loader)
    raw,modified = loader(url,MAX_SOURCE,"image/png")
    try:
        published = parsedate_to_datetime(modified).astimezone(timezone.utc) if modified else None
    except (ValueError,TypeError,OverflowError):
        published = None
    # Last-Modified is HTTP freshness evidence, not the meteorological valid time.
    if published is None or not now-timedelta(hours=48) <= published <= now+timedelta(minutes=5):
        raise ChartError("chart_unavailable")
    data,(w,h) = rendition(raw,representation)
    if len(data) > c["maxBytes"]:
        raise ChartError("chart_too_large")
    suffix,mime = FORMATS[representation]
    return {"type":RESPONSE,"version":1,"request_id":request["request_id"],
            "product":p,"name":PRODUCTS[p][0],"source_id":"DWD:charts",
            "source_url":url,"source_sha256":sha(raw),"source_size":len(raw),
            "retrieved_at":iso(now),"publisher_modified_at":iso(published),
            "filename_time":filename_time,"valid_at":None,
            "representation":representation,"media_type":mime,
            "width":w,"height":h,"size":len(data),"sha256":sha(data),
            "filename":p+"."+suffix, "processing":"none" if suffix=="png" else "lossless_pixel_verified"},data


def error(rid, code):
    return {"type":ERROR,"version":1,"request_id":rid,"code":code,"message":MESSAGES[code]}


def fulfil(request, limit, directory):
    """Provider bridge: bounded system-Python worker and attachment integrity."""
    parse_request(request,limit)
    directory.mkdir(mode=0o700)
    output = directory/"chart.data"
    try:
        proc = subprocess.run(["/usr/bin/python3",str(Path(__file__).resolve()),
                               "--output",str(output),"--limit",str(limit)],
                              input=json.dumps(request),text=True,capture_output=True,timeout=90,check=True)
        if len(proc.stdout)>16384:
            raise ChartError("chart_processing_failed")
        m = json.loads(proc.stdout)
        if m.get("type")==ERROR and m.get("request_id")==request["request_id"] and m.get("code") in MESSAGES:
            raise ChartError(m["code"])
        c=request["chart"]
        suffix,mime=FORMATS[c["representation"]]
        if (m.get("type")!=RESPONSE or m.get("version")!=1 or m.get("request_id")!=request["request_id"]
                or m.get("product")!=c["product"] or m.get("representation")!=c["representation"]
                or m.get("filename")!=c["product"]+"."+suffix or m.get("media_type")!=mime
                or type(m.get("size")) is not int or not 0<m["size"]<=c["maxBytes"]
                or output.is_symlink() or output.stat().st_size!=m["size"]):
            raise ChartError("chart_invalid")
        with output.open("rb") as f:
            data=f.read(c["maxBytes"]+1)
        if len(data)!=m["size"] or sha(data)!=m.get("sha256"):
            raise ChartError("chart_invalid")
        return m,data
    except ChartError:
        raise
    except (OSError,ValueError,TypeError,AttributeError,subprocess.SubprocessError) as exc:
        raise ChartError("chart_processing_failed") from exc


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--limit",type=int,default=1048576)
    args=parser.parse_args()
    req=json.loads(sys.stdin.read(4097))
    try:
        m,data=acquire(req,args.limit)
        with args.output.open("xb") as f:
            f.write(data)
    except ChartError as exc:
        m=error(req.get("request_id"),exc.code)
    print(json.dumps(m))


if __name__=="__main__":
    main()

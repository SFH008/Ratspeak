"""EUMETView rendered imagery acquisition (WS3-16B / WS3-16F).

No LXMF or Core dependencies. Standalone acquisition retains its original
local-only review marker; opt-in redistribution policy is owned separately.
"""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import math
from pathlib import Path
import re
from urllib.parse import urlencode
from urllib.request import build_opener, HTTPRedirectHandler, Request
import xml.etree.ElementTree as ET

BASE = "https://view.eumetsat.int/geoserver/wms"
PRODUCTS = {
    "mtg-infrared": ("mtg_fd:ir105_hrfi", "MTG infrared 10.5 um", 10),
    "mtg-geocolour": ("mtg_fd:rgb_geocolour", "MTG GeoColour RGB", 10),
    "msg-airmass": ("msg_fes:rgb_airmass", "MSG Air Mass RGB", 15),
    "msg-water-vapour": ("msg_fes:wv062", "MSG water vapour 6.2 um", 15),
}
MAX_CAPABILITIES = 32 * 1024 * 1024
MAX_SOURCE = 8 * 1024 * 1024
MAX_OUTPUT = 1024 * 1024
FORMATS = {"original_png": ("png", "image/png"), "lossless_webp": ("webp", "image/webp")}
CAPABILITIES_URL = BASE + "?SERVICE=WMS&VERSION=1.3.0&REQUEST=GetCapabilities"


class SatelliteError(ValueError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch_with_headers(url, limit, formats):
    try:
        req = Request(url, headers={"User-Agent": "OMCN-satellite-lab/1"})
        with build_opener(NoRedirect()).open(req, timeout=60) as r:
            if r.status != 200 or r.geturl() != url or r.headers.get_content_type() not in formats:
                raise SatelliteError("unexpected upstream response")
            length = r.headers.get("Content-Length")
            if length is not None and not 0 < int(length) <= limit:
                raise SatelliteError("upstream byte limit exceeded")
            data = r.read(limit + 1)
            if not 0 < len(data) <= limit or (length is not None and len(data) != int(length)):
                raise SatelliteError("invalid upstream length")
            return data, r.headers
    except SatelliteError:
        raise
    except (OSError, ValueError) as exc:
        raise SatelliteError("upstream unavailable") from exc


def fetch(url, limit, formats):
    return fetch_with_headers(url, limit, formats)[0]


def timestamp(text):
    if not isinstance(text, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.0{1,6})?Z", text):
        raise SatelliteError("expected UTC timestamp")
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise SatelliteError("invalid timestamp") from exc


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def advertised_time(raw, layer_name, choice, now):
    if len(raw) > MAX_CAPABILITIES or re.search(br"<!\s*(DOCTYPE|ENTITY)", raw, re.I):
        raise SatelliteError("invalid WMS capabilities")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise SatelliteError("invalid WMS capabilities") from exc
    if root.tag.split("}")[-1] != "WMS_Capabilities" or root.get("version") != "1.3.0":
        raise SatelliteError("unexpected capabilities version")
    layers = [x for x in root.iterfind(".//{*}Layer") if x.findtext("{*}Name") == layer_name]
    if len(layers) != 1:
        raise SatelliteError("layer not advertised uniquely")
    dimensions = [x for x in layers[0].findall("{*}Dimension") if x.get("name", "").lower() == "time"]
    if len(dimensions) != 1:
        raise SatelliteError("time dimension unavailable")
    dim = dimensions[0]
    target = timestamp(dim.get("default") if choice == "latest" else choice)
    if target > now + timedelta(minutes=5):
        raise SatelliteError("future observation")
    if choice == "latest" and now - target > timedelta(hours=2):
        raise SatelliteError("latest observation is stale")
    matches = False
    for part in (dim.text or "").split(","):
        items = part.strip().split("/")
        if len(items) == 1:
            matches |= timestamp(items[0]) == target
        elif len(items) == 3:
            start, end = timestamp(items[0]), timestamp(items[1])
            period = re.fullmatch(r"PT([1-9][0-9]{0,3})M", items[2])
            if not period:
                raise SatelliteError("unsupported time interval")
            if start <= target <= end:
                matches |= (target - start) % timedelta(minutes=int(period[1])) == timedelta(0)
        else:
            raise SatelliteError("unsupported time dimension")
    if not matches:
        raise SatelliteError("observation time is not advertised")
    # An advertised time is not independent proof of the returned image scan.
    return iso(target), dim.get("nearestValue")


def validate(product, bounds, width, height, representation, max_bytes):
    if product not in PRODUCTS or representation not in FORMATS:
        raise SatelliteError("unknown product or representation")
    if len(bounds) != 4 or any(type(x) not in (int, float) or not math.isfinite(x) for x in bounds):
        raise SatelliteError("invalid bounds")
    west, south, east, north = bounds
    if not (-45 <= west < east <= 45 and 20 <= south < north <= 75):
        raise SatelliteError("outside supported European test region")
    if type(width) is not int or type(height) is not int or not (64 <= width <= 1600 and 64 <= height <= 1200):
        raise SatelliteError("unsupported render dimensions")
    if type(max_bytes) is not int or not 1 <= max_bytes <= MAX_OUTPUT:
        raise SatelliteError("invalid byte budget")


def map_url(layer, bounds, width, height, nominal_time):
    west, south, east, north = bounds
    params = {"SERVICE":"WMS", "VERSION":"1.3.0", "REQUEST":"GetMap",
              "LAYERS":layer, "STYLES":"", "CRS":"EPSG:4326",
              "BBOX":",".join(str(x) for x in (south,west,north,east)),
              "WIDTH":width, "HEIGHT":height, "FORMAT":"image/png",
              "TIME":nominal_time, "TRANSPARENT":"FALSE", "EXCEPTIONS":"XML"}
    return BASE + "?" + urlencode(params)


def acquire(product, bounds, width, height, choice="latest", representation="lossless_webp",
            max_bytes=MAX_OUTPUT, loader=fetch, now=None):
    from PIL import Image, features
    validate(product, bounds, width, height, representation, max_bytes)
    layer, name, cadence = PRODUCTS[product]
    now = now or datetime.now(timezone.utc)
    raw_cap = loader(CAPABILITIES_URL, MAX_CAPABILITIES, ("text/xml", "application/xml", "application/vnd.ogc.wms_xml"))
    nominal_time, nearest = advertised_time(raw_cap, layer, choice, now)
    url = map_url(layer, bounds, width, height, nominal_time)
    raw = loader(url, MAX_SOURCE, ("image/png",))
    try:
        with Image.open(io.BytesIO(raw)) as im:
            if im.format != "PNG" or im.size != (width,height) or getattr(im,"n_frames",1) != 1:
                raise SatelliteError("invalid image framing or dimensions")
            im.verify()
        with Image.open(io.BytesIO(raw)) as im:
            if im.mode not in ("RGB", "RGBA", "P", "L", "LA", "1"):
                raise SatelliteError("unsupported pixel format")
            rgba = im.convert("RGBA")
        if all(lo == hi for lo,hi in rgba.getextrema()):
            raise SatelliteError("uniform image")
        if representation == "original_png":
            data = raw
        else:
            if not features.check("webp"):
                raise SatelliteError("WebP support unavailable")
            buf = io.BytesIO()
            rgba.save(buf,format="WEBP",lossless=True,quality=100,method=6,exact=True)
            data = buf.getvalue()
            with Image.open(io.BytesIO(data)) as decoded:
                if decoded.size != rgba.size or decoded.convert("RGBA").tobytes() != rgba.tobytes():
                    raise SatelliteError("lossless pixel integrity failed")
    except (OSError, Image.DecompressionBombError) as exc:
        raise SatelliteError("image decoding failed") from exc
    if len(data) > max_bytes:
        raise SatelliteError("rendition exceeds byte budget; choose smaller dimensions explicitly")
    suffix, mime = FORMATS[representation]
    credit = "EUMETSAT Meteosat imagery"
    if product == "mtg-geocolour":
        credit += "; NASA Black Marble static background"
    return {
        "type":"maritime.satellite.source_image", "version":1,
        "product":product, "name":name, "source_id":"EUMETSAT:EUMETView",
        "layer":layer, "source_url":url, "source_sha256":hashlib.sha256(raw).hexdigest(),
        "source_size":len(raw), "capabilities_sha256":hashlib.sha256(raw_cap).hexdigest(),
        "requested_observation_at":nominal_time, "time_evidence":"advertised_wms_time_not_independently_verified",
        "nearest_value":nearest, "advertised_cadence_minutes":cadence,
        "retrieved_at":iso(datetime.now(timezone.utc)), "crs":"EPSG:4326",
        "bounds":list(bounds), "width":width, "height":height,
        "representation":representation, "media_type":mime,
        "size":len(data), "sha256":hashlib.sha256(data).hexdigest(),
        "filename":product+"."+suffix, "attribution":credit,
        "processing":"wms_render" if suffix=="png" else "wms_render_lossless_rgba_verified",
        "redistribution_status":"not_reviewed_for_operational_distribution",
    },data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--product", choices=PRODUCTS, required=True)
    parser.add_argument("--bounds", nargs=4, type=float, default=[-30,30,35,65], metavar=("W","S","E","N"))
    parser.add_argument("--width",type=int,default=1300)
    parser.add_argument("--height",type=int,default=700)
    parser.add_argument("--time",default="latest")
    parser.add_argument("--representation",choices=FORMATS,default="lossless_webp")
    parser.add_argument("--max-bytes",type=int,default=MAX_OUTPUT)
    parser.add_argument("--output-dir",type=Path,required=True)
    args = parser.parse_args()
    try:
        m,data=acquire(args.product,args.bounds,args.width,args.height,args.time,args.representation,args.max_bytes)
        # New directory only: never replace an existing image or metadata file.
        args.output_dir.mkdir(mode=0o700)
        (args.output_dir/m["filename"]).write_bytes(data)
        (args.output_dir/"metadata.json").write_text(json.dumps(m,indent=2)+"\n")
    except (SatelliteError, OSError) as exc:
        parser.exit(1,f"Satellite acquisition stopped: {exc}\n")
    print(json.dumps(m,indent=2))


if __name__ == "__main__":
    main()

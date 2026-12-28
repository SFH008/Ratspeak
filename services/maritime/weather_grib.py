"""Provider-independent GRIB2 request and file validation."""
from datetime import datetime, timezone
import math
import os
import re
from pathlib import Path
import subprocess

FIELDS = {
    "wind": (("10u", "heightAboveGround", 10), ("10v", "heightAboveGround", 10)),
    "pressure": (("prmsl", "meanSea", 0),),
}
MAX_RESPONSE_BYTES = 16 * 1024 * 1024  # Local service safety ceiling, not a radio limit.

class CandidateUnsuitable(ValueError):
    """The forecast cannot satisfy this request; another source may be suitable."""


def suitable(condition, message):
    if not condition:
        raise CandidateUnsuitable(message)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def utc(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(dt.tzinfo is not None, "UTC timestamp required")
    return dt.astimezone(timezone.utc)


def iso(value):
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")


def requested_model(weather):
    """Missing or Auto retains legacy automatic model selection."""
    if "model" not in weather:
        return None
    value = weather["model"]
    require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._/-]{0,63}", value.strip()),
            "Invalid forecast model")
    value = value.strip().upper()
    return None if value == "AUTO" else value


def model_matches(weather, actual):
    wanted = requested_model(weather)
    return (isinstance(actual, str) and bool(actual.strip()) and
            (wanted is None or actual.strip().upper() == wanted))


def finite_number(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def hash_ok(value):
    return isinstance(value, str) and len(value) == 64 and all(
        c in "0123456789abcdef" for c in value)


def validate_grib(path, plan):
    """Inspect actual original-grid data, not only the catalogue metadata."""
    keys = ("edition,shortName,typeOfLevel,level,Ni,Nj,"
            "iDirectionIncrementInDegrees,jDirectionIncrementInDegrees,"
            "latitudeOfFirstGridPointInDegrees,longitudeOfFirstGridPointInDegrees,"
            "latitudeOfLastGridPointInDegrees,longitudeOfLastGridPointInDegrees,"
            "dataDate,dataTime,validityDate,validityTime")
    env = os.environ.copy()
    if Path("/usr/share/eccodes/definitions/boot.def").is_file():
        env.setdefault("ECCODES_DEFINITION_PATH", "/usr/share/eccodes/definitions")
    result = subprocess.run(["grib_get", "-p", keys, str(path)], env=env,
                            capture_output=True, text=True, timeout=30, check=True)
    records = set()
    lines = result.stdout.splitlines()
    def timestamp(date, hour):
        return datetime.strptime(date + hour.zfill(4), "%Y%m%d%H%M").replace(tzinfo=timezone.utc)
    def longitude(value):
        return (float(value) + 180) % 360 - 180
    for line in lines:
        e, name, layer, level, ni, nj, dx, dy, lat1, lon1, lat2, lon2, rd, rt, vd, vt = line.split()
        require(e == "2" and int(ni) >= 2 and int(nj) >= 2, "Invalid GRIB2 grid")
        suitable(all(abs(float(d) - plan["resolution"]) < 1e-6 for d in (dx, dy)),
                "Original grid resolution differs from request")
        west, east = sorted((longitude(lon1), longitude(lon2)))
        south, north = sorted((float(lat1), float(lat2)))
        suitable(all(abs(a - b) < 1e-6 for a, b in
                    zip((west, south, east, north), plan["box"])), "Decoded coverage mismatch")
        require(abs((int(ni) - 1) * float(dx) - (east - west)) < 1e-6 and
                abs((int(nj) - 1) * float(dy) - (north - south)) < 1e-6,
                "Decoded grid dimensions do not match coverage")
        require(iso(timestamp(rd, rt)) == plan["run"], "Decoded model run mismatch")
        records.add(((name, layer, int(level)), timestamp(vd, vt)))
    expected = {(field, t) for field in plan["fields"] for t in plan["times"]}
    suitable(records == expected and len(lines) == len(expected),
            "Decoded field/time inventory does not match request")
    return len(lines)

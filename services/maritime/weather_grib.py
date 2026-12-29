"""Provider-independent GRIB2 request and file validation."""
from datetime import datetime, timezone
import math
import os
import re
from pathlib import Path
import subprocess

if __package__:
    from .weather_parameters import FIELDS, STATISTICS, matches_statistics, matches_units, WAVE_CODES, fields_for_model
else:
    from weather_parameters import FIELDS, STATISTICS, matches_statistics, matches_units, WAVE_CODES, fields_for_model

MAX_RESPONSE_BYTES = 16 * 1024 * 1024  # Local service safety ceiling, not a radio limit.

# Stable, bounded protocol categories. Never transmit arbitrary exception text.
REJECTION_MESSAGES = {
    "model_required": "Select an explicit forecast model for this provider.",
    "unsupported_model": "Requested model is not supported by this provider.",
    "unsupported_grid": "Requested grid resolution is not supported.",
    "unsupported_area": "Requested area is outside the source extent or not aligned to the grid.",
    "unsupported_parameters": "Requested weather parameters are not supported.",
    "unsupported_times": "Requested forecast duration, interval or time count exceeds source limits.",
    "file_limit": "Requested maximum file size is insufficient for this forecast.",
    "source_unavailable": "The upstream forecast source or compatible model run is unavailable.",
    "validation_failed": "The acquired GRIB2 failed validation; no file was sent.",
}

class AcquisitionRejected(ValueError):
    def __init__(self,code):
        if code not in REJECTION_MESSAGES:
            raise ValueError("Unknown acquisition rejection")
        self.code=code
        super().__init__(REJECTION_MESSAGES[code])

def require_acquisition(condition,code):
    if not condition:
        raise AcquisitionRejected(code)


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


def grid_definition(value):
    """Exclusive scalar or explicit two-axis wire geometry (EWAM only).

    Never describe a rectangular grid with a legacy scalar. Older clients
    fail closed rather than interpreting either increment as square.
    """
    scalar = "resolutionDegrees" in value
    axes = "gridResolutionDegrees" in value
    require(scalar != axes, "Specify exactly one grid representation")
    rectangular = value.get("model", "").strip().upper() == "EWAM" if isinstance(value.get("model"), str) else False
    require(axes == rectangular, "Grid representation differs from model")
    def valid(n):
        return finite_number(n) and .001 <= n <= 180
    if scalar:
        n = value["resolutionDegrees"]
        require(valid(n), "Invalid grid resolution")
        return {"resolutionDegrees": n}
    g = value["gridResolutionDegrees"]
    require(isinstance(g, dict) and set(g)=={"longitude","latitude"}
            and all(valid(n) for n in g.values()), "Invalid two-axis resolution")
    return {"gridResolutionDegrees": {"longitude":g["longitude"],"latitude":g["latitude"]}}


def grid_axes(value):
    g = grid_definition(value)
    if "resolutionDegrees" in g:
        return (g["resolutionDegrees"],)*2
    return tuple(g["gridResolutionDegrees"][k] for k in ("longitude","latitude"))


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
    check_statistics = any(tuple(field) in STATISTICS for field in plan["fields"])
    check_wave = any(tuple(field) in WAVE_CODES for field in plan["fields"])
    if check_statistics:
        keys += ",paramId,stepType,startStep,endStep,stepUnits:i"
        if check_wave:
            keys += (",discipline,parameterCategory,parameterNumber,gridType,"
                     "bitmapPresent,numberOfPoints,numberOfMissing,min,max")
        keys += ",units"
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
        units_index = 30 if check_wave else 21
        values = line.split(maxsplit=units_index) if check_statistics else line.split()
        e, name, layer, level, ni, nj, dx, dy, lat1, lon1, lat2, lon2, rd, rt, vd, vt = values[:16]
        field = (name,layer,int(level))
        if check_statistics:
            require(len(values)==units_index+1 and matches_statistics(field,*values[16:21])
                    and matches_units(field,values[units_index]),
                    "Decoded field statistics differ from requested parameter")
        require(e == "2" and int(ni) >= 2 and int(nj) >= 2, "Invalid GRIB2 grid")
        if field in WAVE_CODES:
            require(tuple(map(int,values[21:24]))==WAVE_CODES[field] and values[24]=="regular_ll",
                    "Wave parameter code or grid type differs")
            bitmap,points,missing=map(int,values[25:28])
            require(points==int(ni)*int(nj) and 0<=missing<=points and bitmap in (0,1)
                    and (missing==0 or bitmap==1)
                    and (field[1]!="meanSea" or bitmap==1),"Invalid wave missing-value bitmap")
            # All-missing partitions are legitimate. Keep original bytes and
            # never fill a missing value with a synthetic zero.
            if missing < points:
                low,high=map(float,values[28:30])
                require(math.isfinite(low) and math.isfinite(high) and 0<=low<=high,
                        "Invalid wave value range")
                if values[units_index]=="Degree true":
                    require(high<=(360.01 if field[1]=="meanSea" else 360),"Invalid wave direction range")
        resolution = plan["resolution"]
        expected_axes = resolution if isinstance(resolution, tuple) else (resolution, resolution)
        suitable(all(abs(float(d) - r) < 1e-6 for d,r in zip((dx,dy),expected_axes)),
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

"""Operator-requested, product-neutral service capability envelope (v1)."""
from datetime import datetime, timedelta, timezone
import json

if __package__:
    from . import weather_backend as backend
    from . import weather_acquisition as acquisition
    from . import weather_multi as multi
else:
    import weather_backend as backend
    import weather_acquisition as acquisition
    import weather_multi as multi

REQUEST = "maritime.service.capabilities.request"
RESPONSE = "maritime.service.capabilities.response"
MARKER = "MARITIME/1 "
MAX_ENTRIES = 12

def valid_request(value):
    return (isinstance(value, dict) and set(value) == {"type", "version", "request_id"}
            and value["type"] == REQUEST and type(value["version"]) is int
            and value["version"] == 1 and backend.request_id(value["request_id"]))

def model_name(value):
    return isinstance(value, str) and 0 < len(value) <= 64 and all(
        c.isascii() and (c.isalnum() or c in " ._/-") for c in value)

def bbox(value):
    return (isinstance(value, list) and len(value) == 4
            and all(backend.grib.finite_number(v) for v in value)
            and -180 <= value[0] < value[2] <= 180 and -90 <= value[1] < value[3] <= 90)

def prepared_inventory(source, now, limit):
    rows = []
    for path in sorted(source.directory.glob("*.json"))[:128]:
        try:
            if path.is_symlink() or path.stat().st_size > 65536:
                continue
            m = json.loads(path.read_text())
            filename = m["filename"]
            if not isinstance(filename,str) or not backend.FILENAME.fullmatch(filename):
                continue
            f = source.directory / filename
            times = [backend.grib.utc(x) for x in m["forecast_times"]]
            run = backend.grib.utc(m["run"])
            fields = m["fields"]
            model_fields = backend.grib.fields_for_model(m["model"])
            params = [p for p, keys in model_fields.items()
                      if all(list(k) in fields for k in keys)]
            if (m.get("type") != "maritime.weather.response" or m.get("version") != 1
                or m.get("fixture_only") or not model_name(m["model"]) or not bbox(m["bounds"])
                or not times or times != sorted(set(times)) or times[0] < now
                or not now-timedelta(hours=24) <= run <= now or run > times[0]
                or not params or f.is_symlink() or not f.is_file()
                or type(m["size"]) is not int or not 0 < m["size"] <= limit
                or f.stat().st_size != m["size"] or not backend.grib.hash_ok(m["sha256"])):
                continue
            # A range alone does not establish a regular forecast interval. Report
            # only what the prepared manifest actually contains.
            expected = sorted({key for param in params for key in model_fields[param]})
            exact = fields == [list(key) for key in expected]
            interval = (times[1]-times[0]).total_seconds() if len(times)>1 else 0
            regular = (interval > 0 and interval % 3600 == 0
                       and (times[-1]-times[0]).total_seconds() <= 384*3600
                       and all((b-a).total_seconds() == interval for a,b in zip(times,times[1:])))
            rows.append({"model":m["model"],"bounds":m["bounds"],"run":backend.grib.iso(run),
                         "from":backend.grib.iso(times[0]),"to":backend.grib.iso(times[-1]),
                         "parameters":params,"parametersExact":exact,
                         **backend.grib.grid_definition(m),"size":m["size"],
                         **({"stepHours":int(interval//3600)} if regular else {})})
        except (ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError):
            continue
    return rows[:MAX_ENTRIES]

def catalogue_inventory(source, now):
    rows = []
    for d in source.service.catalogue_candidates(source.catalogue, now):
        try:
            forecast = d["forecast"]
            start, end = backend.grib.utc(forecast["from"]), backend.grib.utc(forecast["to"])
            if not model_name(d["model"]) or not bbox(d["bounds"]) or end <= now or end < start:
                continue
            rows.append({"model":d["model"],"bounds":d["bounds"],
                         "run":backend.grib.iso(backend.grib.utc(d["run"])),
                         "from":backend.grib.iso(start),"to":backend.grib.iso(end)})
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        if len(rows) == MAX_ENTRIES:
            break
    return rows

def response(source, request, limit, now=None):
    if not valid_request(request):
        raise ValueError("Invalid service request")
    now = now or datetime.now(timezone.utc)
    extra = {}
    if isinstance(source, backend.LocalBackend):
        inventory = "prepared_manifest"
        entries = prepared_inventory(source,now,limit)
    elif isinstance(source, backend.SignalKBackend):
        inventory = "catalogue_summary"
        entries = catalogue_inventory(source,now)
    elif isinstance(source, multi.MultiModelBackend):
        inventory = "on_demand"
        entries = []
        extra.update(sources=source.capabilities(),requiresModel=True)
    elif isinstance(source, acquisition.AcquisitionBackend):
        inventory = "on_demand"
        entries = []
        extra["sources"] = source.source.capabilities()
    else:
        raise ValueError("No capability adapter")
    return {"type":RESPONSE,"version":1,"request_id":request["request_id"],
            "observed_at":backend.grib.iso(now),"services":[{
                "type":"weather","product":"forecast.grib2","inventory":inventory,
                "maxBytes":limit,"datasets":entries,**extra}]}

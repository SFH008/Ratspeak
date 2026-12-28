#!/usr/bin/env python3
"""WS3-09B test only: explicit nearest-neighbour export, not a crop of a native lat/lon grid."""
import os
os.environ.setdefault("ECCODES_DEFINITION_PATH", "/usr/share/eccodes/definitions")
import argparse
import hashlib
import json
from pathlib import Path
import tempfile
import numpy as np
import eccodes as ec

GRID = "832c1507fbc73eb384139890094d2c60"
COUNT = 768608
BOUNDS = [-5, 46, -4.5, 46.5]
RES = 0.0625
RUN = "2026-12-28T00:00:00Z"
TIMES = ["2026-12-28T11:00:00Z", "2026-12-28T12:00:00Z"]
PARAMS = {"U_10M": ("10u", "heightAboveGround", 10),
          "V_10M": ("10v", "heightAboveGround", 10),
          "PMSL": ("prmsl", "meanSea", 0)}

def check(ok, msg):
    if not ok:
        raise ValueError(msg)

def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def one(path):
    with path.open("rb") as f:
        g = ec.codes_grib_new_from_file(f)
        check(g is not None, f"{path}: no GRIB message")
        try:
            check(not f.read(1), f"{path}: multiple messages or trailing data")
            check(ec.codes_get(g, "edition") == 2, "Expected GRIB2")
            check(ec.codes_get(g, "gridType") == "unstructured_grid", "Unexpected grid")
            check(ec.codes_get(g, "uuidOfHGrid").lower() == GRID, "Grid UUID mismatch")
            check(ec.codes_get(g, "numberOfPoints") == COUNT, "Grid point count mismatch")
            return g
        except Exception:
            ec.codes_release(g)
            raise

def values(g):
    v = np.asarray(ec.codes_get_values(g))
    check(v.size == COUNT and np.isfinite(v).all(), "Invalid input data")
    check(not ec.codes_is_defined(g, "numberOfMissing") or
          ec.codes_get(g, "numberOfMissing") == 0, "Missing input data")
    return v

def xyz(lat, lon):
    a, b = np.radians(lat), np.radians(lon)
    return np.stack((np.cos(a)*np.cos(b), np.cos(a)*np.sin(b), np.sin(a)), axis=-1)

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("source", type=Path)
    ap.add_argument("output", type=Path)
    args = ap.parse_args()
    src, out = args.source, args.output
    check(not out.exists(), "Use a new output directory")
    coords = []
    for name in ("CLAT", "CLON"):
        g = one(src / (name + ".grib2"))
        try:
            check(ec.codes_get(g, "units") == ("Degree N" if name == "CLAT" else "Degree E"),
                  f"{name}: unexpected units")
            coords.append(values(g))
        finally:
            ec.codes_release(g)
    lat, lon = coords
    check(np.max(np.abs(lat)) <= 90 and np.max(np.abs(lon)) <= 360, "Invalid coordinates")
    west, south, east, north = BOUNDS
    xs = np.linspace(west, east, 9)
    ys = np.linspace(south, north, 9)
    x, y = np.meshgrid(xs, ys)
    # Exact spherical nearest-neighbour lookup, bounded to this tiny test area.
    points = xyz(lat, lon)
    selected, distances = [], []
    for target in xyz(y.ravel(), x.ravel()):
        d = np.sum((points-target)**2, axis=1)
        i = int(np.argmin(d))
        distance = float(6371 * 2 * np.arcsin(min(1., np.sqrt(d[i])/2)))
        check(distance <= 10, "No source cell within 10 km; refusing extrapolation")
        selected.append(i)
        distances.append(distance)
    inputs = {n+".grib2": digest(src/(n+".grib2")) for n in ("CLAT", "CLON")}
    print("Maximum source-cell distance (km):", round(max(distances), 3))
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        stage = Path(tmp)/"result"
        stage.mkdir()
        target_file = stage/"icon-eu.grib2"
        with target_file.open("wb") as stream:
            for param, field in PARAMS.items():
                for step in (11, 12):
                    name = f"{param}-{step:03d}.grib2"
                    inputs[name] = digest(src/name)
                    g = one(src/name)
                    try:
                        actual = tuple(ec.codes_get(g, k) for k in ("shortName","typeOfLevel","level"))
                        check(actual == field, f"{name}: field mismatch {actual}")
                        check(ec.codes_get(g,"dataDate")==20261228 and ec.codes_get(g,"dataTime")==0
                              and ec.codes_get(g,"validityDate")==20261228
                              and ec.codes_get(g,"validityTime")==step*100, f"{name}: time mismatch")
                        if param != "PMSL" and ec.codes_is_defined(g,"uvRelativeToGrid"):
                            check(ec.codes_get(g,"uvRelativeToGrid")==0, "Grid-relative wind not supported")
                        picked = values(g)[selected]
                        ec.codes_set(g,"gridType","regular_ll")
                        for k,v in {
                            "Ni":9,"Nj":9,"latitudeOfFirstGridPointInDegrees":south,
                            "longitudeOfFirstGridPointInDegrees":west%360,
                            "latitudeOfLastGridPointInDegrees":north,
                            "longitudeOfLastGridPointInDegrees":east%360,
                            "iDirectionIncrementInDegrees":RES,"jDirectionIncrementInDegrees":RES,
                            "iScansNegatively":0,"jScansPositively":1,
                            "jPointsAreConsecutive":0,"alternativeRowScanning":0,
                            "uvRelativeToGrid":0,"bitmapPresent":0,
                            "packingType":"grid_simple","bitsPerValue":24,
                        }.items():
                            ec.codes_set(g,k,v)
                        ec.codes_set_values(g,picked)
                        check(ec.codes_get(g,"numberOfPoints")==81, "Output grid count mismatch")
                        check(np.allclose(ec.codes_get_values(g),picked,rtol=0,atol=0.01),
                              "Unexpected packing error")
                        check(tuple(ec.codes_get(g,k) for k in ("shortName","typeOfLevel","level"))==field,
                              "Output parameter mismatch")
                        ec.codes_write(g,stream)
                    finally:
                        ec.codes_release(g)
        manifest = {
            "type":"maritime.weather.response","version":1,"request_id":"0"*32,
            "model":"ICON-EU","run":RUN,"source_id":"DWD:ICON-EU",
            "source_version":hashlib.sha256(json.dumps(inputs,sort_keys=True).encode()).hexdigest(),
            "bounds":BOUNDS,"forecast_times":TIMES,"fields":[list(f) for f in sorted(PARAMS.values())],
            "resolutionDegrees":RES,"message_count":6,"size":target_file.stat().st_size,
            "sha256":digest(target_file),"filename":target_file.name,
            "processing":{"method":"nearest-neighbour","source_grid":"unstructured_grid",
                          "source_grid_uuid":GRID,"source_grid_points":COUNT,
                          "output_grid":"regular_ll","max_source_distance_km":round(max(distances),6),
                          "source_sha256":inputs,
                          "source_catalogue":"https://opendata.dwd.de/weather/nwp/v1/m/icon-eu/p/"},
        }
        (stage/"icon-eu.json").write_text(json.dumps(manifest,indent=2)+"\n")
        stage.rename(out)
    print(json.dumps(manifest,indent=2))
    print("ICON-EU REMAP TEST: generated; independent validation required")

if __name__ == "__main__":
    main()

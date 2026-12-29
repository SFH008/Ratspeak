"""Version 1 stable maritime weather parameter registry.

Existing wind/pressure identifiers remain unchanged. A source may advertise
only a verified subset. Product semantics include level and temporal
statistics; raw parameter code is not interchangeable with another product.
The client mirrors this registry in maritime_parameters.js.
"""
from dataclasses import dataclass

REGISTRY_VERSION = 1

@dataclass(frozen=True)
class Parameter:
    fields: tuple
    # Extra constraints on newly introduced fields; legacy compatibility is
    # retained for wind and pressure.
    param_id: int | None = None
    step_type: str | None = None
    interval_hours: int | None = None

PARAMETERS = {
    "wind": Parameter((("10u","heightAboveGround",10),("10v","heightAboveGround",10))),
    "pressure": Parameter((("prmsl","meanSea",0),)),
    "gust_10m_1h_max": Parameter((("max_i10fg","heightAboveGround",10),),237318,"max",1),
    "gust_instant": Parameter((("gust","surface",0),),260065,"instant",0),
    "cape_surface": Parameter((("cape","surface",0),),59,"instant",0),
    "cape_mean_layer": Parameter((("CAPE_ML","unknown",0),),500153,"instant",0),
    "air_temperature_2m": Parameter((("2t","heightAboveGround",2),),167,"instant",0),
}
# NOAA GFS-Wave verified identities. Swell sequence 1 is a partition,
# even where ecCodes' generic name refers to total swell.
WAVE_PRODUCTS = {
    # product ID: (field tuple, paramId, GRIB2 discipline/category/number, unit)
    "wave_height_significant": (("swh","surface",1),140229,(10,0,3),"m"),
    "wave_primary_mean_period": (("perpw","surface",1),260234,(10,0,11),"s"),
    "wave_primary_direction": (("dirpw","surface",1),260233,(10,0,10),"Degree true"),
    "wind_wave_height": (("shww","surface",1),140234,(10,0,5),"m"),
    "wind_wave_mean_period": (("mpww","surface",1),140236,(10,0,6),"s"),
    "wind_wave_direction": (("wvdir","surface",1),260232,(10,0,4),"Degree true"),
    "swell_1_height": (("shts","orderedSequenceData",1),140237,(10,0,8),"m"),
    "swell_1_mean_period": (("mpts","orderedSequenceData",1),140239,(10,0,9),"s"),
    "swell_1_direction": (("swdir","orderedSequenceData",1),3104,(10,0,7),"Degree true"),
}
for product, (field, param_id, raw, unit) in WAVE_PRODUCTS.items():
    PARAMETERS[product] = Parameter((field,), param_id, "instant", 0)
WAVE_CODES = {field: raw for field, _, raw, _ in WAVE_PRODUCTS.values()}

# DWD native wave products use meanSea level 0. Shared product IDs retain
# their physical meaning, but field identity depends on the selected model.
DWD_WAVE_PRODUCTS = {
    "wave_height_significant": (("swh","meanSea",0),140229,(10,0,3),"m"),
    "wave_energy_period": (("mwp","meanSea",0),140232,(10,0,15),"s"),
    "wave_mean_direction": (("mwd","meanSea",0),140230,(10,0,14),"Degree true"),
    "wind_wave_height": (("shww","meanSea",0),140234,(10,0,5),"m"),
    "wind_wave_mean_period": (("mpww","meanSea",0),140236,(10,0,6),"s"),
    "wind_wave_peak_period": (("pp1dw","meanSea",0),140135,(10,0,35),"s"),
    "wind_wave_direction": (("wvdir","meanSea",0),260232,(10,0,4),"Degree true"),
    "swell_total_height": (("shts","meanSea",0),140237,(10,0,8),"m"),
    "swell_total_mean_period": (("mpts","meanSea",0),140239,(10,0,9),"s"),
    "swell_total_peak_period": (("pp1ds","meanSea",0),140136,(10,0,36),"s"),
    "swell_total_direction": (("swdir","meanSea",0),3104,(10,0,7),"Degree true"),
}
DWD_FIELDS = {}
for product, (field, param_id, raw, unit) in DWD_WAVE_PRODUCTS.items():
    spec = Parameter((field,), param_id, "instant", 0)
    DWD_FIELDS[product] = spec.fields
    PARAMETERS.setdefault(product, spec)
    WAVE_CODES[field] = raw

# MFWAM standard GRIB2 identities were checked against the native France
# package. Its combined mean period is not promised to be DWD Tm-10.
MFWAM_WAVE_PRODUCTS = {
    p: DWD_WAVE_PRODUCTS[p] for p in (
        "wave_height_significant","wave_mean_direction","wind_wave_height",
        "wind_wave_mean_period","wind_wave_direction","swell_total_height",
        "swell_total_mean_period","swell_total_direction")
}
MFWAM_WAVE_PRODUCTS.update({
    "wave_mean_period": (("mwp","meanSea",0),140232,(10,0,15),"s"),
    "wave_peak_period": (("pp1d","meanSea",0),140231,(10,0,34),"s"),
})
MFWAM_FIELDS = {}
for product, (field, param_id, raw, unit) in MFWAM_WAVE_PRODUCTS.items():
    spec = Parameter((field,), param_id, "instant", 0)
    MFWAM_FIELDS[product] = spec.fields
    PARAMETERS.setdefault(product, spec)
    WAVE_CODES[field] = raw

FIELDS = {name: product.fields for name,product in PARAMETERS.items()}
STATISTICS = {field: product for product in PARAMETERS.values()
              if product.step_type is not None for field in product.fields}


for product, (field, param_id, raw, unit) in DWD_WAVE_PRODUCTS.items():
    STATISTICS[field] = Parameter((field,),param_id,"instant",0)

def fields_for_model(model):
    name = model.strip().upper() if isinstance(model,str) else ""
    if name in ("MFWAM-GLOB01","MFWAM-FRANCE"):
        return MFWAM_FIELDS
    # Mean vs energy period share a raw code; never infer both from one field.
    fields = {p:f for p,f in FIELDS.items() if p != "wave_mean_period"}
    if name in ("GWAM","EWAM"):
        return {**fields, **DWD_FIELDS}
    return fields

def matches_statistics(field, param_id, step_type, start_step, end_step, step_units):
    """ecCodes steps in hours (unit code 1); check actual statistical window."""
    product = STATISTICS.get(field)
    if product is None:
        return True
    try:
        return (int(param_id) == product.param_id and step_type == product.step_type
                and int(step_units) == 1
                and float(end_step)-float(start_step) == product.interval_hours)
    except (ValueError,TypeError):
        return False


# Units as decoded from the verified source fixtures; no implicit conversion.
UNITS = {
    ("gust","surface",0): {"m s**-1"},
    ("max_i10fg","heightAboveGround",10): {"m s**-1"},
    ("2t","heightAboveGround",2): {"K"},
    ("cape","surface",0): {"J kg**-1"},
    ("CAPE_ML","unknown",0): {"J kg-1"},
}

UNITS.update({field: {unit} for field, _, _, unit in WAVE_PRODUCTS.values()})

UNITS.update({field: {unit} for field, _, _, unit in DWD_WAVE_PRODUCTS.values()})

def matches_units(field, units):
    return field not in UNITS or units in UNITS[field]

UNITS.update({field: {unit} for field, _, _, unit in MFWAM_WAVE_PRODUCTS.values()})

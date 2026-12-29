# WS3-13A-1/2 — On-demand acquisition boundary and first NOAA GFS adapter

This increment adds a source-neutral AcquisitionBackend implementing the existing
`fulfil(request, output)` contract and a bounded exact-subset cache, plus the first
standalone NOAA GFS acquisition source. Existing prepared local file and optional
Signal K backends and all running provider processes are unchanged. The standalone
CLI is the first live-data gate; subsequent work connects this backend to the
restricted native LXMF provider and advertises acquisition-specific capabilities
without implying that particular cycles or files are already available.

## Initial acquisition scope

- NOAA NOMADS GFS 0.25-degree regular grid; 10-m U/V wind and mean sea-level pressure.
- Regional non-wrapping bounds exactly aligned with the native grid. No interpolation,
  implicit bounding-box rounding, antimeridian support or model substitution.
- Forecast starts at the next compatible UTC hour; step intervals divisible by 3
  use the next UTC 3-hour boundary. Preserve requested duration and interval.
  Hourly forecast files through f120, then 3-hourly through f384. No unavailable
  time step is silently omitted.
- Select candidate cycles using a conservative four-hour publication lag, then
  older GFS cycles within 24 hours only if NOAA responds with 404. Fetch the
  last requested valid time first to avoid partial acquisition of incomplete runs.
  HTTP failures other than 404 fail explicitly. No unsupported model substitution.
- Maximum 25 valid times and 29 HTTP fetches per job, with a 10-second pause
  between fetches, bounded reads, fixed HTTPS source, no redirects and a 30-second
  socket timeout. Enforce the caller's byte budget for the complete file.
- Validate GRIB2 framing, exact message inventory, native grid, geographic
  coverage, run, every forecast timestamp and SHA-256 using the existing
  provider-independent ecCodes verifier before delivering any complete result.
- Cache exactly matching validated subsets by acquisition source, model run,
  requested native grid, fields and valid times, independent of request ID.
  Revalidate cached bytes before reuse. Default limit 64 entries/64 MiB of
  encoded cache records; atomic per-entry write, oldest-write eviction.
  Use a private, single-writer cache directory. This is not a full-cycle archive,
  general-purpose spatial-subset cache, or distributed cache. Reuse across
  overlapping but nonidentical subsets is deferred.
- The response source version identifies the exact acquired subset and its bytes,
  not a fabricated checksum of the entire global NOAA dataset. Each response
  distinguishes fresh acquisition from cache reuse.
- A source publishes no additional network advertisement in this increment;
  dynamic provider capability reporting follows the standalone proof. Existing
  Reticulum/LXMF and weather request wire formats remain unchanged.

## Usage (Linux, ecCodes tools already installed)

```bash
python3 -m unittest discover -s tests/maritime -p test_weather_acquisition.py -v
OUT="$(mktemp -d "$HOME/omcn/fixtures/grib2/ws313-gfs-XXXXXX")"
python3 services/maritime/weather_gfs.py \
    --cache "$HOME/omcn/nodes/ws313-gfs-cache" \
    --bounds -5 46 -4.5 46.5 --hours 1 --step 1 \
    --max-bytes 65536 --output "$OUT/gfs.grib2"
```

The independent command prints the verified manifest and writes a GRIB2 file and
sidecar into a fresh output directory; no LXMF traffic or Core changes. A
subsequent identical plan may reuse the exact subset from cache, provided the
model run and all forecast times remain applicable. The mock unit tests exercise
orchestration with synthetic GRIB framing and are not meteorological validation.
The live CLI requires ecCodes and successful source access.

## Source documentation

- NOAA NOMADS GRIB Filter Help:
  https://nomads.ncep.noaa.gov/info.php?page=gribfilter
- NOAA NCEP GFS product inventory:
  https://www.nco.ncep.noaa.gov/pmb/products/gfs/
- NOAA NCEP GFS NOMADS product inventory and time intervals:
  https://www.nco.ncep.noaa.gov/pmb/products/gfs/nomads/
- Official NOMADS filter example:
  https://nomads.ncep.noaa.gov/info.php?page=opendap_grib_migration

Operational use should review agency access/redistribution terms, source
availability, provider resource limits and failure handling. Do not equate
native grid checks with accuracy of the meteorological forecast.

### Native provider mode

Use the existing provider with a dedicated private state directory and unused loopback
port: `weather_provider.py --state PATH --port 18427 --service-name "NOAA GFS On Demand" --allow CLIENT_LXMF gfs`.
The cache is state-local. Existing local and Signal K modes remain independent.

A manually requested capability reply reports `inventory: "on_demand"`, an empty
`datasets` array and source constraints in `sources`. It performs no upstream
lookup and does not advertise an invented run, valid time or file size. The client
reports these constraints as advisory, never as a prepared forecast. The user
selects a provider and sends the forecast request explicitly. Only then can the
provider fetch the requested subset. Model, grid and bounds are not silently changed.

The development provider processes one job at a time; large acquisitions may delay
later jobs and announces. Production scheduling and multiple configured sources
are separate increments. No changes to Ratspeak Core or Signal K are required.

### DWD ICON-EU standalone gate

DWD v1 provides unstructured native GRIB2 fields at
`https://opendata.dwd.de/weather/nwp/v1/m/icon-eu/p/`.
The initial ICON-EU adapter accepts the previously measured grid UUID
832c1507fbc73eb384139890094d2c60 (768608 points); a change requires explicit
revalidation. CLAT/CLON and weather messages must match that grid. DWD
U_10M/V_10M are zonal/meridional components (ICON Model Tutorial 2025).
The requested 0.0625° output uses spherical nearest-neighbour mapping and
regular_ll packing; it is not the native grid. A maximum 10 km nearest-cell
distance rejects distant extrapolation but is not a full domain polygon test.
The output retains the original field/run/validity metadata and records input
hashes, grid UUID, method and maximum source distance on both fresh and cached
responses. Independent ecCodes validation remains mandatory.

Initial limits are 9 valid times, hourly steps within 48 hours of run, at most
40 HTTP requests, 4 MiB per native field, 128 MiB total native data per job,
plus the user-selected output budget. Probe recent 3-hour cycles with a
3-hour publication lag, falling back only on HTTP 404. A run that cannot
supply the complete selection fails without partial output or model substitution.
No production capability advertising or native provider CLI change in this
standalone gate. Dependencies: Python numpy, scipy, eccodes and grib_get
(use the existing system Python where these are installed).

### Native ICON-EU provider

After standalone acceptance, use the existing native provider with a separate
private state directory, an unused port (development example 18428), and the
`icon-eu` backend. The provider stays in the RNS virtual environment; the
explicit acquisition job alone invokes the fixed local system Python
`/usr/bin/python3` with the exact request via stdin, the state-local cache and
the provider-selected output path. A ten-minute deadline bounds this worker.
The provider verifies the returned GRIB2 independently before delivery.
Capability requests start no worker and fetch nothing. They describe the
regular-grid remapping and approximate source coordinate extent, not definite
availability or a complete coverage polygon. Existing GFS/local/Signal K
providers do not use the scientific subprocess. This remains a sequential
development service, not a production scheduler.

### Request usability
The selected provider's locally observed/saved name and exact address appear in
the forecast form. Selecting a provider takes the operator to that form;
provider names remain unverified labels. Reported grids are filtered by the
explicit model (or shown together for Auto), and choosing one explicitly sets
the numeric grid field; merely changing provider/model does not change it.
Manual entry remains available for unknown capabilities. Known incompatible
on-demand-only reported settings are blocked locally until corrected or
capabilities refreshed; prepared/catalogue mismatch acknowledgement remains
available because inventories can change. When an on-demand source reports
its exact grid, a nonaligned area may be expanded outward to full grid cells.
The original and proposed W/S/E/N bounds are shown before applying; no
clipping, wrapping or automatic area change. Applying sends nothing, and
existing map listeners display the applied coordinates. Source-extent and
grid-size limits are checked before offering application.

Known acquisition rejections now use fixed protocol codes (unsupported
model/grid/area/parameters/times, file limit, upstream unavailable, validation
failed). The client maps only allowlisted codes to local text and ignores
arbitrary provider error text. Unknown failures retain generic categories.
ICON worker returns fixed codes across its system-Python boundary; legacy
provider processes keep their existing behavior until deliberately restarted.

## Météo-France targeted WCS acquisition

AROME (regional native 0.025°) and ARPEGE (global native 0.1°) share an
independent API-key WCS adapter. Each provider instance chooses one source;
a future configured multi-source provider can reuse the same adapter. The
yacht never needs an API key, and capability discovery does not contact
Météo-France. Keys are read from owner-only ordinary files (0600, no
symlinks), never included in LXMF, catalogue URLs or logs. Keep each key
outside the repository. No OAuth2 renewal is required for valid API keys.

Both live catalogues and small native GRIB2 downloads were verified on
NUC2 (28 December 2026): model run 12:00Z, 18:00Z/19:00Z forecasts,
bounds [-5,46,-4.5,46.5] requested, wind components at 10 m and mean
sea-level pressure. AROME 21 x 21 grid (5046 bytes), ARPEGE 6 x 6
(1398 bytes). The adapter independently validates decoded bounds, grid,
field/level inventory, run, valid times, checksum, complete framing and
size before export. It does not remap or silently alter the request.

The first version advertises nominal source horizons 42 h and 102 h,
respectively, with a conservative nine-time limit. Actual regional
coverage and exact forecast availability depend on the upstream run;
neither the capability reply nor nominal horizon guarantees availability.
The adapter discovers the common run of every requested field dynamically,
limits fallback to three eligible runs of that same model, and reuses the
existing exact-subset cache after checking the catalogue. It requests a
single native field at a time; no partial response is published. Catalogue
and data downloads are bounded, credentials are sent in the apikey header,
and redirects are refused. Provider-level quota across different
applications or instances is not centrally coordinated.

Use distinct private state directories and free loopback ports:

```bash
python -u services/maritime/weather_provider.py \
  --state ~/omcn/nodes/ws313-arome-provider --port 18429 \
  --service-name "Meteo-France AROME On Demand" \
  --allow CLIENT_LXMF_HASH \
  arome --api-key-file ~/omcn/secrets/meteofrance-arome.key

python -u services/maritime/weather_provider.py \
  --state ~/omcn/nodes/ws313-arpege-provider --port 18430 \
  --service-name "Meteo-France ARPEGE On Demand" \
  --allow CLIENT_LXMF_HASH \
  arpege --api-key-file ~/omcn/secrets/meteofrance-arpege.key
```

These are separate processes; never start both in the same foreground
terminal. The GUI adds ARPEGE as a selectable model and handles decimal
0.025/0.1 grid alignment using numerical tolerance, without rounding
already aligned coordinates outward. Only explicitly accepted alignment
changes request coordinates.

## Configured multi-model provider (WS3-13A-5)

A single independent weather node can expose any nonempty subset of GFS,
ICON-EU, AROME and ARPEGE using one LXMF identity. Existing single-model
modes are unchanged. The configured source list is a versioned JSON file,
owned by the launching user with no group/other access (0600), outside
the repository. Example:

```json
{
  "version": 1,
  "sources": [
    {"model": "GFS"},
    {"model": "ICON-EU"},
    {"model": "AROME", "apiKeyFile": "~/omcn/secrets/meteofrance-arome.key"},
    {"model": "ARPEGE", "apiKeyFile": "~/omcn/secrets/meteofrance-arpege.key"}
  ]
}
```

Only listed model adapters are enabled. Duplicate models, unknown
properties, inline credentials, unrecognised models and missing/bad
credential files are rejected at startup. Absolute paths or paths using
the home-directory prefix are accepted for API key files. Neither the
configuration nor keys are sent to the yacht.

```bash
python -u services/maritime/weather_provider.py \
  --state ~/omcn/nodes/ws313-multi-provider --port 18431 \
  --service-name "OMCN Multi-Model Weather" \
  --allow CLIENT_LXMF_HASH \
  multi --config ~/omcn/nodes/ws313-multi-sources.json
```

Capabilities use the existing on-demand product and list the configured
models with each model's grid, fields and source constraints. They add
an optional `requiresModel: true` flag. The current client displays
“Select forecast model…” instead of Auto when this flag is present,
and blocks the request until an explicit model is selected. An older
client may send Auto, but the provider then responds with the bounded
`model_required` error, not a forecast. An unsupported model is rejected.
No upstream model is selected or contacted during capability lookup.

Each manual request is dispatched only to the selected model's existing
adapter, which validates the exact requested grid, area, parameters, time
interval and size. Same-model run fallback remains supported inside
adapters. An unavailable source never triggers another model. ICON-EU retains
its isolated system Python scientific worker. Each configured model has
its own 64 MiB/64-entry cache (up to 256 MiB across four enabled models)
under the private state directory and existing single-writer provider lock.
Provider configuration is read on startup; restart that provider alone to
apply changes. No scheduling, automatic yacht requests, central gateway,
or quota coordination across multiple independent instances is introduced.

## Extensible parameter registry (WS3-13B-1)

The versioned registry in `weather_parameters.py` and mirrored client
`maritime_parameters.js` defines stable product identifiers, exact GRIB
fields/levels, display labels and, for new products, statistical semantics.
The client creates the checkboxes from the registry; new parameters are
unchecked by default. Reported model-specific capability support controls
availability. A checked field that becomes unsupported remains checked
with an explicit warning so the operator can uncheck it; no implicit
parameter removal, substitution or addition occurs.

| Stable request parameter | GRIB field | Validated sources |
|---|---|---|
| wind | 10u, 10v at 10 m | GFS, ICON-EU, AROME, ARPEGE |
| pressure | prmsl meanSea 0 | All four |
| gust_10m_1h_max | max_i10fg, heightAboveGround 10, paramId 237318, maximum over preceding hour | AROME, ARPEGE |
| air_temperature_2m | 2t, heightAboveGround 2, paramId 167, instantaneous | ARPEGE |

A 3-hour request interval samples the preceding-hour maximum at each
requested validity time, not the maximum over the entire 3-hour interval.
The independent ecCodes decoder verifies parameter ID, statistical
operation, hour units and exact interval for the new fields. Legacy wind
and pressure retain the established validation and wire format. Météo-France
uses the verified WCS coverage identifiers and only advertises supported
products; other adapters reject an unimplemented product. Longer
forecast ranges remain subject to actual upstream availability.

NUC2 diagnostic for 28 Dec 2026 run 12:00Z, 19:00Z validity:
both Météo-France gust files reported max_i10fg / 237318 / max steps 6–7;
ARPEGE reported 2t / 167 / instant 7–7. AROME 2m temperature was not
returned for that query. The CAPE WCS file decoded as unknown / 0, so no
CAPE mapping or units are asserted or exposed yet. The surface temperature
candidate returned t / 130 / surface 0 / K, not an identified sea surface
temperature product, so it is not exposed as SST. Further identification
is needed before those products can be advertised. No change to existing
GRIB2 bytes, native export, Signal K, or Core is required for these additions.

### WS3-13B-02 — expanded atmospheric products

GFS: instantaneous surface gust (gust/260065), 2 m air temperature
(2t/167), and surface-based CAPE (cape/59). ICON-EU: preceding-hour
maximum 10 m gust (max_i10fg/237318), 2 m air temperature, and mean-layer
CAPE (CAPE_ML/500153; DWD ML fixed-surface code, ecCodes level unknown).
All identified on live source GRIBs. Preserve exact original field
identity, statistical window and units. Do not equate GFS gust with the
one-hour maximum or surface CAPE with mean-layer CAPE.
French CAPE remains disabled (lfpw 0/7/200 decodes unknown); AROME 2 m
temperature is not advertised. Existing French gust and ARPEGE temperature
remain supported. No SST inferred from generic surface data.

GFS uses separate level-filter groups (legacy wind/pressure, surface
gust/CAPE, 2 m temperature), preventing NOMADS cross-product retrieval.
The 25-group-request budget is applied before acquisition: e.g. all
fields allow eight valid times; legacy wind/pressure retains 25.
ICON-EU retains a 40-fetch budget including two coordinate messages;
e.g. all six fields allow six valid times. Both adapters retain byte
limits and explicit failure instead of silently reducing the request.
The general advertised maxTimes is an upper bound; combined selections
may hit the source job budget earlier. Native delivery/ICON remapping of
the new products still requires a real acquisition check.

### WS3-13C-1 — NOAA GFS-Wave

Explicit independent model GFS-WAVE, NOAA global 0.25 degree product.
The nine supported products are the observed combined significant
height, primary wave mean period, primary wave direction, wind-wave
height/mean period/direction, and first swell partition height/mean
period/direction. Preserve source-specific raw codes, ecCodes parameter
IDs, level 1 (surface or orderedSequenceData), instantaneous forecast
step, and units; primary wave period is not silently relabelled as peak
or combined mean. Swell sequence 1 is not relabelled total swell.

The first live probe (-10,38,-8,39) returned a 0.25 degree regular_ll
8x5 grid ending at -8.25 longitude, with 21 or 38 missing points
depending on field. The adapter extends the upstream eastern filter
by one native column to compensate for the observed exclusive edge;
requested bounds are not altered and final decoding must match them
exactly. Verify corrected endpoint in a standalone live test before
deployment. Native data are not remapped or repacked. The provider
verifies raw wave codes, statistics, units, grid, bitmap/point/missing
counts and valid-value ranges; all-missing partitions are retained,
not replaced with zeros. Original bytes are preserved in cache/output.

Same bounded NOMADS HTTP fetcher and cadence as atmospheric GFS,
separate model identity and cache. Up to 25 valid times, hourly
through 120 h then 3-hourly through 384 h, subject to actual published
runs and output byte budget; no antimeridian regions. Optional
gfs-wave standalone provider mode or add {"model":"GFS-WAVE"} to the
private multi-model configuration only after standalone acceptance.
UI filters unselected unavailable parameters, but preserves an
explicitly checked unsupported parameter until the operator unchecks
it. No automatic requests or model/parameter substitution.

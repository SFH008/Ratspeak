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

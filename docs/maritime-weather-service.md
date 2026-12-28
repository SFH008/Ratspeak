# WS3 — Weather service increment (2026-12-27)

## Status

* Native Ratspeak-to-LXMF request and fixture attachment interoperability: passed.
* Live Signal K AROME subset export: passed independently on NUC2. The
  10,416-byte GRIB2 contained 30 messages (15 fields at two forecast times)
  on an 11 x 11 grid; SHA-256 matched the catalogue. Test bounds:
  [-5, 46, -4.75, 46.25]; model run 2026-12-27 12:00 UTC.
* Automated local export adapter: live PASS on NUC2 using AROME run
  2026-12-27 15:00 UTC. Request 93c7d6af2d724166bc1438dbf8999832:
  2,121 bytes, six messages (10u, 10v, prmsl at 20:00 and 21:00 UTC),
  exact 0.025-degree grid, SHA-256
  189ac8d5bafc5c4d7223ee00e78aa1815792be09dbab47387cb5c78ea905ae87.
* Automatic dataset selection: implemented and unit-tested; live automatic
  selection remains an acceptance gate.
* Native provider receive/reply integration, authenticated automatic client
  import, persistent request lifecycle and dashboard presentation: pending.

## Architecture

A service-capable Reticulum node can obtain and subset weather data through
its existing Signal K installation. Ratspeak carries the application request
and a standard LXMF file attachment; the same path can use any compatible
Reticulum interface. Signal K is not mandatory for receiving vessels, and
there is no fixed shore gateway or dedicated HF protocol.

The adapter uses the existing downloader, catalogue and GRIB processor
rather than duplicating their functionality. It validates one explicitly
selected original forecast, submits a version-bound export request, polls
the job, enforces the requested byte budget, verifies the asset SHA-256,
and checks the actual GRIB2 fields, reference run, coverage, grid spacing,
and time inventory with ecCodes. Only validated files are published locally.
The result is a provisional request-correlated response manifest suitable
for the next LXMF service increment.

The backend accepts local input only in this increment. A future native
LXMF listener must positively validate the request signature and sender,
limit resource use, enforce request expiry and duplicate handling, and
return the GRIB2 file and manifest using native LXMF. The Core client
still needs positive signature evidence before automatic import.
No network listener, automatic requests, or changes to installed Signal K
plugins are introduced.

## Initial support and limitations

* Automatic selection defaults to the newest suitable original downloader
  dataset. The catalogue summary map is read on each request; version-bound
  detail supplies the actual forecast times. A 404 triggers one refresh.
  Original datasets are currently sourced from signalk-grib-downloader only.
  An explicit dataset ID remains an operator/testing override.
* Selection checks geographic coverage, time availability, cadence and
  advertised field support; unadvertised field details, resolution and byte
  budget are enforced on the actual export. Incompatibility can trigger an
  older candidate (at most five export attempts); checksum or provenance
  failures are not bypassed. AROME is the only live-validated model so far.
  No resampling, automatic relaxation or global model-quality ranking.
* Grid-aligned non-antimeridian bounding boxes; no resampling; wind (10u,
  10v) and mean sea level pressure (prmsl).
* Select the next available future valid time; horizon includes both
  beginning and ending forecasts. A provisional 24-hour source-run age
  limit and 16 MiB local response safety ceiling are implementation
  defaults, not Reticulum or HF limits.
* The byte budget applies to the downloaded GRIB2 attachment, not LXMF
  overhead or the upstream export worker's resource cost. Rejected requests
  are not silently expanded or degraded.
* Requires Python 3 and ecCodes grib_get. On Debian the shipped definitions
  path is selected when present; no global configuration is changed.
* Keep the operator's Signal K write token outside the repository. No token
  is transmitted in an LXMF request or response.

API references:
- [Forecast Dataset Provider v0.4.1 export API](https://github.com/macjl/signalk-forecast-dataset-provider/blob/v0.4.1/docs/grib-export-alpha.md)
- [GRIB Processor v0.1.3](https://github.com/macjl/signalk-grib-processor/tree/v0.1.3)
- [Signal K GRIB Downloader](https://github.com/macjl/signalk-grib-downloader)

## Portable GRIB2 files (approved requirement)

The validated individual GRIB2 file is already saved with its original
binary representation outside Signal K when the caller provides an output
path. It remains usable after the temporary catalogue export expires.
The response manifest carries the source ID/version, model, run, bounds,
forecast times, requested field list, resolution, byte size and SHA-256.

The Ratspeak user interface shall additionally support persistent received
weather files, local browsing, explicit Save as / Download, and reopening or
exporting files without a live Signal K connection. The recipient must be able
to use the original .grib2 bytes with external compatible navigation and
weather applications, without a proprietary wrapper. Preserve metadata,
verify correlation and integrity, then reuse native LXMF attachment storage
and retrieval rather than creating a second transfer mechanism. File export
in the desktop/mobile UI is pending; the current local CLI already saves raw
portable bytes at the selected path. Authentication and safe file-name/path
handling remain required for the native response workflow.

## Acceptance

Run `python3 -m unittest discover -s tests/maritime -v` and
`node --test tests/dashboard/test_maritime*.js`. For live acquisition,
invoke `python3 services/maritime/weather_signalk.py --help` and use the
operator's token file, a sample or actual request, and a unique output
path. Omit --dataset-id for automatic selection. Twelve backend tests
and eleven existing maritime tests passed in the development workspace. Backend tests mock
catalogue and decoder outputs; they do not prove live compatibility.

Next: validate automatic discovery live; then connect the validated export function to the native LXMF provider
from the successful interop test and validate a real request and freshly
generated attachment end-to-end before adding the dashboard workflow.

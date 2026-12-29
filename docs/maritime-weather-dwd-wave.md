# WS3-13C-2A DWD wave acquisition boundary

Source gate only, independent of the messenger and Core. GWAM and EWAM share
a native regular-grid crop implementation; longitude and latitude grid
increments are independent. DWD total swell differs from GFS-WAVE sequence 1.
TM10 is the energy period (despite the generic ecCodes name mwp).

The standalone command can read already retrieved native lead-003 fixtures
or fetch an explicitly designated DWD run and lead(s) directly. It validates
source field codes, scan, timestamps and geometry, then crops native nodes,
preserves missing-value bitmaps, and independently decodes the repacked
bytes to verify the selected values (absolute tolerance 0.0002). A tiny
direction overshoot observed in source packing is retained, not clamped.
All output is bounded and saved under a new name. The sidecar is deliberately
a source-subset manifest, not an accepted LXMF response. Do not configure a
provider until the common protocol and client support both grid axes and
model-specific native field mappings. Existing models remain unchanged.

On NUC2 run with /usr/bin/python3 (ecCodes and NumPy).

## GWAM provider integration (WS3-13C-02B)

GWAM is served by an explicitly configured multi-model provider using the
existing v1 square-grid request. Native crop at 0.25°; 3-hour forecast times,
up to 174 forecast hours from source run; maximum 11 valid times and 32
field/time downloads per candidate. Two recent candidate runs are considered;
no substitution by another model. The exact crop cache is private to GWAM.
The scientific worker uses Debian system Python. The native provider validates
the correlated manifest and independently decodes GRIB2 before delivery.
Shared physical products use their model-specific native level; the DWD total
swell is distinct from NOAA swell partition 1. DWD TM10 is energy period.

EWAM remains an independently validated native crop source but is not advertised
or accepted as a multi-model source until the two-axis grid contract is supported
through the request, reply, library and optional external publishing boundaries.
No Core change, automatic yacht request, or Signal K dependency is introduced.

## EWAM provider integration (WS3-13C-02C)

EWAM is enabled explicitly in the multi-model configuration. Its native
regional extent is W -10.5, S 30, E 42, N 66. Native increments are 0.1°
longitude and 0.05° latitude. Hourly valid times up to 78 h from the source
run, 11 valid times per request and 32 field/time downloads per candidate
run. The source crop and common decoder both check the actual axis increments
and dimensions. Missing masks and DWD native field identities are retained.
The exact-subset cache is model-specific.

Version 1 adds an exclusive alternative to the existing square-grid scalar:
`"gridResolutionDegrees":{"longitude":0.1,"latitude":0.05}`.
For EWAM the request, capability, response and saved library manifest use this
object and omit `resolutionDegrees`. Both representations together are
invalid. Other existing models retain their unchanged scalar wire format.
Explicit EWAM selection is required. Older clients must be updated before
the provider advertises EWAM; they may reject the expanded capability reply.
No interpolation or grid substitution is permitted.

The request UI displays both increments, aligns each geographic axis
independently, and deselects unsupported parameters when a reported model
is selected. The native desktop library retains the two-axis manifest;
verified GRIB2 files remain exportable for external use. Signal K forecast
catalogue import/export via the existing scalar contract is explicitly
rejected for EWAM until the external contract is validated for two axes.
This does not prevent native GRIB2 delivery or saving.

Migration readiness: source, exact crop, independent validation, request
protocol and optional Signal K adapter remain independent of Ratspeak Core.
No changes to Core or automated transmission from the yacht.

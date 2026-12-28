# WS3-08 — Independent weather provider (development)

Ratspeak is a native LXMF client, not a Signal K client. A provider receives a
version-1 weather request, selects/generates an exact GRIB2 forecast through a
backend, validates it and answers the original LXMF source. The transport is
Reticulum; no bearer is part of the service contract. Signal K is optional.
No fixed central provider, internet connection or Signal K installation is
required on a requesting vessel.

## Development service

Run in the existing OMCN Python environment (RNS, LXMF, ecCodes grib_get).
Use a new private state directory and the actual test client's LXMF address.
For example, from the repository root:

    ~/omcn/.venv/bin/python -u services/maritime/weather_provider.py \
      --state ~/omcn/nodes/ws3-weather-provider --allow CLIENT_HASH \
      local --directory /path/to/forecast-pairs

Alternatively select the optional Signal K adapter:

    ~/omcn/.venv/bin/python -u services/maritime/weather_provider.py \
      --state ~/omcn/nodes/ws3-weather-provider --allow CLIENT_HASH \
      signalk --token-file ~/omcn/secrets/signalk-weather.token

The state directory retains the identity, request ledger and exported forecasts.
Only a dedicated TCP server on 127.0.0.1:18425 is configured. Keep the test
Ratspeak Core disconnected from public networks and configure only the matching
local TCP client. This is a development contact, not a public service or a
complete network sandbox. No production transport configuration is changed.
The provider prints its LXMF destination for entry in the Weather page.

## Local backend

Place operator-prepared GRIB2 files and JSON sidecars in the directory.
Sidecars use the same response metadata as the network response, including
type, version, request_id (replaced per request), model, run, source_id,
source_version (SHA256 identifying the source version), bounds (west, south,
east, north), forecast_times (UTC), fields (sorted triples of shortName,
typeOfLevel, level), resolutionDegrees, message_count, size, sha256 and filename.
Only ordinary filenames ending in .grib2 in that directory are accepted.
The file must exactly match the request and its metadata. Latest compatible
model run is preferred. No external API or Signal K is used.

The local adapter currently serves prepared exact subsets, rather than
automatically downloading, cropping or resampling global model datasets.
Signal K can perform live selection and subsetting when selected. Both
adapters return ordinary standalone GRIB2 files and undergo the same final
validation. Current field scope is 10 m wind and mean sea-level pressure.
Antimeridian-spanning requests are rejected at this development boundary.

## Limits and behaviour

Only signature-validated requests from explicitly allowed LXMF source
destinations are processed. Eight waiting jobs, one active job, 128 persistent
request records and a default 1 MiB per reply are allowed. The model run
must be no more than 24 hours old, and requested forecast times must not be
in the past at selection. Exact grid, fields, times, size, framing and SHA256
are checked. There is no automatic reduction of requested content.
The ledger suppresses duplicate requests, including across restart; conflicting
IDs are refused. Unconfirmed delivery or interrupted processing requires
operator review; automatic durable retry is not implemented. A full ledger
requires operator intervention. No unrestricted production access is enabled.

## Acceptance

Run Python and dashboard unit tests, then test a real signed request through
Ratspeak's Weather screen, inspect the provider log, receive the correlated
reply, save the GRIB2 file and independently verify checksum and ecCodes
inventory. Repeat with the local backend and Signal K absent. Also check
a correlated error and clean shutdown. Unit tests use mocked native messaging
and GRIB decoding; they do not prove live runtime interoperability.

## WS3-09 model selection and comparison

The Weather page has a forecast-model menu: Auto, GFS, ICON (global),
ICON-EU, ICON-D2, AROME and ECMWF IFS. These are selection preferences,
not a promise that a provider currently has each model. In version 1,
the optional weather.model string names exactly one model. Omission (or
Auto) retains the legacy automatic selection. Names match provider metadata
case-insensitively; regional models are distinct, and no model substitution
or grid/time resampling is allowed. Older providers may reject the new field;
no fallback retry silently removes the preference.

Compare forecasts by submitting separate explicitly selected requests,
optionally to different providers. The actual model, model run and valid
times are visible in history; exported filenames include the model, run and
request ID. Matching model metadata does not independently prove a source's
meteorological provenance. Native live validation and normal desktop export
remain separate acceptance gates. Automatic model capability discovery,
aligned start-time selection and graphical ensemble comparison are future work.

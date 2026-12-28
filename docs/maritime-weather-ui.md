# WS3-06 — Maritime weather interface

A dedicated Weather view in the existing desktop sidebar and mobile menu.
Native LXMF requests use Core's current identity and existing send command with
automatic delivery-method selection. No transport-specific configuration is
added. The initial UX uses a manually entered provider LXMF address, bounding
box, wind and mean sea-level pressure, forecast horizon, cadence, grid
resolution and a maximum attachment size.

The browser reads existing native conversation history on explicit Refresh.
Only responses with a matching outbound request, expected source and
destination, compatible manifest and a single available attachment are
shown. The response is not a trusted forecast merely because those checks
pass. Core 1.0.3 does not expose independently validated receive-side signature
evidence through this API. A user must acknowledge that limitation before
manually saving. There is no automatic file import. On save, stored bytes are
checked against the manifest size, SHA-256, GRIB2 edition/framing and message
count; this is not full meteorological decoding or verification of authenticity.
The verified bytes are passed to Ratspeak's existing save helper, with the
manifest filename. The Save helper's actual platform behavior still needs
desktop/mobile runtime validation.

The initial Signal K backend selects a fresh compatible original dataset and
requires exact supported grid/cadence and non-antimeridian range. The UI
does not invent support for additional parameters. The 64 KiB default is an
editable convenience, not an HF constraint. Core history may be paginated;
this screen reports only returned history, not every request ever made.
Retry after a transport/IPC error uses the same prepared client message ID
while the screen process remains alive. It does not claim delivery, retry
automatically, or implement a durable outbox. Explicit provider configuration,
a persistent service with authorization, request lifecycle/error handling,
service discovery and real signature evidence remain future work.

## Test status

- WS3-05 live end-to-end isolated Ratspeak Core to LXMF provider to real
  Signal K forecast generation and back: PASS (NUC2 report
  weather-live-1798400860712877472/report.json).
- WS3-06 unit checks: request correlation, negative cases, framing/digest,
  passive mounting and repeatable retry ID.
- Full application build, native GUI smoke test and UI live send/receive/save
  remain to be verified on NUC2. The browser test environment lacked a working
  Chromium executable; no screenshot or on-device UI success is claimed.

The service is network-oriented: HF remains only one possible Reticulum
carrier. No Signal K instance is required on the receiving client to save a
GRIB2 file for use in external tools.

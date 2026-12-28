# WS3 — Live weather end-to-end acceptance

## Status (2026-12-27)

- Live automated Signal K export: PASS.
- Automatic source selection: live PASS on NUC2 after WS3-04.
- Native Ratspeak-to-Python LXMF request and fixture reply: prior PASS.
- Combined live request/response: test harness implemented; execution on
  NUC2 pending. No production service or UI is enabled by this test.

## Test design

Run from the normal NUC2 environment (where Signal K is available).
The runner launches the previously initialized, dedicated ws3-core-*
profile in a loopback-only network namespace with a native Python
RNS/LXMF provider. The provider verifies the expected sender,
destination, request signature, correlation and request content.
A private, one-shot filesystem handoff lets a host-side worker call the
existing automatic Signal K export adapter; no Signal K credentials are
put into the LXMF messages. The worker produces a validated native GRIB2
file and response manifest. The test provider uses native LXMF direct
delivery and file attachment fields to return the generated file.

The client retrieves the stored attachment using existing Core file
metadata/chunk calls and writes a separate received-forecast.grib2
file in the test directory. Both the provider and recovered client file
are checked for matching byte count/hash, forecast times, bounds, fields,
model reference time and actual decoded GRIB2 content. The native
attachment is the only data path back to the client under test.

The test host has access to both file copies for independent comparison.
Core does not expose general positive receive-side signature evidence.
This is isolated transport/content acceptance, not proof of trusted
automatic client import, production authorization or persistent
service delivery. Production must expose verified signature state and
handle durable requests, expiry, retry and deduplication separately.

Requirements: dedicated initialized Core test profile (stopped before
the test), local token file, NUC2 Python environment with RNS/LXMF,
Node, ecCodes, iproute2 and user network namespace support. No
production Reticulum interface or daemon settings are changed.
Successful runs retain the standalone received GRIB2 and report.json.

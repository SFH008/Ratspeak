# Maritime services — first implementation increment

Baseline: Ratspeak 2.0.3, Ratspeak Core 1.0.3. Development branch: feature/maritime.

## Scope

Build Airmail3-equivalent user functionality on native Reticulum and LXMF,
not a replacement for their routing, identity or propagation mechanisms.
HF/PACTOR is one possible bearer, not a feature dependency. There is no
mandatory shore station, central maritime directory or weather server.
A service may be hosted by any suitable reachable node.

## First increment

- `dashboard/static/js/maritime.js` — isolated application-side service API.
  Explicit adapter injection, weather-provider discovery and validated
  GRIB2 request input (region, parameters, forecast, resolution, byte budget).
  Provider addresses are native LXMF delivery destination hashes, not MMSIs.
- `tests/dashboard/test_maritime.js` — local, network-free checks.
- No dashboard navigation, Core changes, IPC additions, RF operation,
  storage, wire encoding or live service integration in this increment.
  The module is not loaded by the shipped dashboard yet.

The adapter contract is local only: `discover(service)` returns providers
with destination hashes; `request(service, destination, input)` returns
the adapter's result. It does not imply delivery or weather availability.
The byte budget is a request constraint, not an enforced transfer limit yet.
Parameter naming, correlation, response validation, service discovery and
on-wire representation remain to be agreed against native LXMF facilities.

## Next increment

Inspect native Ratspeak send, receive, attachment and propagation APIs.
Define how weather request/response messages are correlated and discoverable,
including authenticity, freshness, expiry, byte budgets and offline handling.
Implement an adapter and a test service before connecting the UI.
Reuse the existing weather acquisition/subsetting capability where suitable,
using https://github.com/macjl/signalk-grib-downloader as the reference.
No HF-specific logic belongs in the maritime application module.

## Test

```sh
node tests/dashboard/test_maritime.js
```

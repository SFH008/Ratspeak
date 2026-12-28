# WS3-10A — Manual discovery and capabilities
Read Core's existing app-facing `api_get_peers_snapshot` only when the operator
chooses Find providers. Use peer `hash` (LXMF destination) and `last_seen` (epoch
seconds); do not substitute `identity_hash` or `first_seen`. The current snapshot
does not report hops, so no hop count is shown. `api_announces` is Core-restricted
for the Messenger client and must not be used. No Core changes or new permissions.
An explicitly configured provider name ("MARITIME/1 " prefix) is a candidate hint,
not proof of authorisation or current reachability. Existing development names are
legacy candidates. Manual saved addresses may be included without last-seen data.
No background polling, request fan-out, automatic selection or downloads.
On operator action send a signed normal LXMF capability request, with a unique
request ID, to the selected destination. The existing restricted provider allowlist
and ledger apply. Response is product-neutral (services array); weather GRIB2
inventory is first. Prepared-file metadata and Signal K catalogue summaries are
distinct: neither guarantees fulfilment; normal exact file validation still applies.
No private URLs or credentials are returned. Catalogue output exposes model, extent,
run and time range; grid and parameter details only when known.
Use --service-name "Atlantic Weather" on provider startup to opt into marked
announcements. The existing test-only announcement repetition remains unchanged.
Core routing unchanged. No UI wiring yet; next increment correlates native replies,
labels observed state and renders manual selection. Outbound authentication on the
provider verified via native LXMF; client-side signature evidence still pending.

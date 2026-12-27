# WS3 — Native LXMF integration assessment (2026-12-27)

Baseline: Ratspeak 2.0.3, maritime commit 10f9e7d24f831fb7a8970df6e46b5c157479a0db;
Core 1.0.3, commit 7ed92fb3848dc098b5dd7356a891d4ecb8b76643.

## Reuse decisions

| Capability | Existing implementation | Decision |
|---|---|---|
| Outbound | send_lxmf_message / SendLxmfArgs | Reuse with native delivery destination, origin identity fence, stable client ID and Auto delivery by default. |
| Files | begin_attachment_stage, append_attachment_stage, send_lxmf_with_staged_attachment | Reuse native file attachment FIELD_FILE_ATTACHMENTS (0x05); no custom transfer. |
| Receive | lxmf_message, get_conversation, api_conversation | Existing chat/store interface; not yet sufficient for authenticated automated processing. |
| File retrieval | api_file_metadata, api_file_read_chunk, api_lxmf_limits | Reuse bounded reads and respect current host/propagation limits. |
| Offline | native outbound queue, auto/direct/propagated preferences, retry_lxmf_message, sync_propagation | Reuse native behaviour; queued, deposited and delivered are different states. |
| Discovery | normal LXMF delivery announcements, peer snapshot, known Ratspeak capabilities | Start with explicitly configured providers. Dynamic weather capability discovery needs a separate design; a general peer or propagation node is not automatically a provider. |

Sources (pinned):
- [Ratspeak message and attachment submission](https://github.com/SFH008/Ratspeak/blob/10f9e7d24f831fb7a8970df6e46b5c157479a0db/dashboard/static/js/lxmf.js#L4919-L5227)
- [Core messaging contracts](https://github.com/ratspeak/ratspeak-core/blob/7ed92fb3848dc098b5dd7356a891d4ecb8b76643/crates/ratspeak-api/src/messaging.rs)
- [Core messaging commands](https://github.com/ratspeak/ratspeak-core/blob/7ed92fb3848dc098b5dd7356a891d4ecb8b76643/crates/ratspeak-host/src/commands/messaging.rs)
- [Core announce capabilities](https://github.com/ratspeak/ratspeak-core/blob/7ed92fb3848dc098b5dd7356a891d4ecb8b76643/crates/ratspeak-runtime/src/lxmf.rs#L283-L360)
- [Core propagated admission](https://github.com/ratspeak/ratspeak-core/blob/7ed92fb3848dc098b5dd7356a891d4ecb8b76643/crates/ratspeak-runtime/src/inbound_admission.rs#L1425-L1445)

## Authentication gate

The propagated admission path verifies signatures when a source public key
is known, rejects failed verification, and can project ordinary chat when the
key is unavailable. The dashboard InboundMessage and stored Message contracts
do not expose a general signature verification state. A source hash or received
state alone is therefore not adequate for trusted automatic weather processing.

Do not automatically act on chat content, requests, response metadata or
attachments without positive signature evidence, expected sender/destination
and request correlation. A provider can implement this check directly using
native LXMF receive APIs. For automatic Ratspeak imports, assess exposing
verified/unknown status (including durable replay/history) in Core, or a
separate verified receive service. No Core changes are made in this increment.
No trusted automated processing is enabled even if the provider is configured.

## Outbound prototype

maritime_lxmf.js adapts the existing maritime application client to the
actual Core send command. A provisional JSON application payload (not a new
transport or LXMF field) is carried inside ordinary LXMF content. It includes
type, version, request ID and the normalized weather request. A future real
provider must agree to this application format. Application request and
response expiry, model selection, time/run metadata and response manifest
remain to be specified before interoperability is frozen.

The injected native invoke function and active identity hash are required.
The caller supplies a unique cryptographically random 128-bit request ID
(encoded as 32 hex characters) per new logical request. The adapter's prepared
request can be explicitly retried in memory with the same client_msg_id after
an uncertain IPC send. It is not a persistent request queue. Only the Core
acceptance receipt is reported as queued; never delivered or forecast ready.
Identity changes require a newly configured adapter. Provider discovery in
this increment reads an explicit local list only.

The adapter is not yet loaded by the shipped dashboard; tests use mocked IPC.
No actual transmission, provider, response ingestion or network discovery has
been validated. No changes to RNS, LXMF or Core.

## Weather acquisition

Use [signalk-grib-downloader](https://github.com/macjl/signalk-grib-downloader)
as the reference for acquisition, model/run selection and geographic subsetting.
Its current README documents GFS server-side area subsetting and publication
to Forecast Dataset Provider, including version-bound assets and actual byte
length/SHA-256. A service node may use its local catalogue/cache or an existing
acquisition mechanism. Do not copy the full catalogue across LXMF by default.
Subset the requested data before sending; enforce declared response budget,
validate model/run/forecast freshness, GRIB2 framing/content and hash, then
return as a native LXMF attachment. No need for new weather download logic in
the Ratspeak UI, no mandatory Signal K installation on each receiving device.
This is application-service exchange over any available Reticulum path.

## Next acceptance milestone

Use the isolated NUC2 lab, not production network, for real native IPC send
from Ratspeak Core to a reference LXMF receiver. Validate a known sender's
signature and exact request contents, then direct and propagated delivery
as needed. Return one bounded real GRIB2 attachment from an independent
provider, verify original signature, sender, request ID, expiry, SHA-256,
and decode with ecCodes. Treat unverified source, mismatched request,
oversize or stale data as rejected, not successful. Avoid RF-specific tests
at this stage. Only then add UI and durable request state.

Local test command: `node --test tests/dashboard/test_maritime*.js`.

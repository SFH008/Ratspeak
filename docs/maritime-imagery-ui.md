# WS3-16E — Synthetic imagery workspace

Builds on accepted WS3-16D. Weather - Imagery now contains explicit provider
address, synthetic product, profile and byte limit, manual capabilities and
request actions, correlated conversation history, a shared viewer with fit,
actual pixels, zoom and scroll/drag, and a desktop offline catalogue. No
network action occurs on navigation or library refresh. Product remains
synthetic-europe only: no EUMETSAT distribution/advertisement, live source
selection, weather validity, automatic request, or radio operation.

Read capabilities from the manually specified provider, then submit only a
reported profile within its advertised byte limit. Capability evidence and
conversation history are bound to active identity and provider. An existing
WS3-16D terminal reply can be inspected without resending; errors or
conflicting responses do not enable verification. A fresh capability response
is needed before new UI requests. Recipient verifies metadata, attachment
size, SHA-256, lossless WebP framing and decoded dimensions in the viewer.
Decoded dimension verification is not independent source pixel equality
validation, and sender signature evidence is not exposed by the Core API.

Desktop Save to imagery library / Downloads uses the existing Core file
metadata/save bridge and independently validates the selected attachment
bytes, strict synthetic metadata, original budget and WebP framing in native
code. Saves under Downloads/Ratspeak/Imagery with provider, recipient and
request ID in the filename and a schema-1 JSON provenance sidecar. Exact
re-save is allowed; conflicts are rejected without overwriting. A partially
published image without sidecar is reported as unregistered; refresh library
after errors. The local list/read commands are independent of Core or provider
and verify all bytes again before opening. Library refresh is manual.
No deletion/import of arbitrary local files or publishing to third parties in
this increment. The saved WebP is already the external export artifact.
Mobile/browser may request and view but native persistent library/save requires
desktop. Migration-ready protocol remains independent of RS and Tauri.

## NUC2 acceptance

1. Apply patch; run node --test tests/dashboard/test_maritime*.js
2. Build the desktop with the existing cargo workflow. Native tests:
   cargo test --manifest-path src-tauri/Cargo.toml --lib maritime_imagery::tests
   (if the upstream crate is configured differently, run its normal desktop
   unit-test command with the filter maritime_imagery::tests).
   Rust compilation and VNC display are not verified in the scratch workspace.
3. Restart RatSpeak on the existing VNC display. No provider or Core restart
   is needed if the accepted --imagery-test provider remains connected.
4. Open Weather - Imagery, enter the existing multi-model provider address,
   Read replies. Open the already-received compact image from WS3-16D;
   verify generated-not-observed label and decoded dimensions, zoom/drag,
   recognise provider, save. Refresh library, open the same image locally.
5. Request capabilities, Read replies. Confirm all three reported profiles;
   submit a new (standard or detailed) synthetic request, Read replies and
   verify/save. One-byte budget should produce imagery_too_large, no viewer.
6. Restart desktop (and optionally disconnect provider interface if acceptable)
   and Refresh library. Verify locally with no provider request, compare sha256sum
   on saved file with received manifest. Verify duplicate save does not alter
   file or provenance. Confirm GRIB and synoptic controls still function.
7. Only then accept WS3-16E for synthetic scope. Live imagery redistribution,
   independently confirmed observation time, actual HF duration and standalone
   RatWeather migration remain separate gates. WS2 development follows.

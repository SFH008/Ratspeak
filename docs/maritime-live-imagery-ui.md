# WS3-16F-3 — Live imagery workspace and offline library

Builds on the existing WS3-16E synthetic workspace and WS3-16F-2 provider.
No provider, RatCore, wire protocol, new IPC command, Rust dependency or
network-routing change. Real and synthetic have separate capability and
request/response contracts. A correlated capability reply enables only its
reported products and profiles; the user explicitly selects product, profile
and byte budget and submits. No network request on navigation, viewing,
filtering, library refresh or offline open. Live standard ceiling 384 KiB,
synthetic standard 320 KiB. No automatic provider/product/profile substitution.
The older terminal-issued live requests can be opened from history without
requesting another image. Cross-family request ID collision, conflicting
capabilities/replies, unexpected metadata, errors and missing attachments fail
closed. Capability freshness is represented by reported timestamp, not a
guarantee that the product is currently available.

One viewer handles real and synthetic: verifies exact received length and
SHA-256, lossless VP8L framing (real alpha allowed), decoded dimensions,
fit, actual pixels, zoom and scroll/drag. The real image caption distinguishes
publisher-reported observation time from independently verified scan time;
nominal age at opening and historical/stale (>2 h) or future-clock warnings.
Synthetic images remain prominently NOT WEATHER, generated not observed.
Display product, profile, retrieval and selected-time evidence, URL, source
and capabilities hashes, exact attribution, licence, changes and output hash.
GeoColour includes NASA Black Marble static background credit. Sender
signature evidence remains unavailable in Core client API; explicit operator
recognition required before saving received images.

Existing native save/list/read commands now validate both strict manifest
families independently of dashboard. Real filenames use product+provider+
recipient+request ID; synthetic filenames and schema-1 sidecars remain
compatible. Size/byte ceiling, exact source URL and fixed area, field types,
source identity, cadence, source hashes and sizes, time evidence/nearest
warning, retrieval-time freshness, licence/attribution, framing including
real alpha, checksum, and original budget checked. No URL fetch in desktop.
The original verified WebP and adjacent JSON provenance retain unchanged
source bytes and evidence; write provenance before publishing the image
without overwriting. Failed image publication can leave a missing-image
record; exact re-save repairs the missing file. Existing changed image or
metadata is not overwritten. Original WebP attribution is not embedded:
keep the WebP and JSON together when sharing. Viewer displays attribution
outside the image and in provenance. No uncredited derivative creation,
automatic publication, arbitrary import, or deletion added. Offline catalogue
filters by product and profile and revalidates the bytes on open; historical
files remain valid archives, not current weather. Existing native directory
Downloads/Ratspeak/Imagery remains unchanged.

## NUC2 acceptance

1. Apply patch against accepted 16F-2 branch, check desktop routing:
       grep -n 'maritime_imagery' dashboard/static/js/state.js
   The verified 16E correction must still list save/list/read.
2. Run Node regression:
       node --test tests/dashboard/test_maritime*.js
3. Native test/build:
       cargo test --manifest-path src-tauri/Cargo.toml --lib maritime_imagery::tests
       cargo build --manifest-path src-tauri/Cargo.toml
   Full desktop Rust tree/toolchain unavailable in scratch; compilation and
   native test execution must be verified here. Actual WebKit/VNC decode and
   rendering also await NUC2.
4. Restart only RatSpeak on the current VNC display, leaving existing
   --imagery-live --imagery-test --charts provider and RatCore running.
5. Weather - Imagery, enter or use selected provider, Read replies. The prior
   real requests and synthetic history should both be visible without resending;
   read the correlated capability reply (request capabilities manually if none).
   Explicitly select a product. Check all four real products plus synthetic,
   profiles and real/synthetic standard budgets.
6. Verify and view the four previously delivered compact files; check product,
   actual contents, decoded dimensions, publisher age, stale indication when
   appropriate, time evidence, GeoColour NASA credit, zoom/fit/actual pixels.
   Recognise provider, save image+provenance. Confirm synthetic label/persistence
   still works, and negative budget error shown with no viewable attachment.
7. Refresh library, filter by product/profile, verify and open a saved real
   image, compare sha256sum to recorded hash, confirm sidecar exists, exact
   re-save no change. Restart RatSpeak, refresh library, open without sending
   any request to provider; check original WebP and sidecar remain paired.
8. Submit a new real request via UI, read reply, verify and save. Check
   provider validated/delivered log. Review GRIB/chart navigation and controls
   unchanged. Record native tests, build, actual UI and persisted files before
   accepting 16F-3. Final 16F-4 broader acceptance remains separate.

Migration requirement: acquisition and portable protocol unchanged; UI
depends only on explicit provider/identity and existing Core file access;
native persistence is replaceable independently. No claim of independently
verified scan time, RF performance, or product safety certification.

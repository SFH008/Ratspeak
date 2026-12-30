# WS3-16F-2 — real European satellite imagery provider

The operator approved use of publisher-advertised WMS time with explicit
uncertainty after the 30 December 2026 NUC2 source probe. This increment
implements provider and manual terminal acceptance only; the existing desktop
Weather - Imagery workspace remains synthetic-only until WS3-16F-3. No Core
changes, new Core CLI commands, automatic requests, or actual HF tests.

Use the independently enabled --imagery-live flag. --imagery-test and --charts
remain independent; leave them enabled on the existing test provider as needed.
Only the four public EUMETView rendered image products are allowed:
mtg-infrared, mtg-geocolour, msg-airmass, msg-water-vapour. Raw numerical data,
arbitrary source URLs, date selection and alternate geographic regions are
outside this increment. Profiles fix [-30,30,35,65] degrees EPSG:4326 and exact
render dimensions. Real image ceilings are compact 325x175 / 96 KiB,
standard 650x350 / 384 KiB, detailed 1300x700 / 1024 KiB, further restricted
by the provider and explicit caller budget. Existing synthetic standard
ceiling remains 320 KiB. No automatic resizing, alternative product or retry.

Separate v1 message family maritime.satellite.live.request/response/error
and capability satellite.live.image (on_demand) avoids old client confusion.
The request has imagery {product, profile, maxBytes} and a 32 lowercase hex
request_id. The provider reuses signed allowlisted request, native LXMF file
attachment, private worker and duplicate/conflict ledger. Existing
/usr/bin/python3 worker needs Pillow with WebP and HTTPS access. The worker
has 150 s total deadline, existing source-byte, HTTP status, same URL,
content type, redirect and PNG checks; no automatic upstream fallback.
Capability indicates configured support only; source availability is checked
on request. The source adapter obtains the advertised latest time and sets
it explicitly in the WMS GetMap URL.

The nominal time must be advertised and at most two hours old at retrieval
and before sending (five minutes future-clock tolerance). If WMS Warning
reports a selected time, accept only the observed exact same timestamp and
layer in the known nearest-value header; otherwise reject. If no Warning,
selected_observation_at is null and time evidence is advertised only.
Neither case proves the underlying scan time independently. No HTTP
Date or Last-Modified is interpreted as scan time. Recipient checks source
freshness at retrieval, not current freshness of archived imagery; terminal
prints current nominal age separately. Satellite imagery is supplemental,
not a replacement for official warnings.

The policy review covers rendered advanced image products (EUMETSAT Data
Policy 27 June 2024, arts. 4–6 and Annex II); licence CC BY 4.0, required
EUMETSAT Meteosat product credit, plus NASA Black Marble static background
credit for GeoColour. Include exact source URL, original PNG size/hash,
capabilities hash, nominal and selected times, warning, retrieval time,
licence/URL, attribution, changes and returned WebP hash. No independent
sender signature evidence in the client API. Provider verifies lossless
RGBA pixel equality and client verifies checksum and VP8L framing
(including alpha), not independent source-pixel truth. Terminal export
creates a new private directory with metadata.json and WebP; keep them
together for attribution and provenance. No embedded attribution in WebP;
the integrated viewer and its export policy are a separate 16F-3 task.

## NUC2 acceptance

Apply patch on existing 16E branch and run:
    ~/omcn/.venv/bin/python -m unittest discover -s tests/maritime
    node --test tests/dashboard/test_maritime*.js

Check /usr/bin/python3 Pillow WebP before restarting the existing multi
provider with --imagery-live, preserving --charts --imagery-test, state,
port, allowed destination and config. Do not run two providers with the
same state. RatSpeak and Core need no restart for the terminal probe.

Use the existing test Core and provider address:
    CTL=$(find ~/omcn/tools -type f -name ratspeakctl | head -1)
    DATA=$HOME/.local/share/org.ratspeak.desktop
    PROVIDER=d35ed5568801dc0c413236ee0cce0668
    node services/maritime/live_imagery_probe.cjs "$CTL" "$DATA" capabilities "$PROVIDER"

Inspect the correlated capabilities reply in RatSpeak conversation. It must
contain satellite.live.image and all four supported products, existing
forecast, chart and synthetic capabilities. Send a compact request manually:
    node services/maritime/live_imagery_probe.cjs "$CTL" "$DATA" submit "$PROVIDER" mtg-infrared compact

Inspect provider log for LIVE IMAGERY VALIDATED / REPLY DELIVERED. Copy the
printed request ID into RID and verify into a new private output directory:
    mkdir -p ~/omcn/fixtures/ws316f
    node services/maritime/live_imagery_probe.cjs "$CTL" "$DATA" verify "$PROVIDER" "$RID" "$HOME/omcn/fixtures/ws316f/$RID"
    sha256sum "$HOME/omcn/fixtures/ws316f/$RID/"*.webp

Repeat manually for other three products. For a one-byte budget submit
mtg-infrared compact 1; expect imagery_too_large, no attachment. If an
upstream outage or time rejection occurs, report it without auto-retry.
Check source attribution and visually inspect imagery through previously
working local browser/VNC preview, keeping exported attribution sidecar.
Then continue to integrated client 16F-3 and later acceptance. No claim
of actual real imagery delivery until the NUC2 test completes.

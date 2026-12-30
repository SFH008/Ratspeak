# WS3-16D: synthetic imagery delivery

Development only. No live EUMETSAT acquisition, advertisement, distribution,
observation time or weather data. The local EUMETView adapter is not imported
by the service, and an unrecognised product or profile is rejected. All test
pixels are generated locally with a repeated SYNTHETIC TEST - NOT WEATHER label.
Only the dedicated --imagery-test flag enables this capability. Existing
GRIB2 and DWD chart services keep their existing behavior.

The v1 maritime.satellite.request envelope has an imagery object with
product (synthetic-europe), profile (compact, standard, detailed) and maxBytes.
Request IDs are 32 lowercase hex characters. Budgets: 96, 320, 1024 KiB
respectively (or the provider's lower limit). Profiles fix dimensions
325x175, 650x350, 1300x700, applied to the synthetic test bounds
[-30,30,35,65] EPSG:4326; these are a test coordinate reference, not
meteorological coverage. No automatic fallback, resizing or retry.

The capability product is satellite.test.image, inventory synthetic_only;
the response includes explicit synthetic=true, generated_at (not a scan
time), profile, dimensions, bounds, representation, byte size and SHA-256.
The provider verifies exact source-to-decoded pixel equality and lossless
WebP framing before passing one attachment to normal LXMF delivery.
The existing signature/allowlist gate, worker queue, private state and
deduplication ledger are reused. The worker uses /usr/bin/python3 with Pillow
and WebP support, as for charts. No new Core commands or dependencies.

The portable JS protocol and manual terminal probe correlate outbound requests
and inbound replies by active identity, provider and request ID, reject
conflicts, missing/extra attachments and mismatched metadata, and check
bounded file chunks, exact SHA-256 and simple lossless WebP dimensions.
The probe cannot establish sender signature evidence in the client API,
and header verification is not independent image decoding. The future viewer
must check decoded dimensions before display. No auto-open, automatic network
requests or publishing. The probe optionally writes a new file without
overwriting existing output; the integrated viewer/library is WS3-16E.

## NUC2 acceptance

Use the approved test client and existing loopback Reticulum connection.
Do not start a second process against an already-running provider state.
A separate synthetic-only test provider can run on a free 18432 port with an
empty local forecast directory, private state and the same authorised client.
Add/enable a TCPClientInterface to 127.0.0.1:18432 in the test Core's network
configuration, wait for the announcement. No RF operation.

Run the included tests first:
    ~/omcn/.venv/bin/python -m unittest discover -s tests/maritime
    node --test tests/dashboard/test_maritime*.js
If the venv lacks Pillow, run the imagery-specific test with /usr/bin/python3
from the repository root (the provider worker uses system Python).

Example manual probe:
    CTL=$(find ~/omcn/tools -type f -name ratspeakctl | head -1)
    DATA=$HOME/.local/share/org.ratspeak.desktop
    node services/maritime/imagery_probe.cjs "$CTL" "$DATA" submit "$PROVIDER" compact
    node services/maritime/imagery_probe.cjs "$CTL" "$DATA" verify "$PROVIDER" "$RID" "$HOME/omcn/fixtures/ws316d-compact.webp"

Set PROVIDER to the new service LXMF address and RID to the exact printed
request ID. Check provider log for SYNTHETIC IMAGERY VALIDATED and REPLY
DELIVERED, then verify the saved file checksum and optionally use the
previously accepted local browser preview (headless VNC). A one-byte budget
request must return imagery_too_large without attachment. Do not retry
automatically after an uncertain send; inspect the conversation first.

Completion requires a new actual LXMF delivery and successful client verification
on NUC2. The small synthetic pattern is not a representative compression or
link-performance benchmark. Live product rights and independently evidenced
observation time remain separate gates; no EUMETSAT distribution enabled.

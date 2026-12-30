# EUMETView satellite imagery (WS3-16B, local lab only)

The adapter uses the public EUMETView WMS 1.3.0 endpoint and four explicitly
allowlisted layers previously acquired on NUC2. It creates a new local
directory containing an image and a JSON provenance record. It has no
Reticulum, LXMF, desktop host, Core or Signal K dependencies.

Run with Python plus Pillow with WebP support:

    python3 services/maritime/weather_satellite_eumetsat.py \
      --product mtg-infrared --bounds -30 30 35 65 \
      --width 1300 --height 700 --time latest \
      --max-bytes 1048576 --output-dir /path/to/new-directory

Bounds are west, south, east, north; WMS EPSG:4326 uses latitude/longitude
axis order. The dimensions describe the rendered image, not sensor
resolution. Use an advertised UTC timestamp or latest (reject if older
than two hours); exact time selection is checked against the advertised
dimension. WMS can substitute an observation, so the provenance labels
time as requested/advertised, not independently verified. An upstream
PNG is bounded and validated; lossless RGBA verification is required
when converting to WebP. No silent resize, alternate product, or time
substitution. A uniform image is rejected; this does not prove all
nonuniform images contain useful meteorological observations.

Local testing only. EUMETSAT data policy distinguishes Core and
Recommended data, and product-specific redistribution approval for
these rendered WMS layers remains unresolved. GeoColour also requires
NASA credit (static nighttime background). Do not advertise or enable
LXMF delivery until terms and source time semantics are validated.
No Core changes. Retain the independent adapter for future RatWeather.

References:
- https://www-cdn.eumetsat.int/files/2024-07/45173%20-%20Data%20Policy%281419774%20V1%29.pdf
- https://user.eumetsat.int/catalogue/EO%3AEUM%3ADAT%3A0913

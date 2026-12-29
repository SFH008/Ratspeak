# MFWAM wave forecasts (WS3-13C-3D)
MFWAM-GLOB01 (0.1°) and MFWAM-FRANCE (0.025°) are optional authenticated
models in the multi-model provider. The same targeted wave API key can be
referenced by owner-only absolute file path for both. Startup and capability
reads are passive; all acquisition remains yacht-requested. The GLOB01 replaces
retired EURAT01 and GLOB05. No changes to Core or transport.

The WCS API returns GRIB1 (lfpw table 2, subcentre 10/30). The provider converts
only ten documented standard ocean/wave variables into GRIB2 using a system
Python ecCodes/NumPy worker. Source grid coordinates and values are checked,
canonical scan ordering is a permutation, masks are preserved, and re-decoded
values must agree within bounded packing precision. Original source hashes,
edition conversion, mapping version and max absolute conversion difference are
included in provenance. No remapping or substitution. Combined mean wave period
is labelled separately from DWD's energy period. Local codes 192–197 are
intentionally excluded pending a dedicated field-identity and external decoder
interoperability increment. No claim of external consumer acceptance.

Live France same-run GRIB1/GRIB2 source comparison: all 16 fields, 441 cells
each, differences within packing tolerance; max observed difference 0.00005396.
Global fixture missing one field (mean total swell period: transport URLError)
despite catalogue availability. Live nine-model acceptance pending.
Native reference: Météo-France MFWAM documentation,
https://donneespubliques.meteofrance.fr/client/document/20241204_doc_mfwam_384.pdf
page 4. Source attribution: Météo-France (Licence Ouverte). Source reference
GRIB2 table version 32, local table version 0.

Limits: 9 times, 32 field-times, 2 candidate runs, 16 MiB source download
budget per candidate, native aligned non-wrapping area, global hourly horizon
capped at 48 h and France 42 h (run-dependent availability). Independent
GRIB2 frame and grid inventory verification follows conversion; no partial
files. The prior seven models and their per-model cache partitions remain
unchanged. No Core changes and no additional dependencies in the RNS venv.

Offline gate on NUC2, using the previously acquired fixtures:
`/usr/bin/python3 tests/ws3-mfwam-convert.py ~/omcn/fixtures/grib2/ws313-mfwam-iizno51i`.
This independently validates the converted files with the common GRIB2 validator.
Then perform a single explicit compact request for each model, including the
global mean total swell period. External application acceptance is separate.

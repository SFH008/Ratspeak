# WS3-11C — Forecast request history

Weather reads the selected provider's existing native LXMF conversation on explicit Refresh. No background requests, polling, file downloads, provider switching or duplicated message storage are introduced. Filters are local to the displayed history.

Each request shows its model, area, parameters, grid, time horizon and native outbound delivery state when reported. Delivery to a destination or propagation inbox does not imply a forecast response. Matched provider errors, missing attachments and mismatched responses are distinguished from usable response metadata. Old forecasts remain visible with a historical validity label.

Each correlated attachment can be verified without opening a file dialog, or verified and explicitly exported as a standalone GRIB2 file. Verification checks the native file size, manifest SHA-256, GRIB2 framing and message count; it does not independently authenticate the provider or validate meteorological content. The client API does not expose signature verification evidence. Verification indicators are session-local and distinguish a save request from confirmed disk persistence. A save is never assumed to have completed because the download API returned.

No changes to Ratspeak Core, transport interfaces, provider software or Signal K are required. Visual acceptance can use existing GFS and ICON-EU conversations without requesting new forecasts. Desktop file dialog behaviour remains a separate acceptance item.

## WS3-11D — Desktop direct export

Desktop Save to Downloads is a separate, explicitly requested messenger-local Tauri command. The source remains the authorised stored attachment from Core through the existing bounded file API. It does not depend on WebKit downloads, GTK or a file chooser. It uses the platform Downloads directory (home/Downloads as fallback), under Ratspeak/Weather. The actual verified output path is returned only after successful publication. Existing files are not replaced: a second export to the same filename reports an error, and the original remains intact. Files in other locations, or saved outside this session, are not tracked.

The native command validates safe filenames, bounds the file to 16 MiB, checks metadata size, and verifies all staged bytes against the correlated manifest's SHA-256 and GRIB2 framing/message count before publishing via a no-clobber temporary-file operation. No successful path is returned for a failure; temporary files are cleaned up. Desktop requires no connection to a provider for export. The mobile/browser save flow remains unchanged. This establishes file integrity, not sender signature evidence or meteorological correctness.

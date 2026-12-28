//! Explicit desktop GRIB2 export. Use only the messenger's authorised attachment
//! API, never the Core data directory or a WebKit download/file dialog.

use std::{fs, path::Path};
use ratspeak_messenger::files;
use ratspeak_shell::{Shell, ShellError};
use sha2::{Digest, Sha256};
use tauri::{AppHandle, State};
use super::maritime_library::{self, Record};

pub(crate) const MAX_BYTES: u64 = 16 * 1024 * 1024;

pub(crate) fn valid_name(name: &str) -> bool {
    name.starts_with("forecast-")
        && name.ends_with(".grib2")
        && name.len() <= 128
        && name.bytes().all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_' | b'.'))
}

pub(crate) fn validate(data: &[u8], size: u64, sha256: &str, message_count: usize) -> Result<(), ShellError> {
    if data.len() as u64 != size || size == 0 || size > MAX_BYTES {
        return Err(ShellError::internal("Attachment size mismatch"));
    }
    if format!("{:x}", Sha256::digest(data)) != sha256 {
        return Err(ShellError::internal("Attachment checksum mismatch"));
    }
    let mut remaining = data;
    let mut count = 0;
    while !remaining.is_empty() {
        if remaining.len() < 20 || &remaining[..4] != b"GRIB" || remaining[7] != 2 {
            return Err(ShellError::internal("Invalid GRIB2 framing"));
        }
        let length = u64::from_be_bytes(remaining[8..16].try_into().unwrap());
        if length < 20 || length > remaining.len() as u64 {
            return Err(ShellError::internal("Incomplete GRIB2 message"));
        }
        let length = length as usize;
        if &remaining[length - 4..length] != b"7777" {
            return Err(ShellError::internal("Invalid GRIB2 message terminator"));
        }
        count += 1;
        remaining = &remaining[length..];
    }
    if count != message_count {
        return Err(ShellError::internal("GRIB2 message count mismatch"));
    }
    Ok(())
}

fn publish(staged: tempfile::TempPath, destination: &Path) -> Result<(), ShellError> {
    staged.persist_noclobber(destination).map_err(|error| {
        if error.error.kind() == std::io::ErrorKind::AlreadyExists {
            ShellError::internal("Forecast file already exists; nothing was overwritten")
        } else {
            ShellError::internal(format!("Could not publish forecast file: {}", error.error))
        }
    })
}

#[tauri::command]
pub(crate) async fn save_maritime_forecast(
    app: AppHandle,
    shell: State<'_, Shell>,
    stored_name: String,
    filename: String,
    size: u64,
    sha256: String,
    message_count: usize,
    provider: String,
    manifest: serde_json::Value,
) -> Result<String, ShellError> {
    if !valid_name(&filename)
        || size == 0 || size > MAX_BYTES
        || message_count == 0 || message_count as u64 > size / 20
        || sha256.len() != 64 || !sha256.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
    {
        return Err(ShellError::internal("Invalid forecast export parameters"));
    }

    let record = Record::new(filename.clone(), provider, manifest)?;
    record.check_export(size, &sha256, message_count)?;
    let directory = maritime_library::directory(&app)?;
    tokio::fs::create_dir_all(&directory).await
        .map_err(|error| ShellError::internal(format!("Could not create forecast directory: {error}")))?;
    let destination = directory.join(filename);
    // Adopt a previous WS3-11D export only when the exact local bytes match.
    // Repeating Save therefore registers an old verified file without replacing it.
    match tokio::fs::symlink_metadata(&destination).await {
        Ok(meta) => {
            if !meta.file_type().is_file() || meta.len() != size {
                return Err(ShellError::internal("Existing file differs; nothing overwritten"));
            }
            return tauri::async_runtime::spawn_blocking(move || {
                let data = fs::read(&destination).map_err(|_| ShellError::internal("Could not read existing forecast"))?;
                validate(&data, size, &sha256, message_count)?;
                maritime_library::register(&directory, &record)?;
                Ok::<String, ShellError>(destination.to_string_lossy().into_owned())
            }).await.map_err(|_| ShellError::internal("Forecast registration task failed"))?;
        }
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
        Err(_) => return Err(ShellError::internal("Could not check existing forecast")),
    }
    let metadata = files::metadata(&shell.link, &stored_name).await?;
    if metadata.size != size {
        return Err(ShellError::internal("Stored attachment size mismatch"));
    }
    let staged = tempfile::Builder::new().prefix(".forecast-").suffix(".part")
        .tempfile_in(&directory)
        .map_err(|error| ShellError::internal(format!("Could not prepare forecast export: {error}")))?
        .into_temp_path();

    // Core streams bounded chunks. Only the hidden temporary file is written
    // until the very bytes being exported have passed independent validation.
    files::save(&shell.link, &stored_name, &metadata, staged.as_ref()).await?;
    let path = tauri::async_runtime::spawn_blocking(move || {
        let data = fs::read(&staged)
            .map_err(|error| ShellError::internal(format!("Could not read forecast export: {error}")))?;
        validate(&data, size, &sha256, message_count)?;
        publish(staged, &destination)?;
        maritime_library::register(&directory, &record)?;
        Ok::<String, ShellError>(destination.to_string_lossy().into_owned())
    }).await.map_err(|error| ShellError::internal(format!("Forecast export task failed: {error}")))?;
    path
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn validates_exact_bytes_and_complete_grib2_frames() {
        // Synthetic framing, not meteorological content.
        let mut frame = [0u8; 20];
        frame[..4].copy_from_slice(b"GRIB");
        frame[7] = 2;
        frame[8..16].copy_from_slice(&20u64.to_be_bytes());
        frame[16..].copy_from_slice(b"7777");
        let digest = format!("{:x}", Sha256::digest(frame));
        assert!(validate(&frame, 20, &digest, 1).is_ok());
        assert!(validate(&frame, 21, &digest, 1).is_err());
        assert!(validate(&frame, 20, &"0".repeat(64), 1).is_err());
        assert!(validate(&frame, 20, &digest, 2).is_err());
        frame[19] = 0;
        assert!(validate(&frame, 20, &format!("{:x}", Sha256::digest(frame)), 1).is_err());
    }

    #[test]
    fn cannot_escape_directory_or_overwrite_existing_forecast() {
        assert!(valid_name("forecast-ICON-EU-run-id.grib2"));
        assert!(!valid_name("../forecast-x.grib2"));
        assert!(!valid_name("forecast-../x.grib2"));
        assert!(!valid_name("forecast-x\\y.grib2"));
        let directory = tempfile::tempdir().unwrap();
        let destination = directory.path().join("forecast-test.grib2");
        fs::write(&destination, b"existing").unwrap();
        let staged = tempfile::NamedTempFile::new_in(directory.path()).unwrap().into_temp_path();
        fs::write(&staged, b"replacement").unwrap();
        assert!(publish(staged, &destination).is_err());
        assert_eq!(fs::read(&destination).unwrap(), b"existing");
        fs::remove_file(&destination).unwrap();
        let staged = tempfile::NamedTempFile::new_in(directory.path()).unwrap().into_temp_path();
        fs::write(&staged, b"verified").unwrap();
        assert!(publish(staged, &destination).is_ok());
        assert_eq!(fs::read(&destination).unwrap(), b"verified");
    }
}

//! Local desktop forecast catalogue. Sidecars preserve reported provenance;
//! no Core, Signal K, network request, or proprietary viewer is needed to list.
use std::{fs, io::{Read, Write}, path::{Path, PathBuf}, time::{SystemTime, UNIX_EPOCH}};
use ratspeak_shell::ShellError;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use tauri::{AppHandle, Manager};

const MAX_SIDECAR: u64 = 64 * 1024;
const MAX_ENTRIES: usize = 10_000;

#[derive(Clone, Debug, Serialize, Deserialize)]
pub(crate) struct Record {
    pub schema: u32,
    pub filename: String,
    pub provider: String,
    pub manifest: Value,
    pub saved_at: u64,
}

fn error(message: impl Into<String>) -> ShellError {
    let message: String = message.into();
    ShellError::internal(message)
}

pub(crate) fn directory(app: &AppHandle) -> Result<PathBuf, ShellError> {
    let downloads = app.path().download_dir()
        .or_else(|_| app.path().home_dir().map(|p| p.join("Downloads")))
        .map_err(|_| error("Downloads directory is unavailable"))?;
    Ok(downloads.join("Ratspeak").join("Weather"))
}

fn is_hex(value: &str, len: usize) -> bool {
    value.len() == len && value.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

impl Record {
    pub(crate) fn new(filename: String, provider: String, manifest: Value) -> Result<Self, ShellError> {
        let saved_at = SystemTime::now().duration_since(UNIX_EPOCH)
            .map_err(|_| error("System clock unavailable"))?.as_secs();
        let record = Self { schema: 1, filename, provider, manifest, saved_at };
        record.validate()?;
        Ok(record)
    }

    fn validate(&self) -> Result<(), ShellError> {
        let m = &self.manifest;
        let str_field = |key: &str, max: usize| m[key].as_str().is_some_and(|s| !s.is_empty() && s.len() <= max);
        let bounds = m["bounds"].as_array();
        let times = m["forecast_times"].as_array();
        let valid_resolution = |v: &Value| v.as_f64().is_some_and(|n| n >= 0.001 && n <= 180.0);
        let rectangular = m["model"].as_str().is_some_and(|name| name.eq_ignore_ascii_case("EWAM"));
        let valid_grid = if rectangular {
            m.get("resolutionDegrees").is_none()
                && m["gridResolutionDegrees"].as_object().is_some_and(|g| g.len() == 2
                    && g.get("longitude").is_some_and(valid_resolution)
                    && g.get("latitude").is_some_and(valid_resolution))
        } else {
            m.get("gridResolutionDegrees").is_none() && m["resolutionDegrees"].as_f64().is_some_and(|n| n > 0.0 && n <= 180.0)
        };
        if self.schema != 1 || !super::maritime_export::valid_name(&self.filename)
            || !is_hex(&self.provider, 32)
            || m["type"] != "maritime.weather.response" || m["version"].as_u64() != Some(1)
            || !m["request_id"].as_str().is_some_and(|s| is_hex(s, 32))
            || !m["sha256"].as_str().is_some_and(|s| is_hex(s, 64))
            || !m["source_version"].as_str().is_some_and(|s| is_hex(s, 64))
            || !str_field("source_id", 256) || !str_field("model", 80) || !str_field("run", 64)
            || !m["size"].as_u64().is_some_and(|n| n > 0 && n <= super::maritime_export::MAX_BYTES)
            || !m["message_count"].as_u64().is_some_and(|n| n > 0 && n <= m["size"].as_u64().unwrap_or(0) / 20)
            || !valid_grid
            || !bounds.is_some_and(|b| {
                if b.len() != 4 { return false; }
                let (Some(w),Some(s),Some(e),Some(n)) = (b[0].as_f64(),b[1].as_f64(),b[2].as_f64(),b[3].as_f64()) else { return false; };
                w >= -180.0 && e <= 180.0 && s >= -90.0 && n <= 90.0 && w < e && s < n
            })
            || !times.is_some_and(|t| !t.is_empty() && t.len() <= 385 && t.iter().all(|v| v.as_str().is_some_and(|x| !x.is_empty() && x.len() <= 64)))
            || !m["fields"].as_array().is_some_and(|f| !f.is_empty() && f.len() <= 128)
            || !serde_json::to_vec(self).is_ok_and(|v| v.len() as u64 <= MAX_SIDECAR)
        {
            return Err(error("Invalid forecast library metadata"));
        }
        Ok(())
    }

    pub(crate) fn check_export(&self, size: u64, sha: &str, count: usize) -> Result<(), ShellError> {
        if self.manifest["size"].as_u64() != Some(size)
            || self.manifest["sha256"].as_str() != Some(sha)
            || self.manifest["message_count"].as_u64() != Some(count as u64)
        {
            return Err(error("Forecast metadata does not match the export"));
        }
        Ok(())
    }
}

fn read_record(path: &Path) -> Result<Record, ShellError> {
    let meta = fs::symlink_metadata(path).map_err(|_| error("Forecast metadata unavailable"))?;
    if !meta.file_type().is_file() || meta.len() > MAX_SIDECAR {
        return Err(error("Invalid forecast metadata file"));
    }
    let file = fs::File::open(path).map_err(|_| error("Could not read forecast metadata"))?;
    let mut bytes = Vec::new();
    file.take(MAX_SIDECAR + 1).read_to_end(&mut bytes).map_err(|_| error("Could not read forecast metadata"))?;
    if bytes.len() as u64 > MAX_SIDECAR { return Err(error("Forecast metadata too large")); }
    let record: Record = serde_json::from_slice(&bytes).map_err(|_| error("Invalid forecast metadata JSON"))?;
    record.validate()?;
    Ok(record)
}

pub(crate) fn register(directory: &Path, record: &Record) -> Result<(), ShellError> {
    let path = directory.join(format!("{}.json", record.filename));
    if fs::symlink_metadata(&path).is_ok() {
        let old = read_record(&path)?;
        if old.filename == record.filename && old.provider == record.provider && old.manifest == record.manifest {
            return Ok(());
        }
        return Err(error("Existing forecast metadata differs; nothing overwritten"));
    }
    let mut temp = tempfile::NamedTempFile::new_in(directory).map_err(|_| error("Could not prepare forecast metadata"))?;
    let bytes = serde_json::to_vec_pretty(record).map_err(|_| error("Could not encode forecast metadata"))?;
    if bytes.len() as u64 > MAX_SIDECAR { return Err(error("Forecast metadata too large")); }
    temp.write_all(&bytes).and_then(|_| temp.as_file().sync_all())
        .map_err(|_| error("Could not write forecast metadata"))?;
    temp.persist_noclobber(path).map_err(|_| error("Could not publish forecast metadata; retry save to register the file"))?;
    Ok(())
}

#[derive(Serialize)]
pub(crate) struct Entry {
    record: Record,
    path: String,
    file_status: &'static str,
}

#[derive(Serialize)]
pub(crate) struct Inventory {
    directory: String,
    entries: Vec<Entry>,
    invalid_metadata: usize,
    unregistered_files: usize,
}

fn scan(directory: &Path) -> Result<Inventory, ShellError> {
    let mut result = Inventory { directory: directory.to_string_lossy().into_owned(), entries: Vec::new(), invalid_metadata: 0, unregistered_files: 0 };
    let files = match fs::read_dir(directory) {
        Ok(files) => files,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(result),
        Err(_) => return Err(error("Could not read forecast directory")),
    };
    for (i, entry) in files.enumerate() {
        if i >= MAX_ENTRIES { return Err(error("Forecast directory exceeds inventory limit")); }
        let entry = entry.map_err(|_| error("Could not read directory entry"))?;
        let name = entry.file_name();
        let Some(name) = name.to_str() else { continue };
        if let Some(filename) = name.strip_suffix(".json").filter(|s| super::maritime_export::valid_name(s)) {
            let record = match read_record(&entry.path()) {
                Ok(record) if record.filename == filename => record,
                _ => { result.invalid_metadata += 1; continue; }
            };
            let path = directory.join(filename);
            let file_status = match fs::symlink_metadata(&path) {
                Ok(m) if m.file_type().is_file() && Some(m.len()) == record.manifest["size"].as_u64() => "listed",
                Ok(_) => "size_or_type_mismatch",
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => "missing",
                Err(_) => "unavailable",
            };
            result.entries.push(Entry { record, path: path.to_string_lossy().into_owned(), file_status });
        } else if super::maritime_export::valid_name(name) && fs::symlink_metadata(directory.join(format!("{name}.json"))).is_err() {
            result.unregistered_files += 1;
        }
    }
    result.entries.sort_by(|a,b| b.record.saved_at.cmp(&a.record.saved_at).then_with(|| a.record.filename.cmp(&b.record.filename)));
    Ok(result)
}

#[tauri::command]
pub(crate) async fn list_maritime_forecasts(app: AppHandle) -> Result<Inventory, ShellError> {
    let directory = directory(&app)?;
    tauri::async_runtime::spawn_blocking(move || scan(&directory)).await
        .map_err(|_| error("Forecast inventory task failed"))?
}

// Resolve only an explicitly selected registered filename, never an arbitrary path.
fn selected(directory: &Path, filename: &str, sha: &str) -> Result<Record, ShellError> {
    if !super::maritime_export::valid_name(filename) || !is_hex(sha, 64) {
        return Err(error("Invalid forecast selection"));
    }
    let record = read_record(&directory.join(format!("{filename}.json")))?;
    if record.filename != filename || record.manifest["sha256"].as_str() != Some(sha) {
        return Err(error("Forecast selection changed; refresh the library"));
    }
    Ok(record)
}

pub(crate) fn load_verified(directory: &Path, filename: &str, sha: &str) -> Result<(Record, Vec<u8>), ShellError> {
    let record = selected(directory, filename, sha)?;
    let path = directory.join(filename);
    let meta = fs::symlink_metadata(&path).map_err(|_| error("Forecast file unavailable"))?;
    let size = record.manifest["size"].as_u64().unwrap_or(0);
    if !meta.file_type().is_file() || meta.len() != size {
        return Err(error("Forecast file size or type differs"));
    }
    let mut bytes = Vec::new();
    fs::File::open(&path).and_then(|f| f.take(super::maritime_export::MAX_BYTES + 1).read_to_end(&mut bytes))
        .map_err(|_| error("Could not read forecast file"))?;
    super::maritime_export::validate(&bytes, size, sha,
        record.manifest["message_count"].as_u64().unwrap_or(0) as usize)?;
    Ok((record, bytes))
}

fn verify_local(directory: &Path, filename: &str, sha: &str) -> Result<String, ShellError> {
    load_verified(directory, filename, sha)?;
    Ok(directory.join(filename).to_string_lossy().into_owned())
}

fn delete_local(directory: &Path, filename: &str, sha: &str) -> Result<(), ShellError> {
    selected(directory, filename, sha)?;
    let path = directory.join(filename);
    match fs::symlink_metadata(&path) {
        Ok(meta) if meta.file_type().is_file() => {
            fs::remove_file(&path).map_err(|_| error("Could not delete forecast file; metadata retained"))?;
        }
        Ok(_) => return Err(error("Refusing to delete a non-regular forecast file")),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {},
        Err(_) => return Err(error("Forecast file unavailable; nothing deleted")),
    }
    fs::remove_file(directory.join(format!("{filename}.json")))
        .map_err(|_| error("Forecast file is absent, but metadata removal failed; refresh and retry"))?;
    Ok(())
}

#[tauri::command]
pub(crate) async fn verify_maritime_forecast(app: AppHandle, filename: String, sha256: String) -> Result<String, ShellError> {
    let directory = directory(&app)?;
    tauri::async_runtime::spawn_blocking(move || verify_local(&directory, &filename, &sha256)).await
        .map_err(|_| error("Forecast verification task failed"))?
}

#[tauri::command]
pub(crate) async fn delete_maritime_forecast(app: AppHandle, filename: String, sha256: String) -> Result<(), ShellError> {
    let directory = directory(&app)?;
    tauri::async_runtime::spawn_blocking(move || delete_local(&directory, &filename, &sha256)).await
        .map_err(|_| error("Forecast deletion task failed"))?
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn persistent_inventory_and_missing_files() {
        let dir = tempfile::tempdir().unwrap();
        use sha2::{Digest, Sha256};
        let mut frame = [0u8;20];
        frame[..4].copy_from_slice(b"GRIB");
        frame[7] = 2;
        frame[8..16].copy_from_slice(&20u64.to_be_bytes());
        frame[16..].copy_from_slice(b"7777");
        let sha = format!("{:x}", Sha256::digest(frame));
        let r = Record::new("forecast-test.grib2".into(), "a".repeat(32), json!({
            "type":"maritime.weather.response","version":1,"request_id":"b".repeat(32),
            "model":"GFS","run":"2026-12-28T00:00:00Z","source_id":"NOAA","source_version":"c".repeat(64),
            "bounds":[-5,46,-4.5,46.5],"forecast_times":["2026-12-28T11:00:00Z"],
            "resolutionDegrees":0.25,"fields":[["10u","heightAboveGround",10]],
            "size":20,"sha256":sha.clone(),"message_count":1
        })).unwrap();
        let mut rectangular = r.clone();
        rectangular.manifest["model"] = json!("EWAM");
        rectangular.manifest.as_object_mut().unwrap().remove("resolutionDegrees");
        rectangular.manifest["gridResolutionDegrees"] = json!({"longitude":0.1,"latitude":0.05});
        assert!(rectangular.validate().is_ok());
        rectangular.manifest["resolutionDegrees"] = json!(0.1);
        assert!(rectangular.validate().is_err());
        rectangular.manifest.as_object_mut().unwrap().remove("resolutionDegrees");
        rectangular.manifest["gridResolutionDegrees"]["latitude"] = json!(0);
        assert!(rectangular.validate().is_err());
        let file = dir.path().join(&r.filename);
        fs::write(&file,frame).unwrap();
        assert_eq!(scan(dir.path()).unwrap().unregistered_files,1);
        register(dir.path(),&r).unwrap();
        register(dir.path(),&r).unwrap();
        let inventory = scan(dir.path()).unwrap();
        assert_eq!(inventory.entries.len(),1);
        assert_eq!(inventory.entries[0].file_status,"listed");
        assert_eq!(inventory.unregistered_files,0);
        assert!(verify_local(dir.path(), &r.filename, &sha).is_ok());
        assert!(delete_local(dir.path(), &r.filename, &"d".repeat(64)).is_err());
        assert!(delete_local(dir.path(), "../forecast-test.grib2", &sha).is_err());
        assert!(file.exists());
        fs::write(&file, [0;20]).unwrap();
        assert!(verify_local(dir.path(), &r.filename, &sha).is_err());
        fs::write(&file, frame).unwrap();
        let other = dir.path().join("unrelated.grib2");
        fs::write(&other, frame).unwrap();
        delete_local(dir.path(), &r.filename, &sha).unwrap();
        assert!(!file.exists());
        assert!(other.exists());
        assert!(scan(dir.path()).unwrap().entries.is_empty());
        register(dir.path(), &r).unwrap();
        assert_eq!(scan(dir.path()).unwrap().entries[0].file_status,"missing");
        delete_local(dir.path(), &r.filename, &sha).unwrap();
        assert!(scan(dir.path()).unwrap().entries.is_empty());
    }
}

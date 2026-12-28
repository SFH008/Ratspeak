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
        if self.schema != 1 || !super::maritime_export::valid_name(&self.filename)
            || !is_hex(&self.provider, 32)
            || m["type"] != "maritime.weather.response" || m["version"].as_u64() != Some(1)
            || !m["request_id"].as_str().is_some_and(|s| is_hex(s, 32))
            || !m["sha256"].as_str().is_some_and(|s| is_hex(s, 64))
            || !m["source_version"].as_str().is_some_and(|s| is_hex(s, 64))
            || !str_field("source_id", 256) || !str_field("model", 80) || !str_field("run", 64)
            || !m["size"].as_u64().is_some_and(|n| n > 0 && n <= super::maritime_export::MAX_BYTES)
            || !m["message_count"].as_u64().is_some_and(|n| n > 0 && n <= m["size"].as_u64().unwrap_or(0) / 20)
            || !m["resolutionDegrees"].as_f64().is_some_and(|n| n > 0.0 && n <= 180.0)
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

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn persistent_inventory_and_missing_files() {
        let dir = tempfile::tempdir().unwrap();
        let r = Record::new("forecast-test.grib2".into(), "a".repeat(32), json!({
            "type":"maritime.weather.response","version":1,"request_id":"b".repeat(32),
            "model":"GFS","run":"2026-12-28T00:00:00Z","source_id":"NOAA","source_version":"c".repeat(64),
            "bounds":[-5,46,-4.5,46.5],"forecast_times":["2026-12-28T11:00:00Z"],
            "resolutionDegrees":0.25,"fields":[["10u","heightAboveGround",10]],
            "size":20,"sha256":"d".repeat(64),"message_count":1
        })).unwrap();
        let file = dir.path().join(&r.filename);
        fs::write(&file,[0;20]).unwrap();
        assert_eq!(scan(dir.path()).unwrap().unregistered_files,1);
        register(dir.path(),&r).unwrap();
        register(dir.path(),&r).unwrap();
        let inventory = scan(dir.path()).unwrap();
        assert_eq!(inventory.entries.len(),1);
        assert_eq!(inventory.entries[0].file_status,"listed");
        assert_eq!(inventory.unregistered_files,0);
        fs::remove_file(file).unwrap();
        assert_eq!(scan(dir.path()).unwrap().entries[0].file_status,"missing");
    }
}

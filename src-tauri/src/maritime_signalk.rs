//! Optional explicit desktop publication to the local Signal K contract 0.1.
//! No Core access, credentials persisted, redirects, proxy or provider-private writes.
use reqwest::{Client, Method, Response, StatusCode};
use ratspeak_shell::ShellError;
use serde::Serialize;
use serde_json::{json, Value};
use std::{fs, io::Read, path::{Path, PathBuf}, time::Duration};
use tauri::{AppHandle, Manager};
use url::{Host, Url};
use super::maritime_library::{self, Record};

const BASE: &str = "/plugins/signalk-forecast-dataset-provider";
const PRODUCER: &str = "ratspeak-maritime";
const ASSET: &str = "forecast_grib2";
const MAX_JSON: usize = 4 * 1024 * 1024;
static PUBLISH_LOCK: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());

fn err(msg: impl Into<String>) -> ShellError { let msg: String = msg.into(); ShellError::internal(msg) }

fn local_origin(input: &str) -> Result<Url, ShellError> {
    let url = Url::parse(input.trim()).map_err(|_| err("Invalid Signal K server URL"))?;
    let loopback = match url.host() {
        Some(Host::Ipv4(ip)) => ip.is_loopback(),
        Some(Host::Ipv6(ip)) => ip.is_loopback(),
        _ => false,
    };
    if url.scheme() != "http" || !loopback || !url.username().is_empty()
        || url.password().is_some() || url.query().is_some() || url.fragment().is_some()
        || url.path() != "/" {
        return Err(err("This version supports only a local HTTP loopback origin, e.g. http://127.0.0.1:3000"));
    }
    Ok(url)
}

fn uuid(s: &str) -> bool {
    s.len() == 36 && s.bytes().enumerate().all(|(i,b)|
        if matches!(i,8|13|18|23) { b == b'-' } else { b.is_ascii_hexdigit() })
}
fn digest(s: &str) -> bool {
    s.len() == 64 && s.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}
fn id(v: &Value, key: &str) -> Result<String, ShellError> {
    v[key].as_str().filter(|s| uuid(s)).map(str::to_owned)
        .ok_or_else(|| err("Signal K returned an invalid dataset/publication ID"))
}

struct Api {
    origin: Url,
    client: Client,
    token: String,
}
impl Api {
    fn new(origin: &str, token: String) -> Result<Self, ShellError> {
        if token.is_empty() || token.len() > 8192 || !token.bytes().all(|b| b.is_ascii_graphic()) {
            return Err(err("Enter a valid Signal K access token"));
        }
        let client = Client::builder().no_proxy().redirect(reqwest::redirect::Policy::none())
            .connect_timeout(Duration::from_secs(5)).timeout(Duration::from_secs(120))
            .build().map_err(|_| err("Could not initialise local Signal K client"))?;
        Ok(Self { origin: local_origin(origin)?, client, token })
    }
    fn request(&self, method: Method, path: &str) -> reqwest::RequestBuilder {
        let mut url = self.origin.clone();
        let (path, query) = path.split_once('?').unwrap_or((path, ""));
        url.set_path(&format!("{BASE}{path}"));
        if !query.is_empty() { url.set_query(Some(query)); }
        self.client.request(method, url).bearer_auth(&self.token)
    }
    async fn body(mut response: Response, max: usize) -> Result<Vec<u8>, ShellError> {
        if response.content_length().is_some_and(|len| len > max as u64) {
            return Err(err("Signal K response exceeds expected size"));
        }
        let mut result = Vec::new();
        while let Some(chunk) = response.chunk().await.map_err(|_| err("Signal K response interrupted"))? {
            if chunk.len() > max.saturating_sub(result.len()) {
                return Err(err("Signal K response exceeds expected size"));
            }
            result.extend_from_slice(&chunk);
        }
        Ok(result)
    }
    async fn send(&self, req: reqwest::RequestBuilder, expected: StatusCode, stage: &str) -> Result<Response, ShellError> {
        let r = req.send().await.map_err(|_| err(format!("Signal K {stage}: connection or timeout error")))?;
        if r.status() != expected {
            let code = r.status().as_u16();
            // Report the bounded structured server error, not headers or arbitrary bodies.
            let message = Self::body(r, 4096).await.ok()
                .and_then(|b| serde_json::from_slice::<Value>(&b).ok())
                .and_then(|v| v["message"].as_str().map(str::to_owned))
                .map(|s| s.replace(&self.token, "[REDACTED]").chars()
                    .filter(|c| !c.is_control()).take(240).collect::<String>())
                .unwrap_or_default();
            return Err(err(format!("Signal K {stage}: HTTP {code} {message}")));
        }
        Ok(r)
    }
    async fn json(&self, req: reqwest::RequestBuilder, expected: StatusCode, stage: &str) -> Result<Value, ShellError> {
        let r = self.send(req, expected, stage).await?;
        serde_json::from_slice(&Self::body(r, MAX_JSON).await?)
            .map_err(|_| err(format!("Signal K {stage}: invalid JSON response")))
    }
    async fn get(&self, path: &str) -> Result<Value, ShellError> {
        self.json(self.request(Method::GET,path),StatusCode::OK,"catalogue read").await
    }
    async fn abort(&self, publication: &str) -> bool {
        self.request(Method::DELETE,&format!("/publications/{publication}")).send().await
            .is_ok_and(|r| r.status().is_success())
    }
}

fn declaration(record: &Record) -> Value {
    let m = &record.manifest;
    // Keep each model/run/request separate. Raw GRIB identities are provenance,
    // not an asserted verified inventory; the catalogue indexer owns that.
    let times = m["forecast_times"].as_array().expect("registered times");
    let mut time_strings: Vec<&str> = times.iter().filter_map(Value::as_str).collect();
    time_strings.sort_unstable();
    let mut provenance = json!({
        "channel":"reticulum-lxmf",
        "request_id":m["request_id"],
        "provider":record.provider,
        "source_id":m["source_id"],
        "source_version":m["source_version"],
        "fields":m["fields"],
        "message_count":m["message_count"],
        "forecast_times":m["forecast_times"],
        "resolutionDegrees":m["resolutionDegrees"]
    });
    if let Some(processing) = m.get("processing") { provenance["processing"] = processing.clone(); }
    json!({
        "kind":"forecast", "format":"grib2", "producer":PRODUCER,
        "metadata":{
            "name":format!("Ratspeak {} {}",m["model"].as_str().unwrap_or(""),m["request_id"].as_str().unwrap_or("")),
            "model":m["model"],"run":m["run"],"bounds":m["bounds"],
            "forecast":{"from":time_strings.first(),"to":time_strings.last()},
            "grid":{"resolutionDegrees":m["resolutionDegrees"]}
        },
        "provenance":provenance,
        "assets":[{"id":ASSET,"size":m["size"],"sha256":m["sha256"],"mediaType":"application/octet-stream"}]
    })
}

fn asset_matches(asset: &Value, record: &Record) -> bool {
    asset["id"] == ASSET && asset["size"] == record.manifest["size"]
        && asset["sha256"] == record.manifest["sha256"]
}
// Contract 0.1 normalises typed UTC times to milliseconds. Compare the
// instant without accepting a change of second, timezone or fractional value.
fn utc_parts(value: &Value) -> Option<(&str, &str)> {
    let time = value.as_str()?.strip_suffix('Z')?;
    let (base, fraction) = match time.split_once('.') {
        Some((base, f)) if !f.is_empty() && f.len() <= 9
            && f.bytes().all(|b| b.is_ascii_digit()) => (base, f.trim_end_matches('0')),
        Some(_) => return None,
        None => (time, ""),
    };
    if base.len() != 19 || !base.is_ascii() || base.as_bytes()[10] != b'T' { return None; }
    Some((base, fraction))
}
fn same_utc(a: &Value, b: &Value) -> bool {
    match (utc_parts(a), utc_parts(b)) {
        (Some(a), Some(b)) => a == b,
        _ => false,
    }
}

// A JavaScript JSON round trip may serialise -5.0 as -5. Require equal
// structure, keys, strings and numeric value; never coerce string to number.
// Refuse lossy equality for large integers beyond JS's exact integer range.
fn same_json(a: &Value, b: &Value) -> bool {
    if a == b { return true; }
    match (a, b) {
        (Value::Number(a), Value::Number(b)) => {
            match (a.as_f64(), b.as_f64()) {
                (Some(x), Some(y)) => x == y && x.abs() < 9_007_199_254_740_992.0,
                _ => false,
            }
        }
        (Value::Array(a), Value::Array(b)) =>
            a.len() == b.len() && a.iter().zip(b).all(|(x,y)| same_json(x,y)),
        (Value::Object(a), Value::Object(b)) =>
            a.len() == b.len() && a.iter().all(|(k,x)| b.get(k).is_some_and(|y| same_json(x,y))),
        _ => false,
    }
}
fn source_matches(detail: &Value, decl: &Value) -> bool {
    let a = &detail["declared"];
    let b = &decl["metadata"];
    detail["producer"] == PRODUCER && detail["kind"] == "forecast" && detail["format"] == "grib2"
        && same_json(&detail["provenance"], &decl["provenance"])
        && a["name"] == b["name"] && a["model"] == b["model"]
        && same_utc(&a["run"], &b["run"])
        && same_json(&a["bounds"], &b["bounds"])
        && same_utc(&a["forecast"]["from"], &b["forecast"]["from"])
        && same_utc(&a["forecast"]["to"], &b["forecast"]["to"])
        && same_json(&a["grid"], &b["grid"])
}
#[derive(Serialize)]
pub(crate) struct Receipt {
    dataset_id: String,
    version: String,
    already_published: bool,
}

async fn confirm(api: &Api, dataset: &str, detail: Value, record: &Record, decl: &Value, existing: bool) -> Result<Receipt, ShellError> {
    if detail["id"].as_str() != Some(dataset) || detail["state"] != "complete"
        || !source_matches(&detail,decl)
        || !detail["assets"].as_array().is_some_and(|a| a.len() == 1 && asset_matches(&a[0],record)) {
        return Err(err(format!("Dataset {dataset}: committed metadata or asset differs; inspect catalogue, do not overwrite")));
    }
    let version = detail["version"].as_str().filter(|s| digest(s))
        .ok_or_else(|| err("Invalid committed content version"))?;
    // Use the documented fixed endpoint rather than following an arbitrary href.
    let path = format!("/datasets/{dataset}/versions/{version}/assets/{ASSET}");
    let response = api.send(api.request(Method::GET,&path),StatusCode::OK,"published asset download").await?;
    let size = record.manifest["size"].as_u64().unwrap_or(0);
    let bytes = Api::body(response,size as usize).await?;
    super::maritime_export::validate(&bytes,size,record.manifest["sha256"].as_str().unwrap_or(""),
        record.manifest["message_count"].as_u64().unwrap_or(0) as usize)?;
    Ok(Receipt { dataset_id:dataset.into(),version:version.into(),already_published:existing })
}

async fn publish(api: &Api, record: Record, bytes: Vec<u8>) -> Result<Receipt, ShellError> {
    let status = api.get("/status").await?;
    if status["contractVersion"] != "0.1" || status["resourceType"] != "forecastDatasets" {
        return Err(err("Unsupported Signal K forecast dataset contract; expected 0.1"));
    }
    let decl = declaration(&record);
    // Catalogue duplicates: deterministic name AND matching provenance/bytes.
    // Fail closed rather than create a duplicate if the bounded listing is full.
    let listing = api.get("/datasets?producer=ratspeak-maritime&kind=forecast&format=grib2&limit=1000").await?;
    let rows = listing.as_object().ok_or_else(|| err("Unexpected Signal K dataset listing"))?;
    if rows.len() >= 1000 { return Err(err("Catalogue exceeds duplicate-check limit")); }
    for (dataset,summary) in rows {
        if summary["name"] != decl["metadata"]["name"] { continue; }
        if !uuid(dataset) { return Err(err("Invalid catalogue dataset ID")); }
        let detail = api.get(&format!("/datasets/{dataset}")).await?;
        return confirm(api,dataset,detail,&record,&decl,true).await;
    }

    let staging = api.get("/publications").await?;
    let pending = staging.as_object().ok_or_else(|| err("Unexpected Signal K staging listing"))?;
    for (publication,row) in pending {
        if row["declaration"]["producer"] == PRODUCER
            && row["declaration"]["metadata"]["name"] == decl["metadata"]["name"] {
            return Err(err(format!("An unfinished publication already exists ({publication}); inspect or abort it before retrying.")));
        }
    }
    let staged = api.json(api.request(Method::POST,"/publications").json(&decl),StatusCode::CREATED,"staging creation").await?;
    let publication = id(&staged,"id")?;
    let dataset = id(&staged,"datasetId")?;
    let upload = async {
        let path = format!("/publications/{publication}/assets/{ASSET}");
        let response = api.request(Method::PUT,&path).header(reqwest::header::CONTENT_TYPE,"application/octet-stream")
            .body(bytes).send().await.map_err(|_| err("Asset upload interrupted"))?;
        if !response.status().is_success() {
            return Err(err(format!("Asset upload HTTP {}",response.status().as_u16())));
        }
        // GET staging status is the authoritative uploaded-asset descriptor.
        let ready = api.get(&format!("/publications/{publication}")).await?;
        if ready["state"] != "ready" || !asset_matches(&ready["uploaded"][ASSET],&record) {
            return Err(err("Signal K staging size/hash or readiness differs"));
        }
        Ok::<(),ShellError>(())
    }.await;
    if let Err(e) = upload {
        let aborted = api.abort(&publication).await;
        return Err(err(format!("Upload stopped before commit. Staging {publication}; cleanup {}. {e:?}",
            if aborted {"confirmed"} else {"not confirmed; inspect staging"})));
    }
    // A lost commit response must never trigger another upload. Resolve using
    // the allocated dataset ID, even if the staging entry disappeared.
    let commit = api.json(api.request(Method::POST,&format!("/publications/{publication}/commit")),
        StatusCode::CREATED,"commit").await;
    let detail = match api.get(&format!("/datasets/{dataset}")).await {
        Ok(detail) => detail,
        Err(_) => return Err(err(format!("Commit not confirmed for dataset {dataset}; staging {publication}. Inspect before retrying.")))
    };
    let _ = commit;
    confirm(api,&dataset,detail,&record,&decl,false).await
}

// Read an operator-specified credential file without returning its content to the
// renderer. Only an absolute path or ~/ path, regular file, bounded UTF-8 bytes.
fn read_token_file(home: &Path, input: &str) -> Result<String, ShellError> {
    let input = input.trim();
    let path = if let Some(relative) = input.strip_prefix("~/") {
        home.join(relative)
    } else {
        PathBuf::from(input)
    };
    if !path.is_absolute() {
        return Err(err("Token file must be an absolute path or start with ~/"));
    }
    let metadata = fs::symlink_metadata(&path).map_err(|_| err("Local token file unavailable"))?;
    if !metadata.file_type().is_file() || metadata.len() > 8192 {
        return Err(err("Token file must be a regular file of at most 8192 bytes"));
    }
    let mut text = String::new();
    fs::File::open(&path).and_then(|f| f.take(8193).read_to_string(&mut text))
        .map_err(|_| err("Unable to read local token file"))?;
    if text.len() > 8192 { return Err(err("Token file too large")); }
    Ok(text.trim().to_owned())
}

#[tauri::command]
pub(crate) async fn publish_maritime_forecast(app: AppHandle, filename: String, sha256: String, server: String, token: String, token_file: Option<String>) -> Result<Receipt, ShellError> {
    let _guard = PUBLISH_LOCK.lock().await;
    local_origin(&server)?;
    let token = if let Some(file) = token_file.filter(|s| !s.trim().is_empty()) {
        if !token.trim().is_empty() {
            return Err(err("Choose either a pasted token or a local token file"));
        }
        let home = app.path().home_dir().map_err(|_| err("Home directory unavailable"))?;
        tauri::async_runtime::spawn_blocking(move || read_token_file(&home,&file)).await
            .map_err(|_| err("Token file read task failed"))??
    } else { token };
    let api = Api::new(&server,token)?;
    let dir = maritime_library::directory(&app)?;
    let (record,bytes) = tauri::async_runtime::spawn_blocking(move || maritime_library::load_verified(&dir,&filename,&sha256))
        .await.map_err(|_| err("Local forecast verification task failed"))??;
    if record.manifest.get("gridResolutionDegrees").is_some() {
        return Err(err("Signal K publication does not yet support two-axis grids; export the GRIB2 file instead"));
    }
    publish(&api,record,bytes).await
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn loopback_only_no_proxy_credentials_or_paths() {
        assert!(local_origin("http://127.0.0.1:3000").is_ok());
        assert!(local_origin("http://[::1]:3000").is_ok());
        for url in ["http://localhost:3000","http://192.168.1.1:3000",
            "http://127.0.0.1:3000/other","http://user:pw@127.0.0.1:3000",
            "http://127.0.0.1:3000/?x=y","https://127.0.0.1:3000","http://127.0.0.1.evil.invalid"] {
            assert!(local_origin(url).is_err(),"{url}");
        }
    }
    #[test]
    fn token_file_trims_whitespace_and_rejects_non_regular_or_oversized_input() {
        let dir = tempfile::tempdir().unwrap();
        let file = dir.path().join("token");
        fs::write(&file,b"  example-token\r\n").unwrap();
        assert_eq!(read_token_file(dir.path(),"~/token").unwrap(),"example-token");
        assert!(read_token_file(dir.path(),"token").is_err());
        assert!(read_token_file(dir.path(),"~/").is_err());
        fs::write(&file,vec![b'a';8193]).unwrap();
        assert!(read_token_file(dir.path(),"~/token").is_err());
    }
    #[test]
    fn catalogue_normalisation_preserves_identity_and_rejects_changed_metadata() {
        let decl = json!({"metadata":{"name":"Ratspeak test","model":"ICON-EU",
            "run":"2026-12-28T00:00:00Z","bounds":[-5.0,46.0,-4.5,46.5],
            "forecast":{"from":"2026-12-28T11:00:00Z","to":"2026-12-28T12:00:00Z"},
            "grid":{"resolutionDegrees":0.0625}},
            "provenance":{"fields":[["10u","heightAboveGround",10.0]],"request_id":"test"}});
        let mut detail = json!({"producer":PRODUCER,"kind":"forecast","format":"grib2",
            "declared":{"name":"Ratspeak test","model":"ICON-EU","run":"2026-12-28T00:00:00.000Z",
            "bounds":[-5,46,-4.5,46.5],
            "forecast":{"from":"2026-12-28T11:00:00.000Z","to":"2026-12-28T12:00:00.000Z"},
            "grid":{"resolutionDegrees":0.0625}},
            "provenance":{"fields":[["10u","heightAboveGround",10]],"request_id":"test"}});
        assert!(source_matches(&detail,&decl));
        detail["declared"]["run"] = json!("2026-12-28T00:00:01.000Z");
        assert!(!source_matches(&detail,&decl));
        detail["declared"]["run"] = json!("2026-12-28T00:00:00.000Z");
        detail["provenance"]["request_id"] = json!("different");
        assert!(!source_matches(&detail,&decl));
        assert!(!same_json(&json!(9007199254740993u64),&json!(9007199254740992.0)));
        assert!(!same_json(&json!("10"),&json!(10)));
        assert!(!same_utc(&json!("2026-12-28T00:00:00.001Z"),&json!("2026-12-28T00:00:00Z")));
    }
    #[test]
    fn declaration_preserves_exact_source_and_bytes_without_asserting_inventory() {
        let r = Record { schema:1, filename:"forecast-test.grib2".into(), provider:"a".repeat(32),
            saved_at:1,manifest:json!({"model":"ICON-EU","run":"2026-12-28T00:00:00Z",
            "request_id":"b".repeat(32),"bounds":[-5,46,-4.5,46.5],
            "forecast_times":["2026-12-28T12:00:00Z","2026-12-28T11:00:00Z"],
            "fields":[["10u","heightAboveGround",10]],"resolutionDegrees":0.0625,
            "size":2694,"sha256":"c".repeat(64),"message_count":6,"source_id":"DWD:ICON-EU",
            "source_version":"d".repeat(64)}) };
        let d = declaration(&r);
        assert!(asset_matches(&d["assets"][0],&r));
        assert_eq!(d["metadata"]["forecast"]["from"],"2026-12-28T11:00:00Z");
        assert!(d["metadata"]["forecast"].get("times").is_none());
        assert_eq!(d["provenance"]["forecast_times"],r.manifest["forecast_times"]);
        assert_eq!(d["provenance"]["fields"],r.manifest["fields"]);
        assert!(d["metadata"].get("fields").is_none());
        assert!(d.get("inventory").is_none());
    }
}

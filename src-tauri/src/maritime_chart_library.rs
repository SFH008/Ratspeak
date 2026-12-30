//! Offline catalogue: only registered chart filenames are selected; no Core
//! connection, attachment store, upstream fetch, or arbitrary path access.
use std::{fs,io::Read,path::Path};
use ratspeak_shell::ShellError;
use serde::Serialize;
use serde_json::Value;
use tauri::{AppHandle,ipc::Response};
use super::maritime_chart::{directory,parameters,validate};

const MAX_SIDECAR:u64=32*1024;
const MAX_ENTRIES:usize=2048;
const MAX_BYTES:u64=16*1024*1024;
fn err(s:&str)->ShellError{ShellError::internal(s)}
fn name_ok(s:&str)->bool{
    s.len()<=100&&s.starts_with("dwd-")&&(s.ends_with(".webp")||s.ends_with(".png"))
        &&s.bytes().all(|b|b.is_ascii_lowercase()||b.is_ascii_digit()||b==b'-'||b==b'.')
        &&!s.contains("..")
}
fn chart_ext(s:&str)->bool{s.ends_with(".png")||s.ends_with(".webp")}
fn bounded_read(path:&Path,limit:u64)->Result<Vec<u8>,ShellError>{
    let meta=fs::symlink_metadata(path).map_err(|_|err("Chart or metadata unavailable"))?;
    if !meta.file_type().is_file()||meta.len()>limit{return Err(err("Chart or metadata size/type rejected"));}
    let mut bytes=Vec::new();
    fs::File::open(path).map_err(|_|err("Cannot open chart or metadata"))?.take(limit+1)
        .read_to_end(&mut bytes).map_err(|_|err("Cannot read chart or metadata"))?;
    if bytes.len() as u64>limit{return Err(err("Chart or metadata exceeds limit"));}
    Ok(bytes)
}
fn record(directory:&Path,filename:&str)->Result<Value,ShellError>{
    if !name_ok(filename){return Err(err("Invalid chart filename"));}
    let m:Value=serde_json::from_slice(&bounded_read(&directory.join(format!("{filename}.json")),MAX_SIDECAR)?)
        .map_err(|_|err("Invalid chart metadata JSON"))?;
    let (expected,_)=parameters(&m["manifest"],m["provider"].as_str().unwrap_or(""))?;
    if m["schema"].as_u64()!=Some(1)||m["filename"].as_str()!=Some(filename)||expected!=filename{
        return Err(err("Chart metadata filename mismatch"));
    }
    Ok(m)
}
#[derive(Serialize)]
pub(crate) struct Entry{record:Value,file_status:&'static str}
#[derive(Serialize)]
pub(crate) struct Inventory{directory:String,entries:Vec<Entry>,invalid_metadata:usize,unregistered_files:usize}
fn scan(dir:&Path)->Result<Inventory,ShellError>{
    let mut result=Inventory{directory:dir.to_string_lossy().into_owned(),entries:vec![],invalid_metadata:0,unregistered_files:0};
    let files=match fs::read_dir(dir){
        Ok(f)=>f,
        Err(e) if e.kind()==std::io::ErrorKind::NotFound=>return Ok(result),
        Err(_)=>return Err(err("Cannot read chart directory"))
    };
    for (i,item) in files.enumerate(){
        if i>=MAX_ENTRIES{return Err(err("Chart directory exceeds inventory limit"));}
        let entry=item.map_err(|_|err("Cannot read chart directory entry"))?;
        let name=entry.file_name();
        let Some(name)=name.to_str() else{continue};
        if let Some(filename)=name.strip_suffix(".json").filter(|n|name_ok(n)){
            let r=match record(dir,filename){Ok(r)=>r,Err(_)=>{result.invalid_metadata+=1;continue}};
            let state=match fs::symlink_metadata(dir.join(filename)){
                Ok(m) if m.file_type().is_file()&&Some(m.len())==r["manifest"]["size"].as_u64()=>"listed",
                Ok(_)=>"size_or_type_mismatch",
                Err(e) if e.kind()==std::io::ErrorKind::NotFound=>"missing",
                Err(_)=>"unavailable"
            };
            result.entries.push(Entry{record:r,file_status:state});
        }else if chart_ext(name)&&!dir.join(format!("{name}.json")).exists(){
            result.unregistered_files+=1;
        }
    }
    result.entries.sort_by(|a,b|b.record["manifest"]["retrieved_at"].as_str().cmp(&a.record["manifest"]["retrieved_at"].as_str())
        .then_with(||a.record["filename"].as_str().cmp(&b.record["filename"].as_str())));
    Ok(result)
}
fn load(dir:&Path,filename:&str,sha:&str)->Result<Vec<u8>,ShellError>{
    let r=record(dir,filename)?;
    let m=&r["manifest"];
    if m["sha256"].as_str()!=Some(sha){return Err(err("Chart selection changed; refresh library"));}
    let size=m["size"].as_u64().unwrap_or(0);
    let bytes=bounded_read(&dir.join(filename),MAX_BYTES.min(size))?;
    validate(&bytes,m,size)?;
    Ok(bytes)
}
fn delete(dir:&Path,filename:&str,sha:&str)->Result<(),ShellError>{
    // Do not remove changed/damaged/unregistered content; operator can manage
    // such files independently. Recheck exact bytes before explicit deletion.
    load(dir,filename,sha)?;
    fs::remove_file(dir.join(filename)).map_err(|_|err("Cannot delete chart; metadata retained"))?;
    fs::remove_file(dir.join(format!("{filename}.json")))
        .map_err(|_|err("Chart removed but metadata remains; refresh library"))?;
    Ok(())
}
#[tauri::command]
pub(crate) async fn list_maritime_charts(app:AppHandle)->Result<Inventory,ShellError>{
    let dir=directory(&app)?;
    tauri::async_runtime::spawn_blocking(move||scan(&dir)).await.map_err(|_|err("Chart inventory task failed"))?
}
#[tauri::command]
pub(crate) async fn read_maritime_chart(app:AppHandle,filename:String,sha256:String)->Result<Response,ShellError>{
    let dir=directory(&app)?;
    let bytes=tauri::async_runtime::spawn_blocking(move||load(&dir,&filename,&sha256)).await
        .map_err(|_|err("Chart read task failed"))??;
    Ok(Response::new(bytes))
}
#[tauri::command]
pub(crate) async fn delete_maritime_chart(app:AppHandle,filename:String,sha256:String)->Result<(),ShellError>{
    let dir=directory(&app)?;
    tauri::async_runtime::spawn_blocking(move||delete(&dir,&filename,&sha256)).await.map_err(|_|err("Chart deletion task failed"))?
}

#[cfg(test)]
mod tests{
    use super::*;
    use sha2::{Digest,Sha256};
    #[test]
    fn inventory_load_and_delete_exact_selected_bytes(){
        let dir=tempfile::tempdir().unwrap();
        let data=b"RIFF\x0c\x00\x00\x00WEBPVP8L\x00\x00\x00\x00";
        let sha=format!("{:x}",Sha256::digest(data));
        let rid="a".repeat(32);
        let name=format!("dwd-europe-analysis-{rid}.webp");
        let m=serde_json::json!({"type":"maritime.chart.response","version":1,"product":"dwd-europe-analysis",
            "representation":"lossless_webp","media_type":"image/webp","filename":"dwd-europe-analysis.webp",
            "request_id":rid,"sha256":sha,"source_sha256":"b".repeat(64),"size":data.len(),"width":2,"height":3});
        let r=serde_json::json!({"schema":1,"filename":name,"provider":"c".repeat(32),"manifest":m});
        let file=dir.path().join(&name);
        fs::write(&file,data).unwrap();
        assert_eq!(scan(dir.path()).unwrap().unregistered_files,1);
        fs::write(dir.path().join(format!("{name}.json")),serde_json::to_vec(&r).unwrap()).unwrap();
        assert_eq!(scan(dir.path()).unwrap().entries[0].file_status,"listed");
        assert_eq!(load(dir.path(),&name,&sha).unwrap(),data.to_vec());
        assert!(load(dir.path(),"../x.webp",&sha).is_err());
        assert!(delete(dir.path(),&name,&"d".repeat(64)).is_err());
        fs::write(&file,b"bad").unwrap();
        assert!(load(dir.path(),&name,&sha).is_err());
        assert!(delete(dir.path(),&name,&sha).is_err());
        fs::write(&file,data).unwrap();
        fs::write(dir.path().join("unregistered.webp"),data).unwrap();
        delete(dir.path(),&name,&sha).unwrap();
        assert!(dir.path().join("unregistered.webp").exists());
        assert!(!file.exists());
        assert_eq!(scan(dir.path()).unwrap().entries.len(),0);
    }
}

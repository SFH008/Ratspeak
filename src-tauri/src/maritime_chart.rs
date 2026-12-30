//! Verified desktop chart export, independent of GRIB2 and Core storage.
use std::{fs, io::{Read, Write}, path::{Path,PathBuf}};
use ratspeak_messenger::files;
use ratspeak_shell::{Shell, ShellError};
use serde_json::Value;
use sha2::{Digest,Sha256};
use tauri::{AppHandle,Manager,State};

const LIMIT:u64=16*1024*1024;
const PRODUCTS:[&str;6]=["dwd-europe-analysis","dwd-atlantic-analysis","dwd-regional-analysis",
    "dwd-icon-pressure","dwd-icon-forecast","dwd-icon-eu-wind"];
fn err(message:&str)->ShellError{ShellError::internal(message)}
fn hex(s:&str,n:usize)->bool{s.len()==n&&s.bytes().all(|b|b.is_ascii_digit()||(b'a'..=b'f').contains(&b))}

pub(crate) fn parameters(m:&Value,provider:&str)->Result<(String,u64),ShellError>{
    let product=m["product"].as_str().unwrap_or("");
    let rid=m["request_id"].as_str().unwrap_or("");
    let size=m["size"].as_u64().unwrap_or(0);
    let w=m["width"].as_u64().unwrap_or(0);
    let h=m["height"].as_u64().unwrap_or(0);
    let extension=match (m["representation"].as_str(),m["media_type"].as_str()){
        (Some("original_png"),Some("image/png"))=>"png",
        (Some("lossless_webp"),Some("image/webp"))=>"webp",
        _=>return Err(err("Unsupported chart format"))
    };
    if m["type"]!="maritime.chart.response"||m["version"].as_u64()!=Some(1)||
        !PRODUCTS.contains(&product)||!hex(rid,32)||!hex(provider,32)||
        !hex(m["sha256"].as_str().unwrap_or(""),64)||!hex(m["source_sha256"].as_str().unwrap_or(""),64)||
        size==0||size>LIMIT||w==0||h==0||w.saturating_mul(h)>20_000_000||
        m["filename"].as_str()!=Some(format!("{product}.{extension}").as_str())||
        serde_json::to_vec(m).map_or(true,|v|v.len()>16384){
        return Err(err("Invalid chart export metadata"));
    }
    Ok((format!("{product}-{rid}.{extension}"),size))
}

pub(crate) fn validate(data:&[u8],m:&Value,size:u64)->Result<(),ShellError>{
    if data.len() as u64!=size||format!("{:x}",Sha256::digest(data))!=m["sha256"].as_str().unwrap_or(""){
        return Err(err("Chart size or checksum mismatch"));
    }
    match m["media_type"].as_str(){
        Some("image/png") if data.len()>=33&&data.starts_with(b"\x89PNG\r\n\x1a\n")&&&data[8..16]==b"\x00\x00\x00\x0dIHDR"&&
            u32::from_be_bytes(data[16..20].try_into().unwrap()) as u64==m["width"].as_u64().unwrap_or(0)&&
            u32::from_be_bytes(data[20..24].try_into().unwrap()) as u64==m["height"].as_u64().unwrap_or(0)=>Ok(()),
        Some("image/webp") if data.len()>=20&&&data[..4]==b"RIFF"&&&data[8..12]==b"WEBP"&&
            u32::from_le_bytes(data[4..8].try_into().unwrap()) as usize==data.len()-8=>Ok(()),
        _=>Err(err("Chart image header mismatch"))
    }
}
fn read_checked(path:&Path,m:&Value,size:u64)->Result<(),ShellError>{
    let meta=fs::symlink_metadata(path).map_err(|_|err("Chart file unavailable"))?;
    if !meta.file_type().is_file()||meta.len()!=size{return Err(err("Chart file differs; nothing overwritten"));}
    let mut data=Vec::new();
    fs::File::open(path).map_err(|_|err("Cannot read chart"))?.take(size+1).read_to_end(&mut data).map_err(|_|err("Cannot read chart"))?;
    validate(&data,m,size)
}

pub(crate) fn directory(app:&AppHandle)->Result<PathBuf,ShellError>{
    Ok(app.path().download_dir().or_else(|_|app.path().home_dir().map(|p|p.join("Downloads")))
        .map_err(|_|err("Downloads unavailable"))?.join("Ratspeak").join("Charts"))
}

#[tauri::command]
pub(crate) async fn save_maritime_chart(app:AppHandle,shell:State<'_,Shell>,stored_name:String,manifest:Value,provider:String)->Result<String,ShellError>{
    let (filename,size)=parameters(&manifest,&provider)?;
    let directory=directory(&app)?;
    tokio::fs::create_dir_all(&directory).await.map_err(|_|err("Cannot create chart directory"))?;
    let destination=directory.join(&filename);
    let metadata=files::metadata(&shell.link,&stored_name).await?;
    if metadata.size!=size{return Err(err("Stored attachment size mismatch"));}
    let staged=tempfile::Builder::new().prefix(".chart-").suffix(".part").tempfile_in(&directory)
        .map_err(|_|err("Cannot prepare chart export"))?.into_temp_path();
    files::save(&shell.link,&stored_name,&metadata,staged.as_ref()).await?;
    tauri::async_runtime::spawn_blocking(move||{
        read_checked(&staged,&manifest,size)?;
        // Never replace an existing chart. An exact previously saved file can be reused.
        match fs::symlink_metadata(&destination){
            Ok(_)=>read_checked(&destination,&manifest,size)?,
            Err(e) if e.kind()==std::io::ErrorKind::NotFound=>{
                staged.persist_noclobber(&destination).map_err(|_|err("Cannot publish chart without overwriting"))?;
            }
            Err(_)=>return Err(err("Cannot check existing chart"))
        }
        // Keep the received manifest, never rewrite metadata for an existing chart.
        let record=serde_json::json!({"schema":1,"filename":filename,"provider":provider,"manifest":manifest});
        let sidecar=directory.join(format!("{}.json",record["filename"].as_str().unwrap()));
        let bytes=serde_json::to_vec_pretty(&record).map_err(|_|err("Cannot encode chart provenance"))?;
        match fs::symlink_metadata(&sidecar){
            Ok(meta)=>{
                if !meta.file_type().is_file()||meta.len()!=bytes.len() as u64||
                    fs::read(&sidecar).map_err(|_|err("Cannot read chart provenance"))?!=bytes{
                    return Err(err("Chart saved but existing provenance differs; nothing overwritten"));
                }
            }
            Err(e) if e.kind()==std::io::ErrorKind::NotFound=>{
                let mut temp=tempfile::NamedTempFile::new_in(&directory).map_err(|_|err("Chart saved but cannot prepare provenance"))?;
                temp.write_all(&bytes).map_err(|_|err("Chart saved but cannot write provenance"))?;
                temp.as_file().sync_all().map_err(|_|err("Chart saved but cannot sync provenance"))?;
                temp.persist_noclobber(&sidecar).map_err(|_|err("Chart saved but provenance not published"))?;
            }
            Err(_)=>return Err(err("Chart saved but cannot check provenance"))
        }
        Ok::<String,ShellError>(destination.to_string_lossy().into_owned())
    }).await.map_err(|_|err("Chart export task failed"))?
}

#[cfg(test)]
mod tests{
    use super::*;
    #[test]
    fn checks_export_path_and_bytes(){
        let mut data=b"RIFF\x0c\x00\x00\x00WEBPVP8L\x00\x00\x00\x00".to_vec();
        let sha=format!("{:x}",Sha256::digest(&data));
        let m=serde_json::json!({"type":"maritime.chart.response","version":1,
            "product":"dwd-europe-analysis","representation":"lossless_webp","media_type":"image/webp",
            "filename":"dwd-europe-analysis.webp","request_id":"a".repeat(32),"sha256":sha,
            "source_sha256":"b".repeat(64),"size":data.len(),"width":2,"height":3});
        let (name,size)=parameters(&m,&"c".repeat(32)).unwrap();
        assert_eq!(name,format!("dwd-europe-analysis-{}.webp","a".repeat(32)));
        assert!(validate(&data,&m,size).is_ok());
        data[0]=0;
        assert!(validate(&data,&m,size).is_err());
        let mut bad=m.clone();bad["product"]=serde_json::json!("../escape");
        assert!(parameters(&bad,&"c".repeat(32)).is_err());
    }
}

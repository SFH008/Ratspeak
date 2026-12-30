//! Synthetic and real imagery export and offline catalogue. No Core changes.
use std::{fs,io::{Read,Write},path::{Path,PathBuf}};
use ratspeak_messenger::files;
use ratspeak_shell::{Shell,ShellError};
use serde::Serialize;
use serde_json::{json,Value};
use sha2::{Digest,Sha256};
use tauri::{ipc::Response,AppHandle,Manager,State};

const MAX_SIDECAR:u64=16*1024;
const MAX_ENTRIES:usize=2048;
fn err(s:&str)->ShellError{ShellError::internal(s)}
fn hex(s:&str,n:usize)->bool{s.len()==n&&s.bytes().all(|b|b.is_ascii_digit()||(b'a'..=b'f').contains(&b))}
fn profile(p:&str)->Option<(u64,u64,u64)>{
    match p{"compact"=>Some((325,175,96*1024)),"standard"=>Some((650,350,320*1024)),
        "detailed"=>Some((1300,700,1024*1024)),_=>None}
}
fn stamp(s:&str)->bool{
    let b=s.as_bytes();
    if b.len()!=20||b[4]!=b'-'||b[7]!=b'-'||b[10]!=b'T'||b[13]!=b':'||b[16]!=b':'||b[19]!=b'Z'{return false;}
    let n=|start:usize,end:usize|s.get(start..end).and_then(|v|{
        if v.bytes().all(|x|x.is_ascii_digit()){v.parse::<u32>().ok()}else{None}
    });
    let (Some(y),Some(m),Some(d),Some(h),Some(min),Some(sec))=(n(0,4),n(5,7),n(8,10),n(11,13),n(14,16),n(17,19)) else{return false};
    let days=match m{1|3|5|7|8|10|12=>31,4|6|9|11=>30,2 if y%4==0&&(y%100!=0||y%400==0)=>29,2=>28,_=>0};
    y>0&&d>0&&d<=days&&h<24&&min<60&&sec<60
}
fn synthetic_parameters(m:&Value,provider:&str,owner:&str,budget:u64)->Result<(String,u64),ShellError>{
    let rid=m["request_id"].as_str().unwrap_or("");
    let size=m["size"].as_u64().unwrap_or(0);
    let Some((w,h,cap))=profile(m["profile"].as_str().unwrap_or("")) else{return Err(err("Unknown imagery profile"));};
    if m.as_object().map_or(true,|v|v.len()!=19)||m["type"]!="maritime.satellite.response"||
        m["version"].as_u64()!=Some(1)||m["product"]!="synthetic-europe"||m["source_id"]!="OMCN:synthetic"||
        m["synthetic"].as_bool()!=Some(true)||!stamp(m["generated_at"].as_str().unwrap_or(""))||
        m["time_evidence"]!="generated_not_observed"||m["crs"]!="EPSG:4326"||m["bounds"]!=json!([-30,30,35,65])||
        m["width"].as_u64()!=Some(w)||m["height"].as_u64()!=Some(h)||m["representation"]!="lossless_webp"||
        m["media_type"]!="image/webp"||m["filename"]!="synthetic-europe.webp"||
        m["processing"]!="synthetic_lossless_pixel_verified"||!hex(rid,32)||!hex(provider,32)||!hex(owner,32)||owner==provider||
        !hex(m["sha256"].as_str().unwrap_or(""),64)||size==0||size>budget||budget>cap||
        serde_json::to_vec(m).map_or(true,|v|v.len()>8192){
        return Err(err("Invalid synthetic imagery metadata or budget"));
    }
    Ok((format!("synthetic-europe-{provider}-{owner}-{rid}.webp"),size))
}
// Keep the portable source-provenance contract identical to maritime_real_imagery.js.
// Native validation is independent of the dashboard and never fetches a source URL.
fn live_product(p:&str)->Option<(&'static str,&'static str,u64)>{
    match p{
        "mtg-infrared"=>Some(("mtg_fd:ir105_hrfi","MTG infrared 10.5 um",10)),
        "mtg-geocolour"=>Some(("mtg_fd:rgb_geocolour","MTG GeoColour RGB",10)),
        "msg-airmass"=>Some(("msg_fes:rgb_airmass","MSG Air Mass RGB",15)),
        "msg-water-vapour"=>Some(("msg_fes:wv062","MSG water vapour 6.2 um",15)),
        _=>None
    }
}
fn live_profile(p:&str)->Option<(u64,u64,u64)>{
    if p=="standard"{Some((650,350,384*1024))}else{profile(p)}
}
// Canonical UTC timestamps have already been validated; compare Gregorian
// seconds without a new dependency or local timezone. Stored archives do not
// become corrupt merely because their nominal observation is now historical.
fn utc_seconds(s:&str)->Option<i64>{
    if !stamp(s){return None;}
    let n=|a:usize,b:usize|s[a..b].parse::<i64>().ok();
    let (y,m,d,h,mi,se)=(n(0,4)?,n(5,7)?,n(8,10)?,n(11,13)?,n(14,16)?,n(17,19)?);
    let leap=y%4==0&&(y%100!=0||y%400==0);
    let yr=y-1;
    let before_month=[0i64,31,59,90,120,151,181,212,243,273,304,334];
    let days=365*yr+yr/4-yr/100+yr/400+before_month[(m-1) as usize]+d-1+
        if leap&&m>2{1}else{0};
    Some(days*86400+h*3600+mi*60+se)
}
fn selected_warning(warning:&str,layer:&str,nominal:&str)->bool{
    if warning.len()>256{return false;}
    let suffix=format!(" ISO8601 ({layer})");
    let Some(value)=warning.strip_prefix("99 Nearest value used: time=").and_then(|v|v.strip_suffix(suffix.as_str())) else{return false};
    if value==nominal{return true;}
    let Some(base)=nominal.strip_suffix('Z') else{return false};
    let Some(frac)=value.strip_prefix(base).and_then(|v|v.strip_prefix('.')).and_then(|v|v.strip_suffix('Z')) else{return false};
    (1..=6).contains(&frac.len())&&frac.bytes().all(|b|b==b'0')
}
fn live_parameters(m:&Value,provider:&str,owner:&str,budget:u64)->Result<(String,u64),ShellError>{
    const KEYS:[&str;34]=["type","version","request_id","product","name","source_id","synthetic","profile","layer",
        "source_url","source_sha256","source_size","capabilities_sha256","requested_observation_at",
        "selected_observation_at","time_evidence","wms_warning","nearest_value","advertised_cadence_minutes",
        "retrieved_at","crs","bounds","width","height","representation","media_type","size","sha256","filename",
        "attribution","licence","licence_url","changes","processing"];
    let bad=||err("Invalid real imagery metadata or budget");
    let product=m["product"].as_str().unwrap_or("");
    let (layer,name,cadence)=live_product(product).ok_or_else(||bad())?;
    let (w,h,cap)=live_profile(m["profile"].as_str().unwrap_or("")).ok_or_else(||bad())?;
    let rid=m["request_id"].as_str().unwrap_or("");
    let size=m["size"].as_u64().unwrap_or(0);
    let nominal=m["requested_observation_at"].as_str().unwrap_or("");
    let retrieved=m["retrieved_at"].as_str().unwrap_or("");
    let age=utc_seconds(retrieved).ok_or_else(||bad())?-utc_seconds(nominal).ok_or_else(||bad())?;
    let source_url=format!("https://view.eumetsat.int/geoserver/wms?SERVICE=WMS&VERSION=1.3.0&REQUEST=GetMap&LAYERS={}&STYLES=&CRS=EPSG%3A4326&BBOX=30%2C-30%2C65%2C35&WIDTH={w}&HEIGHT={h}&FORMAT=image%2Fpng&TIME={}&TRANSPARENT=FALSE&EXCEPTIONS=XML",
        layer.replace(':',"%3A"),nominal.replace(':',"%3A"));
    let attribution=format!("EUMETSAT Meteosat product {}{}", &retrieved[..4],
        if product=="mtg-geocolour"{"; NASA Black Marble static background"}else{""});
    let source_size=m["source_size"].as_u64().unwrap_or(0);
    let source_filename=format!("{product}.webp");
    let warning_ok=if m["wms_warning"].is_null(){
        m["selected_observation_at"].is_null()&&m["time_evidence"]=="advertised_wms_time_not_independently_verified"
    }else{
        m["selected_observation_at"]==nominal&&m["time_evidence"]=="wms_selected_time_not_independently_verified"&&
            m["wms_warning"].as_str().map_or(false,|v|selected_warning(v,layer,nominal))
    };
    if m.as_object().map_or(true,|v|v.len()!=KEYS.len()||KEYS.iter().any(|k|!v.contains_key(*k)))||
        m["type"]!="maritime.satellite.live.response"||m["version"].as_u64()!=Some(1)||
        m["name"]!=name||m["source_id"]!="EUMETSAT:EUMETView"||m["synthetic"].as_bool()!=Some(false)||
        m["layer"]!=layer||m["source_url"].as_str()!=Some(source_url.as_str())||m["advertised_cadence_minutes"].as_u64()!=Some(cadence)||
        !hex(m["source_sha256"].as_str().unwrap_or(""),64)||!hex(m["capabilities_sha256"].as_str().unwrap_or(""),64)||
        source_size==0||source_size>8*1024*1024||!(-300..=7200).contains(&age)||!warning_ok||
        !(m["nearest_value"].is_null()||matches!(m["nearest_value"].as_str(),Some("0"|"1"|"true"|"false")))||
        m["crs"]!="EPSG:4326"||m["bounds"]!=json!([-30,30,35,65])||
        m["width"].as_u64()!=Some(w)||m["height"].as_u64()!=Some(h)||m["representation"]!="lossless_webp"||
        m["media_type"]!="image/webp"||m["filename"].as_str()!=Some(source_filename.as_str())||
        m["processing"]!="wms_render_lossless_rgba_verified"||m["attribution"].as_str()!=Some(attribution.as_str())||
        m["licence"]!="CC-BY-4.0"||m["licence_url"]!="https://creativecommons.org/licenses/by/4.0/"||
        m["changes"]!="Regional WMS rendering; lossless PNG-to-WebP conversion."||
        !hex(rid,32)||!hex(provider,32)||!hex(owner,32)||owner==provider||
        !hex(m["sha256"].as_str().unwrap_or(""),64)||size==0||size>budget||budget>cap||
        serde_json::to_vec(m).map_or(true,|v|v.len()>8192){
        return Err(bad());
    }
    Ok((format!("{product}-{provider}-{owner}-{rid}.webp"),size))
}
fn parameters(m:&Value,provider:&str,owner:&str,budget:u64)->Result<(String,u64),ShellError>{
    if m["type"]=="maritime.satellite.live.response"{live_parameters(m,provider,owner,budget)}
    else{synthetic_parameters(m,provider,owner,budget)}
}
fn validate(data:&[u8],m:&Value,size:u64)->Result<(),ShellError>{
    if data.len() as u64!=size||format!("{:x}",Sha256::digest(data))!=m["sha256"].as_str().unwrap_or(""){
        return Err(err("Imagery size or checksum mismatch"));
    }
    if data.len()<26||&data[..4]!=b"RIFF"||&data[8..16]!=b"WEBPVP8L"||data[20]!=0x2f{
        return Err(err("Expected simple lossless WebP"));
    }
    let le=|i:usize|u32::from_le_bytes(data[i..i+4].try_into().unwrap()) as u64;
    let n=le(16);let bits=le(21);
    if le(4)!=size-8||n<5||20+n+n%2!=size||bits>>29!=0||(m["synthetic"].as_bool()==Some(true)&&bits>>28!=0)||
        Some((bits&0x3fff)+1)!=m["width"].as_u64()||Some(((bits>>14)&0x3fff)+1)!=m["height"].as_u64(){
        return Err(err("Imagery framing or dimensions mismatch"));
    }
    Ok(())
}
fn directory(app:&AppHandle)->Result<PathBuf,ShellError>{
    let base=app.path().download_dir().or_else(|_|app.path().home_dir().map(|p|p.join("Downloads")))
        .map_err(|_|err("Downloads unavailable"))?.join("Ratspeak").join("Imagery");
    match fs::symlink_metadata(&base){
        Ok(m) if !m.file_type().is_dir()=>Err(err("Imagery directory is not a real directory")),
        Ok(_)=>Ok(base),
        Err(e) if e.kind()==std::io::ErrorKind::NotFound=>Ok(base),
        Err(_)=>Err(err("Cannot check imagery directory"))
    }
}
fn bounded(path:&Path,limit:u64)->Result<Vec<u8>,ShellError>{
    let meta=fs::symlink_metadata(path).map_err(|_|err("Imagery file unavailable"))?;
    if !meta.file_type().is_file()||meta.len()>limit{return Err(err("Imagery file type or size rejected"));}
    let mut bytes=Vec::new();
    fs::File::open(path).map_err(|_|err("Cannot open imagery file"))?.take(limit+1)
        .read_to_end(&mut bytes).map_err(|_|err("Cannot read imagery file"))?;
    if bytes.len() as u64>limit{return Err(err("Imagery file exceeds limit"));}
    Ok(bytes)
}
fn name_ok(name:&str)->bool{
    let Some(s)=["synthetic-europe-","mtg-infrared-","mtg-geocolour-","msg-airmass-","msg-water-vapour-"]
        .iter().find_map(|prefix|name.strip_prefix(*prefix)).and_then(|s|s.strip_suffix(".webp")) else{return false};
    let parts:Vec<&str>=s.split('-').collect();
    parts.len()==3&&parts.iter().all(|p|hex(p,32))
}
fn record(dir:&Path,filename:&str)->Result<Value,ShellError>{
    if !name_ok(filename){return Err(err("Invalid imagery filename"));}
    let r:Value=serde_json::from_slice(&bounded(&dir.join(format!("{filename}.json")),MAX_SIDECAR)?)
        .map_err(|_|err("Invalid imagery provenance"))?;
    let (expected,_)=parameters(&r["manifest"],r["provider"].as_str().unwrap_or(""),
        r["owner"].as_str().unwrap_or(""),r["max_bytes"].as_u64().unwrap_or(0))?;
    if r.as_object().map_or(true,|v|v.len()!=6)||r["schema"].as_u64()!=Some(1)||
        r["filename"].as_str()!=Some(filename)||expected!=filename{return Err(err("Imagery provenance mismatch"));}
    Ok(r)
}
fn load(dir:&Path,filename:&str,sha:&str)->Result<Vec<u8>,ShellError>{
    let r=record(dir,filename)?;let m=&r["manifest"];
    if m["sha256"].as_str()!=Some(sha){return Err(err("Imagery selection changed; refresh library"));}
    let size=m["size"].as_u64().unwrap_or(0);
    let bytes=bounded(&dir.join(filename),size)?;
    validate(&bytes,m,size)?;Ok(bytes)
}
#[derive(Serialize)]
pub(crate) struct Entry{record:Value,file_status:&'static str}
#[derive(Serialize)]
pub(crate) struct Inventory{directory:String,entries:Vec<Entry>,invalid_metadata:usize,unregistered_files:usize}
fn scan(dir:&Path)->Result<Inventory,ShellError>{
    let mut result=Inventory{directory:dir.to_string_lossy().into_owned(),entries:vec![],invalid_metadata:0,unregistered_files:0};
    let items=match fs::read_dir(dir){Ok(v)=>v,Err(e) if e.kind()==std::io::ErrorKind::NotFound=>return Ok(result),
        Err(_)=>return Err(err("Cannot read imagery directory"))};
    for (i,item) in items.enumerate(){
        if i>=MAX_ENTRIES{return Err(err("Imagery inventory exceeds limit"));}
        let item=item.map_err(|_|err("Cannot read imagery directory entry"))?;
        let name=item.file_name();let Some(name)=name.to_str() else{continue};
        if let Some(filename)=name.strip_suffix(".json").filter(|n|name_ok(n)){
            let r=match record(dir,filename){Ok(r)=>r,Err(_)=>{result.invalid_metadata+=1;continue}};
            let state=match fs::symlink_metadata(dir.join(filename)){
                Ok(m) if m.file_type().is_file()&&Some(m.len())==r["manifest"]["size"].as_u64()=>"listed",
                Ok(_)=>"size_or_type_mismatch",
                Err(e) if e.kind()==std::io::ErrorKind::NotFound=>"missing",Err(_)=>"unavailable"
            };
            result.entries.push(Entry{record:r,file_status:state});
        }else if name.ends_with(".webp")&&!dir.join(format!("{name}.json")).exists(){result.unregistered_files+=1;}
    }
    fn sort_time(r:&Value)->Option<&str>{r["manifest"]["retrieved_at"].as_str().or_else(||r["manifest"]["generated_at"].as_str())}
    result.entries.sort_by(|a,b|sort_time(&b.record).cmp(&sort_time(&a.record))
        .then_with(||a.record["filename"].as_str().cmp(&b.record["filename"].as_str())));
    Ok(result)
}
fn existing(path:&Path,bytes:&[u8])->Result<bool,ShellError>{
    match fs::symlink_metadata(path){
        Ok(_)=>{if bounded(path,bytes.len() as u64)?!=bytes{return Err(err("Existing file differs; nothing overwritten"));}Ok(true)},
        Err(e) if e.kind()==std::io::ErrorKind::NotFound=>Ok(false),
        Err(_)=>Err(err("Cannot inspect existing imagery file"))
    }
}
fn publish(dir:&Path,staged:tempfile::TempPath,r:Value)->Result<String,ShellError>{
    let filename=r["filename"].as_str().ok_or_else(||err("Invalid imagery filename"))?;
    let m=&r["manifest"];let size=m["size"].as_u64().unwrap_or(0);
    let data=bounded(staged.as_ref(),size)?;validate(&data,m,size)?;
    let dest=dir.join(filename);let sidecar=dir.join(format!("{filename}.json"));
    let encoded=serde_json::to_vec_pretty(&r).map_err(|_|err("Cannot encode imagery provenance"))?;
    let has_meta=existing(&sidecar,&encoded)?;let has_data=existing(&dest,&data)?;
    // Publish attribution/provenance first. A failed image publication leaves a
    // missing-image record, not a newly exported unattributed weather image.
    if !has_meta{
        let mut f=tempfile::NamedTempFile::new_in(dir).map_err(|_|err("Cannot stage imagery provenance"))?;
        f.write_all(&encoded).map_err(|_|err("Cannot write imagery provenance"))?;
        f.as_file().sync_all().map_err(|_|err("Cannot sync imagery provenance"))?;
        f.persist_noclobber(&sidecar).map_err(|_|err("Cannot publish provenance without overwriting"))?;
    }
    if !has_data{staged.persist_noclobber(&dest).map_err(|_|err("Provenance saved but image publication failed; refresh library and retry"))?;}
    Ok(dest.to_string_lossy().into_owned())
}
#[tauri::command]
pub(crate) async fn save_maritime_imagery(app:AppHandle,shell:State<'_,Shell>,stored_name:String,
    manifest:Value,provider:String,owner:String,max_bytes:u64)->Result<String,ShellError>{
    let (filename,size)=parameters(&manifest,&provider,&owner,max_bytes)?;
    let dir=directory(&app)?;
    tokio::fs::create_dir_all(&dir).await.map_err(|_|err("Cannot create imagery directory"))?;
    let dir=directory(&app)?;
    let meta=files::metadata(&shell.link,&stored_name).await?;
    if meta.size!=size{return Err(err("Stored attachment size mismatch"));}
    let staged=tempfile::Builder::new().prefix(".imagery-").suffix(".part").tempfile_in(&dir)
        .map_err(|_|err("Cannot stage imagery export"))?.into_temp_path();
    files::save(&shell.link,&stored_name,&meta,staged.as_ref()).await?;
    let r=json!({"schema":1,"filename":filename,"provider":provider,"owner":owner,"max_bytes":max_bytes,"manifest":manifest});
    tauri::async_runtime::spawn_blocking(move||publish(&dir,staged,r)).await.map_err(|_|err("Imagery export task failed"))?
}
#[tauri::command]
pub(crate) async fn list_maritime_imagery(app:AppHandle)->Result<Inventory,ShellError>{
    let dir=directory(&app)?;
    tauri::async_runtime::spawn_blocking(move||scan(&dir)).await.map_err(|_|err("Imagery inventory task failed"))?
}
#[tauri::command]
pub(crate) async fn read_maritime_imagery(app:AppHandle,filename:String,sha256:String)->Result<Response,ShellError>{
    let dir=directory(&app)?;
    let bytes=tauri::async_runtime::spawn_blocking(move||load(&dir,&filename,&sha256)).await.map_err(|_|err("Imagery read task failed"))??;
    Ok(Response::new(bytes))
}

#[cfg(test)]
mod tests{
    use super::*;
    fn fixture()->(Value,Vec<u8>){
        let mut data=b"RIFF\x12\x00\x00\x00WEBPVP8L\x05\x00\x00\x00\x2f".to_vec();
        data.extend_from_slice(&(324u32|(174u32<<14)).to_le_bytes());data.push(0);
        let m=json!({"type":"maritime.satellite.response","version":1,"request_id":"a".repeat(32),
            "product":"synthetic-europe","source_id":"OMCN:synthetic","synthetic":true,"profile":"compact",
            "generated_at":"2026-12-30T09:00:00Z","time_evidence":"generated_not_observed","crs":"EPSG:4326",
            "bounds":[-30,30,35,65],"width":325,"height":175,"representation":"lossless_webp","media_type":"image/webp",
            "size":data.len(),"sha256":format!("{:x}",Sha256::digest(&data)),"filename":"synthetic-europe.webp",
            "processing":"synthetic_lossless_pixel_verified"});
        (m,data)
    }
    #[test]
    fn strict_native_manifest_and_framing(){
        let (m,data)=fixture();let provider="b".repeat(32);let owner="c".repeat(32);
        let (filename,size)=parameters(&m,&provider,&owner,98304).unwrap();
        assert!(name_ok(&filename));assert!(validate(&data,&m,size).is_ok());
        let mut bad=m.clone();bad["synthetic"]=json!(false);assert!(parameters(&bad,&provider,&owner,98304).is_err());
        assert!(parameters(&m,&provider,&owner,1).is_err());assert!(parameters(&m,&provider,&provider,98304).is_err());
        let mut wrong=data.clone();wrong[20]=0;assert!(validate(&wrong,&m,size).is_err());
    }
    #[test]
    fn offline_roundtrip_and_no_overwrite(){
        let dir=tempfile::tempdir().unwrap();let (m,data)=fixture();
        let p="b".repeat(32);let o="c".repeat(32);let (name,_)=parameters(&m,&p,&o,98304).unwrap();
        let r=json!({"schema":1,"filename":name,"provider":p,"owner":o,"max_bytes":98304,"manifest":m});
        let stage=||{let mut f=tempfile::NamedTempFile::new_in(dir.path()).unwrap();f.write_all(&data).unwrap();f.into_temp_path()};
        assert!(publish(dir.path(),stage(),r.clone()).is_ok());
        assert!(publish(dir.path(),stage(),r.clone()).is_ok());
        assert_eq!(scan(dir.path()).unwrap().entries.len(),1);
        assert_eq!(load(dir.path(),&name,m["sha256"].as_str().unwrap()).unwrap(),data);
        assert!(load(dir.path(),"../x.webp",m["sha256"].as_str().unwrap()).is_err());
        fs::write(dir.path().join(&name),b"changed").unwrap();
        assert!(publish(dir.path(),stage(),r).is_err());
        assert!(load(dir.path(),&name,m["sha256"].as_str().unwrap()).is_err());
        assert_eq!(fs::read(dir.path().join(&name)).unwrap(),b"changed");
    }
    fn live_fixture(product:&str,profile_id:&str)->(Value,Vec<u8>){
        let (w,h,_)=live_profile(profile_id).unwrap();
        let (layer,name,cadence)=live_product(product).unwrap();
        let mut data=b"RIFF\x12\x00\x00\x00WEBPVP8L\x05\x00\x00\x00\x2f".to_vec();
        // Minimal framing fixture, not a decoded image. Alpha is valid for real VP8L.
        data.extend_from_slice(&((w as u32-1)|((h as u32-1)<<14)|(1<<28)).to_le_bytes());data.push(0);
        let nominal="2026-12-30T10:10:00Z";
        let url=format!("https://view.eumetsat.int/geoserver/wms?SERVICE=WMS&VERSION=1.3.0&REQUEST=GetMap&LAYERS={}&STYLES=&CRS=EPSG%3A4326&BBOX=30%2C-30%2C65%2C35&WIDTH={w}&HEIGHT={h}&FORMAT=image%2Fpng&TIME=2026-12-30T10%3A10%3A00Z&TRANSPARENT=FALSE&EXCEPTIONS=XML",layer.replace(':',"%3A"));
        let m=json!({"type":"maritime.satellite.live.response","version":1,"request_id":"a".repeat(32),
            "product":product,"name":name,"source_id":"EUMETSAT:EUMETView","synthetic":false,"profile":profile_id,
            "layer":layer,"source_url":url,"source_sha256":"1".repeat(64),"source_size":35873,
            "capabilities_sha256":"2".repeat(64),"requested_observation_at":nominal,"selected_observation_at":nominal,
            "time_evidence":"wms_selected_time_not_independently_verified","wms_warning":format!("99 Nearest value used: time=2026-12-30T10:10:00.000Z ISO8601 ({layer})"),
            "nearest_value":"1","advertised_cadence_minutes":cadence,"retrieved_at":"2026-12-30T10:30:40Z",
            "crs":"EPSG:4326","bounds":[-30,30,35,65],"width":w,"height":h,"representation":"lossless_webp",
            "media_type":"image/webp","size":data.len(),"sha256":format!("{:x}",Sha256::digest(&data)),
            "filename":format!("{product}.webp"),"attribution":format!("EUMETSAT Meteosat product 2026{}",if product=="mtg-geocolour"{"; NASA Black Marble static background"}else{""}),
            "licence":"CC-BY-4.0","licence_url":"https://creativecommons.org/licenses/by/4.0/",
            "changes":"Regional WMS rendering; lossless PNG-to-WebP conversion.","processing":"wms_render_lossless_rgba_verified"});
        (m,data)
    }
    #[test]
    fn live_manifest_for_all_products_and_profiles(){
        let p="b".repeat(32);let o="c".repeat(32);
        for product in ["mtg-infrared","mtg-geocolour","msg-airmass","msg-water-vapour"]{
            for profile_id in ["compact","standard","detailed"]{
                let (m,data)=live_fixture(product,profile_id);
                let (_,_,budget)=live_profile(profile_id).unwrap();
                let (name,size)=parameters(&m,&p,&o,budget).unwrap();
                assert!(name_ok(&name));assert!(validate(&data,&m,size).is_ok());
                assert!(parameters(&m,&p,&o,budget+1).is_err());
                assert!(parameters(&m,&p,&o,1).is_err());
            }
        }
        let (m,_)=fixture();assert!(parameters(&m,&p,&o,96*1024).is_ok());
    }
    #[test]
    fn reject_changed_time_source_attribution_and_missing_nullable_fields(){
        let (m,data)=live_fixture("mtg-geocolour","compact");
        let p="b".repeat(32);let o="c".repeat(32);
        for (k,v) in [
            ("synthetic",json!(true)),("source_url",json!("https://example.com")),
            ("source_size",json!(0)),("attribution",json!("EUMETSAT Meteosat product 2026")),
            ("licence",json!("none")),("time_evidence",json!("independently verified")),
            ("selected_observation_at",Value::Null),("wms_warning",json!("unknown")),
            ("retrieved_at",json!("2026-12-30T13:00:00Z")),("width",json!(326)),
            ("capabilities_sha256",json!("bad")),("filename",json!("../out.webp"))
        ]{
            let mut bad=m.clone();bad[k]=v;assert!(parameters(&bad,&p,&o,98304).is_err(),"{k}");
        }
        let mut nominal=m.clone();nominal["wms_warning"]=Value::Null;nominal["selected_observation_at"]=Value::Null;
        nominal["time_evidence"]=json!("advertised_wms_time_not_independently_verified");
        assert!(parameters(&nominal,&p,&o,98304).is_ok());
        nominal.as_object_mut().unwrap().remove("wms_warning");
        assert!(parameters(&nominal,&p,&o,98304).is_err());
        assert_eq!(utc_seconds("2027-01-01T00:00:00Z").unwrap()-utc_seconds("2026-12-31T23:59:59Z").unwrap(),1);
        assert!(utc_seconds("2026-02-29T00:00:00Z").is_none());
        let mut wrong=data.clone();wrong[24]|=32;
        let mut changed=m.clone();changed["sha256"]=json!(format!("{:x}",Sha256::digest(&wrong)));
        assert!(validate(&wrong,&changed,wrong.len() as u64).is_err());
    }
    #[test]
    fn live_and_synthetic_offline_coexist_without_overwriting(){
        let dir=tempfile::tempdir().unwrap();
        let p="b".repeat(32);let o="c".repeat(32);
        for (m,data) in [fixture(),live_fixture("mtg-geocolour","compact")]{
            let (name,_)=parameters(&m,&p,&o,98304).unwrap();
            let r=json!({"schema":1,"filename":name,"provider":p,"owner":o,"max_bytes":98304,"manifest":m});
            let stage=||{let mut f=tempfile::NamedTempFile::new_in(dir.path()).unwrap();f.write_all(&data).unwrap();f.into_temp_path()};
            assert!(publish(dir.path(),stage(),r.clone()).is_ok());
            assert!(publish(dir.path(),stage(),r.clone()).is_ok());
            assert_eq!(load(dir.path(),&name,m["sha256"].as_str().unwrap()).unwrap(),data);
            assert!(dir.path().join(format!("{name}.json")).is_file());
        }
        let entries=scan(dir.path()).unwrap().entries;
        assert_eq!(entries.len(),2);
        assert_eq!(entries[0].record["manifest"]["product"],"mtg-geocolour");
    }

}

const {test}=require('node:test');
const assert=require('node:assert/strict');
const {webcrypto,createHash}=require('node:crypto');
const fs=require('node:fs');
const path=require('node:path');
const library=require('../../dashboard/static/js/maritime_chart_library.js');
const raw=Buffer.from('UklGRh4AAABXRUJQVlA4TBEAAAAvAYAAAAdQiirUo/+BiOh/AAA=','base64');
const sha=createHash('sha256').update(raw).digest('hex');
const rid='a'.repeat(32);
const record={schema:1,filename:'dwd-europe-analysis-'+rid+'.webp',provider:'b'.repeat(32),
    manifest:{type:'maritime.chart.response',version:1,request_id:rid,product:'dwd-europe-analysis',
        representation:'lossless_webp',media_type:'image/webp',filename:'dwd-europe-analysis.webp',
        width:2,height:3,size:raw.length,sha256:sha,source_sha256:'c'.repeat(64),source_size:79,
        source_id:'DWD:charts',source_url:'https://opendata.dwd.de/weather/charts/analysis/example.png',
        retrieved_at:'2026-12-29T20:21:44Z',publisher_modified_at:'2026-12-29T14:42:32Z',
        filename_time:'2026-12-29T12:00:00Z',valid_at:null,processing:'lossless_pixel_verified'}};
const entry={record,file_status:'listed'};
test('accepts registered chart and exact native selection',()=>{
    assert(library.validRecord(record));
    assert.deepEqual(library.argsFor(entry),{filename:record.filename,sha256:sha});
});
test('rejects unsafe and changed selection',()=>{
    for(const bad of [{...record,filename:'../x.webp'},{...record,filename:'some-other.webp'},
        {...record,provider:'not-a-provider'},{...record,manifest:{...record.manifest,size:17*1024*1024}}]){
        assert(!library.validRecord(bad));assert.throws(()=>library.argsFor({record:bad,file_status:'listed'}));
    }
    assert.throws(()=>library.argsFor({...entry,file_status:'missing'}));
});
test('inventory reports invalid and unregistered, deduplicates entries',()=>{
    const r=library.inventory({directory:'/local/charts',entries:[entry,entry,{record:{},file_status:'listed'}],invalid_metadata:1,unregistered_files:2});
    assert.equal(r.entries.length,1);assert.equal(r.invalid_metadata,3);assert.equal(r.unregistered_files,2);
});
test('offline read invokes only local command with selected filename and checksum',async()=>{
    let calls=0;
    const blob=await library.readVerified(async(name,args)=>{
        calls++;assert.equal(name,'read_maritime_chart');assert.deepEqual(args,{filename:record.filename,sha256:sha});
        return raw;
    },entry,webcrypto);
    assert.equal(calls,1);assert.equal(blob.type,'image/webp');
    assert.deepEqual(Buffer.from(await blob.arrayBuffer()),raw);
});
test('rejects nonbinary, changed and truncated bytes',async()=>{
    await assert.rejects(library.readVerified(async()=>[...raw],entry,webcrypto),/binary/);
    const bad=Buffer.from(raw);bad[10]^=1;
    await assert.rejects(library.readVerified(async()=>bad,entry,webcrypto),/checksum/);
    await assert.rejects(library.readVerified(async()=>raw.subarray(1),entry,webcrypto),/size/);
});
test('all local chart commands registered in both Tauri and dashboard routing',()=>{
    const root=path.join(__dirname,'../..');
    const state=fs.readFileSync(path.join(root,'dashboard/static/js/state.js'),'utf8');
    const lib=fs.readFileSync(path.join(root,'src-tauri/src/lib.rs'),'utf8');
    for(const command of ['list_maritime_charts','read_maritime_chart','delete_maritime_chart']){
        assert(state.includes("'"+command+"'"));assert(lib.includes('maritime_chart_library::'+command+','));
    }
});

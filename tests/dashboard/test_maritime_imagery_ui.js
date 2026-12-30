const {test}=require('node:test');
const assert=require('node:assert/strict');
const {webcrypto,createHash}=require('node:crypto');
const fs=require('node:fs');
const path=require('node:path');
const p=require('../../dashboard/static/js/maritime_imagery.js');
const ui=require('../../dashboard/static/js/maritime_imagery_ui.js');
const owner='a'.repeat(32),provider='b'.repeat(32),rid='c'.repeat(32),identity='d'.repeat(32);
const timestamp='2026-12-30T09:00:00Z',now=Date.parse(timestamp);
const svc={type:'weather',product:'satellite.test.image',inventory:'synthetic_only',sourceId:'OMCN:synthetic',
    synthetic:true,products:['synthetic-europe'],profiles:Object.entries(p.PROFILES).map(([id,[width,height,maxBytes]])=>({id,width,height,maxBytes})),
    representations:['lossless_webp'],bounds:[-30,30,35,65],crs:'EPSG:4326'};
const c={product:p.PRODUCT,profile:'compact',maxBytes:98304};
const query={direction:'outbound',source:owner,destination:provider,content:JSON.stringify({type:'maritime.service.capabilities.request',version:1,request_id:rid})};
const reply=(services=[svc])=>({direction:'inbound',source:provider,destination:owner,
    content:JSON.stringify({type:'maritime.service.capabilities.response',version:1,request_id:rid,observed_at:timestamp,services})});
const cap=()=>ui.latestCapabilities([query,reply()],owner,provider,now);
const bytes=Buffer.alloc(26);
bytes.write('RIFF',0);bytes.writeUInt32LE(18,4);bytes.write('WEBPVP8L',8);
bytes.writeUInt32LE(5,16);bytes[20]=0x2f;bytes.writeUInt32LE(324|(174<<14),21);
const m={type:p.RESPONSE,version:1,request_id:rid,product:p.PRODUCT,source_id:'OMCN:synthetic',synthetic:true,profile:'compact',
    generated_at:timestamp,time_evidence:'generated_not_observed',crs:'EPSG:4326',bounds:[-30,30,35,65],width:325,height:175,
    representation:'lossless_webp',media_type:'image/webp',size:bytes.length,sha256:createHash('sha256').update(bytes).digest('hex'),
    filename:'synthetic-europe.webp',processing:'synthetic_lossless_pixel_verified'};
const record={schema:1,filename:'synthetic-europe-'+provider+'-'+owner+'-'+rid+'.webp',provider,owner,max_bytes:c.maxBytes,manifest:m};
const entry={record,file_status:'listed'};
test('only correlated synthetic capabilities, exact profiles, no stale fallback after conflicting capability',()=>{
    assert.deepEqual(cap().profiles,{compact:98304,standard:327680,detailed:1048576});
    assert.equal(ui.latestCapabilities([reply()],owner,provider,now),null);
    assert.equal(ui.latestCapabilities([query,{...reply(),source:identity}],owner,provider,now),null);
    for(const bad of [{synthetic:false},{products:['mtg-infrared']},{profiles:[{id:'compact',width:326,height:175,maxBytes:1}]},
        {profiles:[svc.profiles[0],svc.profiles[0]]},{representations:['original_png']}])
        assert.equal(ui.latestCapabilities([query,reply([{...svc,...bad}])],owner,provider,now).profiles,null);
    assert.equal(ui.latestCapabilities([query,reply(),reply([])],owner,provider,now).profiles,null);
    const later='f'.repeat(32),q2={...query,content:JSON.stringify({type:'maritime.service.capabilities.request',version:1,request_id:later})};
    const r2={...reply(),content:JSON.stringify({type:'maritime.service.capabilities.response',version:1,request_id:later,
        observed_at:'2026-12-30T09:00:01Z',services:[svc]})};
    assert.deepEqual(ui.latestCapabilities([query,reply(),reply([]),q2,r2],owner,provider,now+1000).profiles,cap().profiles);
});
test('manual submission preserves Core identity, provider, profile and byte limit',()=>{
    const args=ui.requestArgs(identity,provider,rid,c,cap());
    assert.equal(args.identity_hash,identity);assert.equal(args.dest_hash,provider);
    assert.equal(args.client_msg_id,'out_'+rid);assert.deepEqual(JSON.parse(args.content),p.request(rid,c));
    assert.throws(()=>ui.requestArgs(identity,provider,rid,c,null));
    assert.throws(()=>ui.requestArgs(identity,provider,rid,c,{profiles:{compact:1}}));
    assert.throws(()=>ui.requestArgs(identity,provider,rid,{...c,product:'mtg-infrared'},cap()));
});
test('only one unambiguous received reply is viewable',()=>{
    const r={conflict:false,rejected:0,replies:[{}],errors:[]};
    assert(ui.eligible(r));
    for(const bad of [{conflict:true},{rejected:1},{replies:[]},{replies:[{},{}]},{errors:['imagery_too_large']}])
        assert(!ui.eligible({...r,...bad}));
});
test('offline catalogue validates provenance, explicit request budget, filename and duplicate entries',()=>{
    assert(ui.validRecord(record));
    for(const bad of [{filename:'../x.webp'},{max_bytes:1},{owner:provider},{manifest:{...m,synthetic:false}},
        {manifest:{...m,profile:'standard'}}])assert(!ui.validRecord({...record,...bad}));
    const data=ui.inventory({directory:'/example',entries:[entry,entry,{...entry,file_status:'unknown'}],invalid_metadata:1,unregistered_files:2});
    assert.equal(data.entries.length,1);assert.equal(data.invalid_metadata,3);assert.equal(data.unregistered_files,2);
});
test('offline read uses only native local command and rechecks checksum and dimensions',async()=>{
    const invoke=async(command,args)=>{
        assert.equal(command,'read_maritime_imagery');assert.deepEqual(args,{filename:record.filename,sha256:m.sha256});
        return bytes;
    };
    assert.equal((await ui.readVerified(invoke,entry,webcrypto)).size,bytes.length);
    await assert.rejects(ui.readVerified(invoke,{...entry,file_status:'missing'},webcrypto));
    const bad=Buffer.from(bytes);bad[20]=0;
    await assert.rejects(ui.readVerified(async()=>bad,entry,webcrypto),/checksum/);
});
test('imagery controls are in the dedicated view and script order is correct',()=>{
    const html=fs.readFileSync(path.join(__dirname,'../../dashboard/index.html'),'utf8');
    const view=html.slice(html.indexOf('id="view-weather-imagery"'),html.indexOf('id="view-message"'));
    for(const id of ['mi-form','mi-product','mi-profile','mi-provider','mi-capabilities','mi-history','mi-viewer','mi-image','mi-library','mi-save'])
        assert(view.includes('id="'+id+'"'),id);
    assert(html.indexOf('maritime_imagery.js?')<html.indexOf('maritime_imagery_ui.js?'));
    assert(view.includes('not independently verified scans'));
    assert(html.indexOf('maritime_imagery.js?')<html.indexOf('maritime_real_imagery.js?'));
    assert(html.indexOf('maritime_real_imagery.js?')<html.indexOf('maritime_imagery_ui.js?'));
    for(const id of ['mi-product-filter','mi-attribution','mi-view-provenance'])assert(view.includes('id="'+id+'"'));
});

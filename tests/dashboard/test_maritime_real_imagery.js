const {test}=require('node:test');
const assert=require('node:assert/strict');
const {webcrypto,createHash}=require('node:crypto');
const p=require('../../dashboard/static/js/maritime_real_imagery.js');
const synthetic=require('../../dashboard/static/js/maritime_imagery.js');
const {sendRequest,receive}=require('../../services/maritime/imagery_probe.cjs');
const owner='a'.repeat(32),provider='b'.repeat(32),rid='c'.repeat(32),id='d'.repeat(32);
const c={product:'mtg-geocolour',profile:'compact',maxBytes:98304};
const req=p.request(rid,c);
const bytes=Buffer.alloc(26);
bytes.write('RIFF',0);bytes.writeUInt32LE(18,4);bytes.write('WEBPVP8L',8);
bytes.writeUInt32LE(5,16);bytes[20]=0x2f;bytes.writeUInt32LE(324|(174<<14)|(1<<28),21);
const sha=b=>createHash('sha256').update(b).digest('hex');
const time='2026-12-30T09:50:00Z',layer='mtg_fd:rgb_geocolour';
const m={type:p.RESPONSE,version:1,request_id:rid,product:c.product,name:p.PRODUCTS[c.product][1],
    source_id:'EUMETSAT:EUMETView',synthetic:false,profile:'compact',layer,source_url:p.sourceUrl(layer,325,175,time),
    source_sha256:'1'.repeat(64),source_size:12345,capabilities_sha256:'2'.repeat(64),requested_observation_at:time,
    selected_observation_at:time,time_evidence:'wms_selected_time_not_independently_verified',
    wms_warning:'99 Nearest value used: time=2026-12-30T09:50:00.000Z ISO8601 ('+layer+')',nearest_value:'1',
    advertised_cadence_minutes:10,retrieved_at:'2026-12-30T10:15:45Z',crs:'EPSG:4326',bounds:[-30,30,35,65],
    width:325,height:175,representation:'lossless_webp',media_type:'image/webp',size:bytes.length,sha256:sha(bytes),
    filename:c.product+'.webp',attribution:'EUMETSAT Meteosat product 2026; NASA Black Marble static background',
    licence:'CC-BY-4.0',licence_url:'https://creativecommons.org/licenses/by/4.0/',
    changes:'Regional WMS rendering; lossless PNG-to-WebP conversion.',processing:'wms_render_lossless_rgba_verified'};
const out={direction:'outbound',source:owner,destination:provider,content:JSON.stringify(req)};
const inbound=(manifest=m,attachments=[{filename:m.filename,stored_name:'fixture'}])=>
    ({direction:'inbound',source:provider,destination:owner,content:JSON.stringify(manifest),attachments});
test('four products and separate real profile budgets',()=>{
    assert.equal(Object.keys(p.PRODUCTS).length,4);
    for(const product of Object.keys(p.PRODUCTS))for(const profile of Object.keys(p.PROFILES))
        assert.deepEqual(p.request(rid,{product,profile,maxBytes:p.PROFILES[profile][2]}).imagery,
            {product,profile,maxBytes:p.PROFILES[profile][2]});
    for(const bad of [{product:'synthetic-europe'},{product:'constructor'},{profile:'auto'},
        {maxBytes:98305},{maxBytes:true},{url:'x'}])assert.throws(()=>p.normalize({...c,...bad}));
    assert.equal(p.PROFILES.standard[2],393216);
    assert.equal(synthetic.PROFILES.standard[2],327680);
});
test('live provenance, correct time evidence and no false verified claim',()=>{
    assert(p.validManifest(m,c,rid));
    const nominal={...m,selected_observation_at:null,wms_warning:null,time_evidence:'advertised_wms_time_not_independently_verified'};
    assert(p.validManifest(nominal,c,rid));
    for(const bad of [{synthetic:true},{source_url:'https://example.com'},{source_size:0},{source_sha256:'x'},
        {capabilities_sha256:'x'},{attribution:'EUMETSAT Meteosat product 2026'},{licence:'none'},
        {requested_observation_at:'2026-12-30T09:40:00Z'},{selected_observation_at:null},
        {retrieved_at:'2026-12-30T12:15:45Z'},{time_evidence:'independently_verified'},{wms_warning:'unknown warning'},
        {wms_warning:m.wms_warning.replace('09:50','09:40')},{layer:'x'},{width:326},{request_id:id}])
        assert(!p.validManifest({...m,...bad},c,rid),JSON.stringify(bad));
    assert(!p.validManifest({...nominal,selected_observation_at:time},c,rid));
});
test('separate conversation correlations and conflicting replies',()=>{
    const r=p.records([out,inbound(),inbound()],owner,provider)[0];
    assert.equal(r.replies.length,1);
    assert.equal(synthetic.records([out,inbound()],owner,provider).length,0);
    const synOut={...out,content:JSON.stringify(synthetic.request(rid,{product:synthetic.PRODUCT,profile:'compact',maxBytes:98304}))};
    assert.equal(p.records([synOut,inbound()],owner,provider).length,0);
    assert.equal(p.records([out,{...inbound(),source:id}],owner,provider)[0].replies.length,0);
    assert.equal(p.records([out,inbound(m,[])],owner,provider)[0].rejected,1);
    assert.equal(p.records([out,inbound(),inbound(m,[{filename:m.filename,stored_name:'other'}])],owner,provider)[0].replies.length,2);
    assert.equal(p.records([out,{...out,content:JSON.stringify(p.request(rid,{...c,maxBytes:1}))}],owner,provider)[0].conflict,true);
});
test('lossless alpha support, checksum and version bits',async()=>{
    assert.equal((await p.verifyBlob(new Blob([bytes]),m,c,rid,webcrypto)).size,bytes.length);
    const bad=Buffer.from(bytes);bad[20]=0;
    await assert.rejects(p.verifyBlob(new Blob([bad]),m,c,rid,webcrypto),/checksum/);
    await assert.rejects(p.verifyBlob(new Blob([bad]),{...m,sha256:sha(bad)},c,rid,webcrypto),/lossless/);
    const wrong=Buffer.from(bytes);wrong[24]|=32;
    await assert.rejects(p.verifyBlob(new Blob([wrong]),{...m,sha256:sha(wrong)},c,rid,webcrypto),/framing/);
});
test('manual probe uses existing Core and verifies chunked attachment',async()=>{
    const call=(cmd,args,binary)=>{
        if(cmd==='api_identity')return {exists:true,hash:id,lxmf_destination:owner};
        if(cmd==='send_lxmf_message'){
            assert.equal(args.args.dest_hash,provider);
            assert.deepEqual(JSON.parse(args.args.content),req);
            return {msg_id:'x',client_msg_id:'out_'+rid};
        }
        if(cmd==='api_conversation')return [out,inbound()];
        if(cmd==='api_file_metadata')return {size:bytes.length,chunk_bytes:7};
        if(cmd==='api_file_read_chunk'){
            assert(binary);return bytes.subarray(args.offset,args.offset+args.length);
        }
        throw Error(cmd);
    };
    assert.equal(sendRequest(call,provider,req,'Maritime live imagery request'),rid);
    const reply=await receive(call,provider,rid,p);
    assert.deepEqual(reply.bytes,bytes);
    assert.equal(reply.owner,owner);
    assert.equal(reply.maxBytes,c.maxBytes);
});

const {test}=require('node:test');
const assert=require('node:assert/strict');
const {webcrypto,createHash}=require('node:crypto');
const p=require('../../dashboard/static/js/maritime_imagery.js');
const {submit,receive}=require('../../services/maritime/imagery_probe.cjs');
const owner='a'.repeat(32),provider='b'.repeat(32),rid='c'.repeat(32),id='d'.repeat(32);
const c={product:p.PRODUCT,profile:'compact',maxBytes:98304};
const req=p.request(rid,c);
// Minimal framing fixture; decoded pixels are tested by Python with actual WebP.
const bytes=Buffer.alloc(26);
bytes.write('RIFF',0);bytes.writeUInt32LE(18,4);bytes.write('WEBPVP8L',8);
bytes.writeUInt32LE(5,16);bytes[20]=0x2f;bytes.writeUInt32LE(324|(174<<14),21);
const sha=b=>createHash('sha256').update(b).digest('hex');
const m={type:p.RESPONSE,version:1,request_id:rid,product:p.PRODUCT,source_id:'OMCN:synthetic',
    synthetic:true,profile:'compact',generated_at:'2026-12-30T09:00:00Z',time_evidence:'generated_not_observed',
    crs:'EPSG:4326',bounds:[-30,30,35,65],width:325,height:175,representation:'lossless_webp',
    media_type:'image/webp',size:bytes.length,sha256:sha(bytes),filename:'synthetic-europe.webp',
    processing:'synthetic_lossless_pixel_verified'};
const out={direction:'outbound',source:owner,destination:provider,content:JSON.stringify(req)};
const inbound=(manifest=m,attachments=[{filename:m.filename,stored_name:'fixture'}])=>
    ({direction:'inbound',source:provider,destination:owner,content:JSON.stringify(manifest),attachments});
test('explicit profiles and synthetic only',()=>{
    for(const bad of [{product:'mtg-infrared'},{profile:'constructor'},{maxBytes:98305},{maxBytes:true},{url:'x'}])
        assert.throws(()=>p.normalize({...c,...bad}));
    assert.deepEqual(p.normalize(c),c);
    for(const profile of Object.keys(p.PROFILES))assert.equal(p.request(rid,{...c,profile,maxBytes:1}).imagery.profile,profile);
});
test('correlation and rejection',()=>{
    let r=p.records([out,inbound(),inbound()],owner,provider)[0];
    assert.equal(r.replies.length,1);
    assert.equal(p.records([inbound()],owner,provider).length,0);
    assert.equal(p.records([out,{...inbound(),source:id}],owner,provider)[0].replies.length,0);
    for(const bad of [{synthetic:false},{width:326},{request_id:id},{generated_at:'2026-02-31T00:00:00Z'},{source_id:'EUMETSAT:EUMETView'}]){
        r=p.records([out,inbound({...m,...bad})],owner,provider)[0];
        assert.equal(r.replies.length,0);
    }
    assert.equal(p.records([out,inbound(m,[])],owner,provider)[0].rejected,1);
    assert.equal(p.records([out,inbound(),inbound(m,[{filename:m.filename,stored_name:'different'}])],owner,provider)[0].replies.length,2);
    assert.equal(p.records([out,{...out,content:JSON.stringify(p.request(rid,{...c,maxBytes:1}))}],owner,provider)[0].conflict,true);
});
test('checksum and lossless framing gate',async()=>{
    assert.equal((await p.verifyBlob(new Blob([bytes]),m,c,rid,webcrypto)).size,bytes.length);
    const bad=Buffer.from(bytes);bad[20]=0;
    await assert.rejects(p.verifyBlob(new Blob([bad]),m,c,rid,webcrypto),/checksum/);
    await assert.rejects(p.verifyBlob(new Blob([bad]),{...m,sha256:sha(bad)},c,rid,webcrypto),/lossless/);
});
test('terminal adapter uses Core commands and verifies attachment in chunks',async()=>{
    const calls=[];
    const call=(cmd,args,binary)=>{
        calls.push(cmd);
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
    assert.equal(submit(call,provider,'compact',c.maxBytes,rid),rid);
    assert.deepEqual((await receive(call,provider,rid)).bytes,bytes);
    assert.equal(calls.filter(x=>x==='api_file_read_chunk').length,4);
    await assert.rejects(receive((cmd,args,binary)=>cmd==='api_file_read_chunk'?Buffer.alloc(0):call(cmd,args,binary),provider,rid),/Incomplete/);
});

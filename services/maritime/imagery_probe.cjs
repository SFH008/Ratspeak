#!/usr/bin/env node
'use strict';
// Manual terminal diagnostic using existing Core IPC commands only.
const {execFileSync}=require('node:child_process');
const {randomBytes,webcrypto}=require('node:crypto');
const fs=require('node:fs');
const path=require('node:path');
const assert=require('node:assert/strict');
const protocol=require('../../dashboard/static/js/maritime_imagery.js');
const hash=x=>typeof x==='string'&&/^[a-f0-9]{32}$/.test(x);
const COMMANDS=new Set(['api_identity','send_lxmf_message','api_conversation','api_file_metadata','api_file_read_chunk']);
function terminal(ctl,dataDir){
    return (command,args={},binary=false)=>{
        assert(COMMANDS.has(command)&&binary===(command==='api_file_read_chunk'));
        const data=execFileSync(ctl,['--data-dir',dataDir,command,JSON.stringify(args)],
            {timeout:15000,maxBuffer:32*1024*1024,stdio:['ignore','pipe','pipe']});
        return binary?data:JSON.parse(data.toString('utf8'));
    };
}
function active(call){
    const i=call('api_identity');
    assert(i.exists&&hash(i.hash)&&hash(i.lxmf_destination),'No active identity');
    return {hash:i.hash,destination:i.lxmf_destination};
}
function sendRequest(call,provider,m,title){
    const rid=m.request_id;
    assert(hash(rid),'Invalid request ID');
    assert(hash(provider),'Invalid provider address');
    const owner=active(call);
    assert.notEqual(owner.destination,provider,'Select a separate provider');
    const args={dest_hash:provider,identity_hash:owner.hash,title,
        delivery_method:'auto',client_msg_id:'out_'+rid,renderer:0,content:JSON.stringify(m)};
    // Print the ID before submission; no automated retry on uncertain acceptance.
    console.log('REQUEST ID:',rid);
    const r=call('send_lxmf_message',{args});
    assert(r?.msg_id&&!r.cancelled&&(!r.client_msg_id||r.client_msg_id===args.client_msg_id),
        'Acceptance not confirmed; inspect conversation before retrying');
    return rid;
}
function submit(call,provider,profile,maxBytes,rid=randomBytes(16).toString('hex')){
    return sendRequest(call,provider,protocol.request(rid,{product:protocol.PRODUCT,profile,maxBytes}),'Maritime synthetic imagery request');
}
async function receive(call,provider,rid,protocolImpl=protocol){
    assert(hash(provider)&&hash(rid),'Invalid provider or request ID');
    const owner=active(call);
    const r=protocolImpl.records(call('api_conversation',{destHash:provider}),owner.destination,provider).find(x=>x.id===rid);
    assert(r,'Request not found');
    assert(!r.conflict&&!r.rejected&&!r.errors.length&&r.replies.length===1,
        'No unique eligible reply; provider errors: '+r.errors.join(', '));
    assert.deepEqual(active(call),owner,'Identity changed');
    const {manifest:m,storedName}=r.replies[0],meta=call('api_file_metadata',{storedName});
    assert.equal(meta.size,m.size,'Stored size mismatch');
    assert(Number.isSafeInteger(meta.chunk_bytes)&&meta.chunk_bytes>0,'Invalid chunk size');
    const chunks=[];
    for(let offset=0;offset<m.size;){
        const length=Math.min(meta.chunk_bytes,65536,m.size-offset);
        const b=call('api_file_read_chunk',{storedName,offset,length},true);
        assert(Buffer.isBuffer(b)&&b.length===length,'Incomplete attachment chunk');
        chunks.push(b);offset+=length;
    }
    assert.deepEqual(active(call),owner,'Identity changed');
    const blob=await protocolImpl.verifyBlob(new Blob(chunks),m,r.imagery,rid,webcrypto);
    return {manifest:m,bytes:Buffer.from(await blob.arrayBuffer()),owner:owner.destination,maxBytes:r.imagery.maxBytes};
}
async function main(){
    const [ctl,dir,mode,provider,value,extra]=process.argv.slice(2);
    if(!ctl||!dir||!provider||!value||!['submit','verify'].includes(mode))
        throw new Error('Usage: imagery_probe.cjs CTL DATA_DIR submit PROVIDER PROFILE [maxBytes] | verify PROVIDER REQUEST_ID [new-output.webp]');
    const call=terminal(path.resolve(ctl),path.resolve(dir));
    if(mode==='submit'){
        assert(Object.hasOwn(protocol.PROFILES,value),'Unknown profile');
        submit(call,provider,value,extra===undefined?protocol.PROFILES[value][2]:Number(extra));
        console.log('QUEUED — synthetic test only; read replies before retrying.');
    }else{
        const {manifest,bytes}=await receive(call,provider,value);
        if(extra){
            assert(extra.endsWith('.webp'),'Choose a new .webp output');
            fs.writeFileSync(extra,bytes,{flag:'wx',mode:0o600});
            console.log('SAVED:',extra);
        }
        console.log(JSON.stringify(manifest,null,2));
        console.log('WS3-16D ATTACHMENT INTEGRITY: PASS — correlated synthetic reply, SHA-256, lossless WebP framing and dimensions; not decoded pixel validation or a live observation. Sender signature evidence unavailable in client API.');
    }
}
module.exports={submit,receive,terminal,active,sendRequest};
if(require.main===module)main().catch(e=>{console.error('STOP:',e.message);process.exitCode=1;});

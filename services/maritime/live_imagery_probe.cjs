#!/usr/bin/env node
'use strict';
// Manual terminal acceptance only; the desktop remains synthetic-only in 16F-2.
const {randomBytes}=require('node:crypto');
const fs=require('node:fs');
const path=require('node:path');
const assert=require('node:assert/strict');
const protocol=require('../../dashboard/static/js/maritime_real_imagery.js');
const {terminal,sendRequest,receive}=require('./imagery_probe.cjs');

async function main(){
    const [ctl,dir,mode,provider,value,extra,budget]=process.argv.slice(2);
    if(!ctl||!dir||!provider||!['capabilities','submit','verify'].includes(mode))
        throw new Error('Usage: live_imagery_probe.cjs CTL DATA_DIR capabilities PROVIDER | submit PROVIDER PRODUCT PROFILE [maxBytes] | verify PROVIDER REQUEST_ID [new-output-directory]');
    const call=terminal(path.resolve(ctl),path.resolve(dir));
    if(mode==='capabilities'){
        assert(value===undefined,'Unexpected argument');
        sendRequest(call,provider,{type:'maritime.service.capabilities.request',version:1,
            request_id:randomBytes(16).toString('hex')},'Maritime service capabilities request');
        console.log('QUEUED — inspect the correlated capability reply before submitting.');
    }else if(mode==='submit'){
        assert(Object.hasOwn(protocol.PRODUCTS,value)&&Object.hasOwn(protocol.PROFILES,extra),'Unknown product or profile');
        const m=protocol.request(randomBytes(16).toString('hex'),{product:value,profile:extra,
            maxBytes:budget===undefined?protocol.PROFILES[extra][2]:Number(budget)});
        sendRequest(call,provider,m,'Maritime live imagery request');
        console.log('QUEUED — review replies before retrying.');
    }else{
        assert(value&&budget===undefined,'Supply request ID and optional new directory');
        const {manifest,bytes,owner,maxBytes}=await receive(call,provider,value,protocol);
        if(extra){
            // Keep the attribution, licence, source and time evidence together with the image.
            const out=path.resolve(extra);
            fs.mkdirSync(out,{mode:0o700});
            fs.writeFileSync(path.join(out,'metadata.json'),JSON.stringify({
                provider,owner,request_id:value,max_bytes:maxBytes,manifest
            },null,2)+'\n',{flag:'wx',mode:0o600});
            fs.writeFileSync(path.join(out,manifest.filename),bytes,{flag:'wx',mode:0o600});
            console.log('SAVED:',path.join(out,manifest.filename));
        }
        console.log(JSON.stringify(manifest,null,2));
        console.log('Age now (minutes):',Math.round((Date.now()-Date.parse(manifest.requested_observation_at))/60000));
        console.log('WS3-16F ATTACHMENT INTEGRITY: PASS — correlated live reply, SHA-256, lossless WebP framing and dimensions. Nominal WMS time only; independently verified scan time and sender signature evidence unavailable.');
    }
}
if(require.main===module)main().catch(e=>{console.error('STOP:',e.message);process.exitCode=1;});

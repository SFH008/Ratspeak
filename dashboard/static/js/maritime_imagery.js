// Portable WS3-16D protocol; no UI, Core or source acquisition dependency.
(function(root,factory){
    if(typeof module==='object'&&module.exports)module.exports=factory();
    else root.RS.maritimeImagery=factory();
})(typeof window!=='undefined'?window:globalThis,function(){
    'use strict';
    const REQUEST='maritime.satellite.request',RESPONSE='maritime.satellite.response',ERROR='maritime.satellite.error';
    const PRODUCT='synthetic-europe',SOURCE='OMCN:synthetic';
    const PROFILES=Object.freeze({compact:Object.freeze([325,175,96*1024]),
        standard:Object.freeze([650,350,320*1024]),detailed:Object.freeze([1300,700,1024*1024])});
    const BOUNDS=Object.freeze([-30,30,35,65]);
    const hash=x=>typeof x==='string'&&/^[a-f0-9]{32}$/.test(x);
    const sha=x=>typeof x==='string'&&/^[a-f0-9]{64}$/.test(x);
    const stamp=x=>typeof x==='string'&&/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/.test(x)&&
        Number.isFinite(Date.parse(x))&&new Date(x).toISOString()===x.replace('Z','.000Z');
    const exact=(obj,keys)=>obj&&typeof obj==='object'&&!Array.isArray(obj)&&
        Object.keys(obj).length===keys.length&&keys.every(k=>Object.hasOwn(obj,k));
    const fail=msg=>{throw new Error(msg);};
    const equal=(a,b)=>Array.isArray(a)&&a.length===b.length&&a.every((v,i)=>v===b[i]);
    function normalize(c){
        if(!exact(c,['product','profile','maxBytes'])||c.product!==PRODUCT||typeof c.profile!=='string'||
            !Object.hasOwn(PROFILES,c.profile)||!Number.isSafeInteger(c.maxBytes)||c.maxBytes<1||
            c.maxBytes>PROFILES[c.profile][2])fail('Invalid synthetic imagery request.');
        return {product:PRODUCT,profile:c.profile,maxBytes:c.maxBytes};
    }
    function request(rid,c){
        if(!hash(rid))fail('Invalid request ID.');
        return {type:REQUEST,version:1,request_id:rid,imagery:normalize(c)};
    }
    function validManifest(m,c,rid){
        const [w,h]=PROFILES[c.profile];
        return exact(m,['type','version','request_id','product','source_id','synthetic','profile',
            'generated_at','time_evidence','crs','bounds','width','height','representation','media_type',
            'size','sha256','filename','processing'])&&m.type===RESPONSE&&m.version===1&&m.request_id===rid&&hash(rid)&&
            m.product===PRODUCT&&m.source_id===SOURCE&&m.synthetic===true&&m.profile===c.profile&&
            stamp(m.generated_at)&&m.time_evidence==='generated_not_observed'&&m.crs==='EPSG:4326'&&
            equal(m.bounds,BOUNDS)&&m.width===w&&m.height===h&&m.representation==='lossless_webp'&&
            m.media_type==='image/webp'&&Number.isSafeInteger(m.size)&&m.size>0&&m.size<=c.maxBytes&&sha(m.sha256)&&
            m.filename===PRODUCT+'.webp'&&m.processing==='synthetic_lossless_pixel_verified';
    }
    function parse(row){try{return typeof row.content==='string'&&row.content.length<=8192?JSON.parse(row.content):null;}catch(_){return null;}}
    const scope=(row,direction,owner,provider)=>row&&row.direction===direction&&
        row.source===(direction==='outbound'?owner:provider)&&row.destination===(direction==='outbound'?provider:owner);
    function createProtocol({REQUEST,RESPONSE,ERROR,normalize,validManifest,allowAlpha=false}){
        function records(rows,owner,provider){
            if(!Array.isArray(rows)||!hash(owner)||!hash(provider)||owner===provider)fail('Invalid conversation scope.');
            const map=new Map();
            for(const row of rows){
                if(!scope(row,'outbound',owner,provider))continue;
                const m=parse(row);
                if(m?.type!==REQUEST||!hash(m.request_id))continue;
                const old=map.get(m.request_id);
                let c=null;
                try{
                    if(!exact(m,['type','version','request_id','imagery'])||m.version!==1)throw new Error();
                    c=normalize(m.imagery);
                }catch(_){}
                if(old){
                    if(!c||!old.imagery||JSON.stringify(c)!==JSON.stringify(old.imagery))old.conflict=true;
                }else map.set(m.request_id,{id:m.request_id,imagery:c,conflict:!c,replies:[],errors:[],rejected:0});
            }
            for(const row of rows){
                if(!scope(row,'inbound',owner,provider))continue;
                const m=parse(row),r=map.get(m?.request_id);
                if(!r||r.conflict)continue;
                const a=row.attachments;
                if(m.type===ERROR){
                    if(m.version===1&&typeof m.code==='string'&&m.code.length<=64&&
                        (!a||Array.isArray(a)&&a.length===0)){
                        if(!r.errors.includes(m.code))r.errors.push(m.code);
                    }else r.rejected++;
                }else if(m.type===RESPONSE){
                    if(!validManifest(m,r.imagery,r.id)||!Array.isArray(a)||a.length!==1||
                        a[0]?.unavailable||typeof a[0]?.stored_name!=='string'||!a[0].stored_name||
                        a[0].filename!==m.filename){r.rejected++;continue;}
                    const reply={manifest:m,storedName:a[0].stored_name};
                    // Exact duplicate only; different stored attachments require operator review.
                    if(!r.replies.some(x=>x.storedName===reply.storedName&&JSON.stringify(x.manifest)===JSON.stringify(m)))
                        r.replies.push(reply);
                }
            }
            return [...map.values()];
        }
        async function verifyBlob(blob,m,c,rid,crypto){
            if(!validManifest(m,normalize(c),rid)||!blob||blob.size!==m.size)fail('Imagery metadata or size mismatch.');
            const bytes=await blob.arrayBuffer();
            const hex=a=>Array.from(a,b=>b.toString(16).padStart(2,'0')).join('');
            if(hex(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)))!==m.sha256)fail('Imagery checksum mismatch.');
            const d=new Uint8Array(bytes),v=new DataView(bytes);
            if(d.length<26||hex(d.slice(0,4))!=='52494646'||hex(d.slice(8,16))!=='574542505650384c'||
                v.getUint32(4,true)!==d.length-8||d[20]!==0x2f)fail('Expected simple lossless WebP.');
            const n=v.getUint32(16,true),bits=v.getUint32(21,true);
            if(n<5||20+n+(n%2)!==d.length||bits>>>29!==0||(!allowAlpha&&(bits>>>28&1)!==0)||
                (bits&0x3fff)+1!==m.width||((bits>>>14)&0x3fff)+1!==m.height)fail('Imagery framing or dimensions mismatch.');
            return new Blob([bytes],{type:m.media_type});
        }
        return Object.freeze({records,verifyBlob});
    }
    return Object.freeze({REQUEST,RESPONSE,ERROR,PRODUCT,PROFILES,normalize,request,validManifest,
        ...createProtocol({REQUEST,RESPONSE,ERROR,normalize,validManifest}),createProtocol});
});

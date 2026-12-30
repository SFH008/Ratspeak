// Portable chart request / receipt logic; UI only uses existing Ratspeak APIs.
(function(root,factory){
    if(typeof module==='object'&&module.exports)module.exports=factory();
    else {root.RS.maritimeCharts=factory();root.RS.maritimeCharts.mount(root.document,root.RS,root.crypto);}
})(typeof window!=='undefined'?window:globalThis,function(){
    'use strict';
    const PRODUCTS=Object.freeze({
        'dwd-europe-analysis':'European manual analysis',
        'dwd-atlantic-analysis':'North Atlantic manual analysis',
        'dwd-regional-analysis':'Regional manual analysis',
        'dwd-icon-pressure':'ICON North Atlantic pressure analysis',
        'dwd-icon-forecast':'ICON North Atlantic forecast',
        'dwd-icon-eu-wind':'ICON-EU regional wind forecast'
    });
    const FORMATS=Object.freeze({original_png:['png','image/png'],lossless_webp:['webp','image/webp']});
    const LIMIT=16*1024*1024, PIXELS=20000000;
    const hash=x=>typeof x==='string'&&/^[a-f0-9]{32}$/.test(x);
    const sha=x=>typeof x==='string'&&/^[a-f0-9]{64}$/.test(x);
    const stamp=x=>typeof x==='string'&&Number.isFinite(Date.parse(x));
    const hex=bytes=>Array.from(bytes,b=>b.toString(16).padStart(2,'0')).join('');
    const fail=msg=>{throw new Error(msg);};
    const parse=row=>{try{return JSON.parse(row.content);}catch(_){return null;}};
    const scope=(row,direction,owner,provider)=>row.direction===direction&&
        row.source===(direction==='outbound'?owner:provider)&&row.destination===(direction==='outbound'?provider:owner);
    function normalize(c){
        if(!c||Object.keys(c).length!==3||!Object.hasOwn(PRODUCTS,c.product)||
            !Object.hasOwn(FORMATS,c.representation)||!Number.isSafeInteger(c.maxBytes)||c.maxBytes<1||c.maxBytes>LIMIT)
            fail('Invalid chart product, format or size limit.');
        return {product:c.product,representation:c.representation,maxBytes:c.maxBytes};
    }
    function validManifest(m,c){
        if(!m||m.type!=='maritime.chart.response'||m.version!==1||!hash(m.request_id)||!sha(m.sha256)||
            !sha(m.source_sha256)||m.source_id!=='DWD:charts'||m.product!==c.product||m.representation!==c.representation||
            !Number.isSafeInteger(m.size)||m.size<1||m.size>c.maxBytes||!Number.isSafeInteger(m.source_size)||
            m.source_size<1||m.source_size>8*1024*1024||!Number.isSafeInteger(m.width)||!Number.isSafeInteger(m.height)||
            m.width<1||m.height<1||m.width*m.height>PIXELS||
            !stamp(m.retrieved_at)||!stamp(m.publisher_modified_at)||
            (m.filename_time!==null&&!stamp(m.filename_time))||(m.valid_at!==null&&!stamp(m.valid_at)))return false;
        const [ext,mime]=FORMATS[c.representation];
        if(m.filename!==c.product+'.'+ext||m.media_type!==mime)return false;
        if(c.representation==='original_png'?(m.processing!=='none'||m.size!==m.source_size||m.sha256!==m.source_sha256):m.processing!=='lossless_pixel_verified')return false;
        try{
            const url=new URL(m.source_url);
            return url.origin==='https://opendata.dwd.de'&&url.pathname.startsWith('/weather/charts/')&&
                !url.username&&!url.password&&!url.search&&!url.hash&&url.pathname.endsWith('.png');
        }catch(_){return false;}
    }
    function records(rows,owner,provider){
        if(!Array.isArray(rows)||!hash(owner)||!hash(provider))fail("Invalid chart history or address.");
        const byId=new Map(),conflicts=new Set();
        for(const row of rows){
            if(!scope(row,'outbound',owner,provider))continue;
            const m=parse(row);
            if(m?.type!=='maritime.chart.request'||m.version!==1||!hash(m.request_id))continue;
            try{
                const c=normalize(m.chart),old=byId.get(m.request_id);
                if(old&&JSON.stringify(old.chart)!==JSON.stringify(c))conflicts.add(m.request_id);
                else if(!old)byId.set(m.request_id,{id:m.request_id,chart:c,replies:[],errors:[],rejected:0});
            }catch(_){}
        }
        for(const id of conflicts)byId.delete(id);
        for(const row of rows){
            if(!scope(row,'inbound',owner,provider))continue;
            const m=parse(row),r=byId.get(m?.request_id);
            if(!r)continue;
            const a=row.attachments;
            if(m.type==='maritime.chart.error'){
                if(m.version===1&&typeof m.code==='string'&&m.code.length<=64&&(!a||Array.isArray(a)&&!a.length)){
                    if(!r.errors.includes(m.code))r.errors.push(m.code);
                }else r.rejected++;
            }else if(m.type==='maritime.chart.response'){
                if(!validManifest(m,r.chart)||!Array.isArray(a)||a.length!==1||a[0]?.unavailable||
                    typeof a[0]?.stored_name!=='string'||!a[0].stored_name||a[0].filename!==m.filename){r.rejected++;continue;}
                const reply={manifest:m,storedName:a[0].stored_name};
                if(!r.replies.some(x=>x.storedName===reply.storedName&&JSON.stringify(x.manifest)===JSON.stringify(m)))r.replies.push(reply);
            }
        }
        return [...byId.values()].reverse();
    }
    function capability(rows,owner,provider,now=Date.now()){
        const ids=new Set(),answers=new Map(),conflicts=new Set();
        for(const row of rows){
            if(!scope(row,'outbound',owner,provider))continue;
            const m=parse(row);
            if(m?.type==='maritime.service.capabilities.request'&&m.version===1&&hash(m.request_id))ids.add(m.request_id);
        }
        for(const row of rows){
            if(!scope(row,'inbound',owner,provider))continue;
            const m=parse(row);
            if(m?.type!=='maritime.service.capabilities.response'||m.version!==1||!ids.has(m.request_id)||
                !stamp(m.observed_at)||Date.parse(m.observed_at)>now+300000||!Array.isArray(m.services)||
                (row.attachments!=null&&(!Array.isArray(row.attachments)||row.attachments.length)))continue;
            const s=m.services.find(s=>s?.type==='weather'&&s.product==='chart.image'&&s.inventory==='on_demand'&&
                s.sourceId==='DWD:charts'&&Number.isSafeInteger(s.maxBytes)&&s.maxBytes>0&&s.maxBytes<=LIMIT&&
                Array.isArray(s.representations)&&s.representations.length>0&&s.representations.every(x=>Object.hasOwn(FORMATS,x))&&
                Array.isArray(s.charts)&&s.charts.length>0&&s.charts.length<=Object.keys(PRODUCTS).length&&
                s.charts.every(x=>x&&Object.hasOwn(PRODUCTS,x.id)));
            const answer={observedAt:m.observed_at,service:s||null};
            if(answers.has(m.request_id)&&JSON.stringify(answers.get(m.request_id))!==JSON.stringify(answer))conflicts.add(m.request_id);
            else answers.set(m.request_id,answer);
        }
        for(const id of conflicts)answers.delete(id);
        return [...answers.values()].sort((a,b)=>Date.parse(b.observedAt)-Date.parse(a.observedAt))[0]||null;
    }
    async function verifyBlob(blob,m,crypto){
        if(!blob||blob.size!==m.size||blob.size>LIMIT||!sha(m.sha256))fail('Chart size mismatch.');
        const bytes=await blob.arrayBuffer();
        if(hex(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)))!==m.sha256)fail('Chart checksum mismatch.');
        const d=new Uint8Array(bytes),v=new DataView(bytes);
        if(m.media_type==='image/png'){
            if(d.length<33||hex(d.slice(0,8))!=='89504e470d0a1a0a'||v.getUint32(8)!==13||
                hex(d.slice(12,16))!=='49484452'||v.getUint32(16)!==m.width||v.getUint32(20)!==m.height)fail('PNG header mismatch.');
        }else if(m.media_type==='image/webp'){
            if(d.length<20||hex(d.slice(0,4))!=='52494646'||hex(d.slice(8,12))!=='57454250'||v.getUint32(4,true)!==d.length-8)fail('WebP header mismatch.');
        }else fail('Unsupported image type.');
        return new Blob([bytes],{type:m.media_type});
    }
    function mount(doc,RS,crypto){
        const $=id=>doc.getElementById('mc-'+id);
        if(!$('form'))return;
        const status=(s,error=false)=>{$('status').textContent=s;$('status').dataset.error=String(error);};
        const el=(tag,t,cls)=>{const e=doc.createElement(tag);if(t)e.textContent=t;if(cls)e.className=cls;return e;};
        let busy=false,version=0,selection=null,preview=null,zoom=1,cap=null,capOwner=null;
        const provider=()=>{const p=$('provider').value.trim().toLowerCase();if(!hash(p))fail('Enter a provider LXMF address.');return p;};
        async function identity(){const i=await RS.invoke('api_identity');if(!hash(i?.hash)||!hash(i?.lxmf_destination))fail('Active identity unavailable.');return {hash:i.hash,destination:i.lxmf_destination};}
        async function guard(scope){const id=await identity();if(scope.version!==version||provider()!==scope.provider||
            id.hash!==scope.id.hash||id.destination!==scope.id.destination)fail('Provider or identity changed; read replies again.');}
        function clearPreview(){
            if(preview)URL.revokeObjectURL(preview.url);
            preview=null;selection=null;$('save-status').textContent='';$('viewer').hidden=true;$('image').removeAttribute('src');$('save').disabled=true;$('trust').checked=false;
        }
        function reset(){version++;cap=null;capOwner=null;clearPreview();$('results').replaceChildren();$('reported').textContent='Capabilities not yet read.';}
        $('provider').addEventListener('input',reset);
        $('use-provider').addEventListener('click',()=>{$('provider').value=doc.getElementById('mw-provider').value;reset();});
        for(const [id,name]of Object.entries(PRODUCTS)){const o=el('option',name);o.value=id;$('product').append(o);}
        async function run(fn){
            if(busy)return;
            busy=true;
            const controls=[...$('panel').querySelectorAll('button,input,select')];
            const previous=controls.map(x=>x.disabled);controls.forEach(x=>x.disabled=true);
            try{await fn();}catch(e){status(String(e.message||e),true);}
            finally{busy=false;controls.forEach((x,i)=>x.disabled=previous[i]);$('save').disabled=!preview||!$('trust').checked;}
        }
        async function sendCapability(){
            const p=provider(),id=await identity();
            if(p===id.destination)fail('Select a different provider.');
            const client=RS.maritimeServices.createClient({identityHash:id.hash,invoke:(...args)=>RS.invoke(...args),
                newRequestId:()=>hex(crypto.getRandomValues(new Uint8Array(16)))});
            const result=await client.requestCapabilities(p);status('Capability request queued. Read replies when received. '+result.requestId);
        }
        $('capabilities').addEventListener('click',()=>run(sendCapability));
        $('form').addEventListener('submit',e=>{e.preventDefault();run(async()=>{
            const p=provider(),id=await identity(),c=normalize({product:$('product').value,representation:$('format').value,maxBytes:Number($('budget').value)*1024});
            if(p===id.destination)fail('Select a different provider.');
            if(capOwner!==id.hash){cap=null;capOwner=null;}
            if(cap&&(!cap.service||!cap.service.charts.some(x=>x.id===c.product)||!cap.service.representations.includes(c.representation)||c.maxBytes>cap.service.maxBytes))
                fail('Requested chart is not reported by this provider.');
            const rid=hex(crypto.getRandomValues(new Uint8Array(16)));
            const args={dest_hash:p,identity_hash:id.hash,title:'Maritime chart request',delivery_method:'auto',client_msg_id:'out_'+rid,renderer:0,
                content:JSON.stringify({type:'maritime.chart.request',version:1,request_id:rid,chart:c})};
            try{const r=await RS.invoke('send_lxmf_message',{args});
                if(!r?.msg_id||r.cancelled||(r.client_msg_id&&r.client_msg_id!==args.client_msg_id))fail('Not confirmed');
            }catch(_){fail('Request acceptance uncertain. Read replies before sending again. ID: '+rid);}
            status('Chart request queued. Read replies when received. '+rid);
        });});
        $('read').addEventListener('click',()=>run(async()=>{
            const p=provider(),id=await identity(),sc={provider:p,id,version};
            const rows=await RS.invoke('api_conversation',{destHash:p});await guard(sc);
            clearPreview();cap=capability(rows,id.destination,p);capOwner=id.hash;
            $('reported').textContent=cap?.service?'DWD charts reported '+cap.observedAt+' · maximum '+Math.floor(cap.service.maxBytes/1024)+' KiB':
                cap?'Latest capabilities do not report charts.':'No correlated chart capabilities; manual requests are unconfirmed.';
            const list=records(rows,id.destination,p);$('results').replaceChildren();
            for(const r of list){
                const card=el('article','','mw-record');
                card.append(el('h3',PRODUCTS[r.chart.product]),el('p',r.id,'mp-identity'));
                if(r.replies.length!==1||r.errors.length||r.rejected){
                    card.append(el('p',r.errors.length?'Provider error: '+r.errors.join(', '):
                        r.rejected||r.replies.length>1?'Conflicting or unavailable response':'Awaiting chart','mw-note'));
                }else{
                    const reply=r.replies[0],m=reply.manifest;
                    card.append(el('p',m.size.toLocaleString()+' bytes · '+m.width+' × '+m.height+' · '+m.representation,'mw-note'),
                        el('p','DWD publication: '+m.publisher_modified_at+' · retrieved '+m.retrieved_at,'mw-note'),
                        el('p','Meteorological validity: '+(m.valid_at||'unconfirmed — read printed chart dates'),'mw-warning'));
                    const b=el('button','Verify and view','ui-btn');b.type='button';
                    b.addEventListener('click',()=>run(()=>view(reply,sc)));card.append(b);
                }
                $('results').append(card);
            }
            status(list.length?list.length+' correlated chart request(s).':'No chart requests found for this provider.');
        }));
        async function view(reply,sc){
            await guard(sc);clearPreview();
            const m=reply.manifest,meta=await RS.fileMetadata(reply.storedName);
            if(meta?.size!==m.size)fail('Stored attachment size mismatch.');
            const file=await RS.fileDownload(reply.storedName,meta);
            let url;
            try{
                const blob=await verifyBlob(file.blob,m,crypto);await guard(sc);
                url=URL.createObjectURL(blob);
                const image=$('image');
                await new Promise((resolve,reject)=>{image.onload=resolve;image.onerror=()=>reject(new Error('Chart cannot be decoded.'));image.src=url;});
                if(image.naturalWidth!==m.width||image.naturalHeight!==m.height)fail('Decoded dimensions differ.');
                await guard(sc);selection={reply,sc};preview={url};url=null;
                $('caption').textContent=PRODUCTS[m.product]+' · DWD · '+m.publisher_modified_at+' · '+(m.valid_at||'validity unconfirmed');
                $('viewer').hidden=false;setZoom(1);status('SHA-256, format and decoded dimensions verified. Sender signature evidence unavailable in client API.');
                $('viewer').scrollIntoView({block:'start'});
            }finally{if(file?.url)URL.revokeObjectURL(file.url);if(url)URL.revokeObjectURL(url);}
        }
        function setZoom(z){zoom=Math.max(0.5,Math.min(4,z));$('image').style.width=(zoom*100)+'%';$('zoom-value').textContent=Math.round(zoom*100)+'%';}
        $('zoom-in').addEventListener('click',()=>setZoom(zoom*1.25));$('zoom-out').addEventListener('click',()=>setZoom(zoom/1.25));
        $('fit').addEventListener('click',()=>setZoom(1));$('close').addEventListener('click',clearPreview);
        $('trust').addEventListener('change',()=>{$('save').disabled=!preview||!$('trust').checked;});
        $('save').addEventListener('click',()=>run(async()=>{
            $('save-status').textContent='Saving verified chart…';
            try{
            if(!selection||!preview||!$('trust').checked)fail('Verify chart and recognise the provider first.');
            const {reply,sc}=selection,m=reply.manifest;await guard(sc);
            if(typeof isTauriDesktop!=='function'||!isTauriDesktop())fail('Verified native export is available on desktop only.');
            const path=await RS.invoke('save_maritime_chart',{storedName:reply.storedName,manifest:m,provider:sc.provider});
            if(typeof path!=='string'||!path)fail('Export was not confirmed.');
            $('save-status').textContent='Verified chart saved: '+path;status('Verified chart saved: '+path);
            }catch(e){$('save-status').textContent='Save failed: '+String(e.message||e);throw e;}
        }));
    }
    return Object.freeze({PRODUCTS,FORMATS,normalize,validManifest,records,capability,verifyBlob,mount});
});

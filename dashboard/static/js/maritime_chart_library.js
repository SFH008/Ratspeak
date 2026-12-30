// Independent local chart catalogue; no calls to the weather provider or Core.
(function(root,factory){
    if(typeof module==='object'&&module.exports)module.exports=factory(require('./maritime_charts.js'));
    else {root.RS.maritimeChartLibrary=factory(root.RS.maritimeCharts);root.RS.maritimeChartLibrary.mount(root.document,root.RS,root.crypto);}
})(typeof window!=='undefined'?window:globalThis,function(charts){
    'use strict';
    const hash=x=>typeof x==='string'&&/^[a-f0-9]{32}$/.test(x);
    const fail=s=>{throw new Error(s);};
    const states=Object.freeze({
        listed:'File present · size matches (checksum not rechecked)',
        missing:'File missing',size_or_type_mismatch:'File size or type differs',unavailable:'File unavailable'
    });
    function validRecord(r){
        const m=r?.manifest;
        if(r?.schema!==1||!hash(r.provider)||!m||!Object.hasOwn(charts.PRODUCTS,m.product)||
            !Object.hasOwn(charts.FORMATS,m.representation))return false;
        const c={product:m.product,representation:m.representation,maxBytes:16*1024*1024};
        if(!charts.validManifest(m,c))return false;
        return r.filename===m.product+'-'+m.request_id+'.'+charts.FORMATS[m.representation][0];
    }
    function inventory(raw){
        if(!raw||typeof raw.directory!=='string'||!Array.isArray(raw.entries)||raw.entries.length>2048||
            !Number.isSafeInteger(raw.invalid_metadata)||raw.invalid_metadata<0||
            !Number.isSafeInteger(raw.unregistered_files)||raw.unregistered_files<0)fail('Invalid chart inventory.');
        const seen=new Set(),entries=[];
        let invalid=raw.invalid_metadata;
        for(const e of raw.entries){
            if(!validRecord(e?.record)||!Object.hasOwn(states,e.file_status)||seen.has(e.record.filename)){invalid++;continue;}
            seen.add(e.record.filename);entries.push(e);
        }
        return {directory:raw.directory,entries,invalid_metadata:invalid,unregistered_files:raw.unregistered_files};
    }
    function argsFor(e){
        if(!validRecord(e?.record)||e.file_status!=='listed')fail('Chart is not an available registered file.');
        return {filename:e.record.filename,sha256:e.record.manifest.sha256};
    }
    async function readVerified(invoke,e,crypto){
        const args=argsFor(e),m=e.record.manifest;
        const raw=await invoke('read_maritime_chart',args);
        let bytes;
        if(raw instanceof ArrayBuffer)bytes=new Uint8Array(raw);
        else if(ArrayBuffer.isView(raw))bytes=new Uint8Array(raw.buffer,raw.byteOffset,raw.byteLength);
        else fail('Saved chart response is not binary.');
        return charts.verifyBlob(new Blob([bytes],{type:m.media_type}),m,crypto);
    }
    function mount(doc,RS,crypto){
        const $=id=>doc.getElementById('mcl-'+id);
        if(!$('panel')||typeof isTauriDesktop!=='function'||!isTauriDesktop())return;
        $('panel').hidden=false;
        const el=(tag,t,cls)=>{const e=doc.createElement(tag);if(t)e.textContent=t;if(cls)e.className=cls;return e;};
        let busy=false,data=null,pending=null,url=null,zoom=1,actual=false,current=null,drag=null;
        const status=(s,error=false)=>{$('status').textContent=s;$('status').dataset.error=String(error);};
        const call=(...args)=>RS.invoke(...args);
        function button(label,fn){
            const b=el('button',label,'ui-btn');b.type='button';b.addEventListener('click',fn);return b;
        }
        function render(){
            $('list').replaceChildren();$('confirmation').hidden=!pending;
            if(pending)$('confirm-text').textContent='Permanently delete '+pending.record.filename+' and its local provenance? The original Core message is not deleted.';
            if(!data)return;
            const selected=$('filter').value;
            const items=data.entries.filter(e=>selected==='all'||e.record.manifest.product===selected);
            if(!items.length)$('list').append(el('p','No registered charts for this selection.','mw-empty'));
            for(const e of items){
                const m=e.record.manifest,r=e.record,card=el('article','','mw-record');
                card.append(el('h3',charts.PRODUCTS[m.product]),el('p',m.size.toLocaleString()+' bytes · '+m.width+' × '+m.height+' · '+(m.representation==='lossless_webp'?'Lossless WebP':'Original PNG'),'mw-note'),
                    el('p','Published: '+m.publisher_modified_at+' · retrieved: '+m.retrieved_at,'mw-note'),
                    el('p','Valid time: '+(m.valid_at||'unconfirmed — read printed dates'),'mw-warning'),
                    el('p',states[e.file_status],'mh-file-status'));
                const detail=el('details','','mh-detail');
                detail.append(el('summary','File and provenance'),el('p',r.filename),el('p','Provider: '+r.provider),
                    el('p','Source: '+m.source_url),el('p','SHA-256: '+m.sha256),el('p','Source SHA-256: '+m.source_sha256));
                card.append(detail);
                if(e.file_status==='listed'){
                    const actions=el('div','','mw-actions');
                    actions.append(button('Verify and open',()=>run(()=>open(e))),
                        button('Delete…',()=>{if(busy)return;pending=e;render();$('confirmation').scrollIntoView({block:'nearest'});}));
                    card.append(actions);
                }
                $('list').append(card);
            }
        }
        async function run(fn){
            if(busy)return;
            busy=true;$('refresh').disabled=true;$('filter').disabled=true;
            const buttons=[...$('panel').querySelectorAll('button')];buttons.forEach(b=>b.disabled=true);
            try{await fn();}catch(e){status(String(e.message||e),true);}
            finally{busy=false;buttons.forEach(b=>b.disabled=false);$('refresh').disabled=false;$('filter').disabled=false;}
        }
        async function refresh(){
            pending=null;
            data=inventory(await call('list_maritime_charts'));
            $('directory').textContent=data.directory;
            render();
            status(data.entries.length+' registered chart(s)'+
                (data.invalid_metadata?' · '+data.invalid_metadata+' invalid metadata record(s) ignored':'')+
                (data.unregistered_files?' · '+data.unregistered_files+' unregistered image(s); managed outside library':''));
        }
        function release(){
            if(url)URL.revokeObjectURL(url);
            url=null;current=null;drag=null;$('image').removeAttribute('src');$('image').style.width='';
        }
        function close(){
            const d=$('dialog');
            if(doc.fullscreenElement===$('surface')&&typeof doc.exitFullscreen==='function')doc.exitFullscreen().catch(()=>{});
            if(typeof d.close==='function'&&d.open)d.close();
            else d.removeAttribute('open');
            release();
        }
        $('dialog').addEventListener('close',release);
        $('dialog').addEventListener('cancel',e=>{e.preventDefault();close();});
        function scale(){
            if(!current)return;
            const base=actual?current.width:Math.max(1,$('scroll').clientWidth);
            $('image').style.width=Math.max(1,Math.round(base*zoom))+'px';
            $('zoom').textContent=Math.round(100*zoom)+'% '+(actual?'of original':'of fit');
        }
        async function open(e){
            close();status('Reading saved chart and verifying SHA-256…');
            const started=Date.now(),m=e.record.manifest;
            let candidate;
            try{
                const blob=await readVerified(call,e,crypto);
                candidate=URL.createObjectURL(blob);
                const image=$('image');
                await new Promise((resolve,reject)=>{image.onload=resolve;image.onerror=()=>reject(new Error('Saved chart could not be decoded.'));image.src=candidate;});
                if(image.naturalWidth!==m.width||image.naturalHeight!==m.height)fail('Saved chart dimensions differ.');
                url=candidate;candidate=null;current=m;zoom=1;actual=false;
                $('caption').textContent=charts.PRODUCTS[m.product]+' · DWD · Published '+m.publisher_modified_at+' · valid time '+(m.valid_at||'unconfirmed');
                if(typeof $('dialog').showModal==='function')$('dialog').showModal();
                else $('dialog').setAttribute('open','');
                scale();$('scroll').scrollLeft=0;$('scroll').scrollTop=0;
                status('Saved chart verified and opened locally ('+((Date.now()-started)/1000).toFixed(1)+' s). No provider request.');
            }catch(e){close();throw e;}
            finally{if(candidate)URL.revokeObjectURL(candidate);}
        }
        $('refresh').addEventListener('click',()=>run(refresh));
        for(const [id,name]of Object.entries(charts.PRODUCTS)){const o=el('option',name);o.value=id;$('filter').append(o);}
        $('filter').addEventListener('change',()=>{pending=null;render();});
        $('cancel').addEventListener('click',()=>{pending=null;render();});
        $('delete').addEventListener('click',()=>run(async()=>{
            if(!pending)return;
            const e=pending;await call('delete_maritime_chart',argsFor(e));
            pending=null;await refresh();status('Local chart and provenance deleted. Core message retained.');
        }));
        $('close').addEventListener('click',close);
        $('fit').addEventListener('click',()=>{zoom=1;actual=false;scale();});
        $('actual').addEventListener('click',()=>{zoom=1;actual=true;scale();});
        $('in').addEventListener('click',()=>{zoom=Math.min(4,zoom*1.25);scale();});
        $('out').addEventListener('click',()=>{zoom=Math.max(0.25,zoom/1.25);scale();});
        $('fullscreen').addEventListener('click',async()=>{
            if(!current)return;
            if(doc.fullscreenElement){try{await doc.exitFullscreen();}catch(_){}}
            else if(typeof $('surface').requestFullscreen==='function'){try{await $('surface').requestFullscreen();}catch(_){status('Native fullscreen unavailable; full-window chart viewer remains open.');}}
            else status('Native fullscreen unavailable; full-window chart viewer remains open.');
            scale();
        });
        doc.addEventListener('fullscreenchange',scale);
        const area=$('scroll');
        area.addEventListener('pointerdown',e=>{
            if(e.button!==0||e.pointerType==='touch')return;
            drag={id:e.pointerId,x:e.clientX,y:e.clientY,left:area.scrollLeft,top:area.scrollTop};
            area.setPointerCapture(e.pointerId);e.preventDefault();
        });
        area.addEventListener('pointermove',e=>{if(drag?.id===e.pointerId){
            area.scrollLeft=drag.left+drag.x-e.clientX;area.scrollTop=drag.top+drag.y-e.clientY;
        }});
        for(const type of ['pointerup','pointercancel','lostpointercapture'])area.addEventListener(type,()=>{drag=null;});
    }
    return Object.freeze({validRecord,inventory,argsFor,readVerified,mount});
});

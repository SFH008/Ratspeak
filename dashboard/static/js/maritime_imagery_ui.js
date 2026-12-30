// Live and synthetic imagery workspace. Manual network actions; saved files are offline.
(function(root,factory){
    if(typeof module==='object'&&module.exports)module.exports=factory(require('./maritime_imagery.js'),require('./maritime_real_imagery.js'));
    else {root.RS.maritimeImageryUI=factory(root.RS.maritimeImagery,root.RS.maritimeRealImagery);root.RS.maritimeImageryUI.mount(root.document,root.RS,root.crypto);}
})(typeof window!=='undefined'?window:globalThis,function(p,live){
    'use strict';
    const hash=x=>typeof x==='string'&&/^[a-f0-9]{32}$/.test(x);
    const stamp=x=>typeof x==='string'&&/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/.test(x)&&Number.isFinite(Date.parse(x))&&new Date(x).toISOString()===x.replace('Z','.000Z');
    const exact=(o,keys)=>o&&typeof o==='object'&&!Array.isArray(o)&&Object.keys(o).length===keys.length&&keys.every(k=>Object.hasOwn(o,k));
    const fail=s=>{throw new Error(s);};
    const hex=bytes=>Array.from(bytes,b=>b.toString(16).padStart(2,'0')).join('');
    const parse=r=>{try{return typeof r?.content==='string'&&r.content.length<=65536?JSON.parse(r.content):null;}catch(_){return null;}};
    const scope=(r,d,owner,provider)=>r?.direction===d&&r.source===(d==='outbound'?owner:provider)&&r.destination===(d==='outbound'?provider:owner);
    const states=Object.freeze({listed:'File present · size matches (checksum not rechecked)',missing:'File missing',size_or_type_mismatch:'File size or type differs',unavailable:'File unavailable'});
    const label=profile=>profile[0].toUpperCase()+profile.slice(1);
    const productNames=Object.freeze({
        [p.PRODUCT]:'Synthetic Europe (test only)',
        'mtg-infrared':'MTG Infrared 10.5 µm',
        'mtg-geocolour':'MTG GeoColour RGB',
        'msg-airmass':'MSG Air Mass RGB',
        'msg-water-vapour':'MSG Water Vapour 6.2 µm'
    });
    function protocol(product){
        if(product===p.PRODUCT)return p;
        if(typeof product==='string'&&Object.hasOwn(live.PRODUCTS,product))return live;
        fail('Unknown imagery product.');
    }
    function profilesFor(s,contract){
        if(!Array.isArray(s.profiles)||!s.profiles.length||s.profiles.length>3)return null;
        const profiles={};
        for(const row of s.profiles){
            if(!row||typeof row.id!=='string'||!Object.hasOwn(contract.PROFILES,row.id)||Object.hasOwn(profiles,row.id))return null;
            const [w,h,b]=contract.PROFILES[row.id];
            if(row.width!==w||row.height!==h||!Number.isSafeInteger(row.maxBytes)||row.maxBytes<1||row.maxBytes>b)return null;
            profiles[row.id]=row.maxBytes;
        }
        return profiles;
    }
    function service(s){
        if(!s||s.type!=='weather'||s.product!=='satellite.test.image'||s.inventory!=='synthetic_only'||
            s.sourceId!=='OMCN:synthetic'||s.synthetic!==true||s.crs!=='EPSG:4326'||
            JSON.stringify(s.bounds)!=='[-30,30,35,65]'||JSON.stringify(s.products)!=='["synthetic-europe"]'||
            JSON.stringify(s.representations)!=='["lossless_webp"]')return null;
        return profilesFor(s,p);
    }
    function liveService(s){
        if(!s||s.type!=='weather'||s.product!=='satellite.live.image'||s.inventory!=='on_demand'||
            s.sourceId!=='EUMETSAT:EUMETView'||s.synthetic!==false||s.crs!=='EPSG:4326'||
            JSON.stringify(s.bounds)!=='[-30,30,35,65]'||JSON.stringify(s.representations)!=='["lossless_webp"]'||
            s.timeSelection!=='latest_advertised'||s.maxObservationAgeSeconds!==7200||s.licence!=='CC-BY-4.0'||
            !Array.isArray(s.products)||!s.products.length||s.products.length>4||
            !s.products.every(x=>typeof x==='string'&&Object.hasOwn(live.PRODUCTS,x))||
            new Set(s.products).size!==s.products.length)return null;
        const profiles=profilesFor(s,live);
        return profiles?{products:s.products.slice().sort(),profiles}:null;
    }
    function offered(cap){
        const products={};
        if(cap?.live)for(const product of Object.keys(live.PRODUCTS))
            if(cap.live.products.includes(product))products[product]=cap.live.profiles;
        if(cap?.profiles)products[p.PRODUCT]=cap.profiles;
        return products;
    }
    function records(rows,owner,provider){
        const all=[...p.records(rows,owner,provider),...live.records(rows,owner,provider)];
        const count=new Map(),index=new Map();
        for(const r of all)count.set(r.id,(count.get(r.id)||0)+1);
        rows.forEach((row,i)=>{
            if(scope(row,'outbound',owner,provider)){
                const m=parse(row);
                if([p.REQUEST,live.REQUEST].includes(m?.type)&&hash(m.request_id)&&!index.has(m.request_id))index.set(m.request_id,i);
            }
        });
        return all.map(r=>count.get(r.id)>1?{...r,conflict:true}:r).sort((a,b)=>(index.get(b.id)??-1)-(index.get(a.id)??-1));
    }
    function ageInfo(m,now=Date.now()){
        if(m.synthetic)return 'SYNTHETIC TEST — NOT WEATHER · generated '+m.generated_at;
        const age=now-Date.parse(m.requested_observation_at);
        const description=age< -300000?'FUTURE TIME / CLOCK MISMATCH':
            age>7200000?'HISTORICAL / STALE (over 2 hours)':
            age<0?'Publisher time ahead of local clock':'Nominal age '+Math.floor(age/60000)+' min';
        return 'Publisher-reported '+m.requested_observation_at+' · '+description+' · scan time not independently verified';
    }
    function latestCapabilities(rows,owner,provider,now=Date.now()){
        if(!Array.isArray(rows)||!hash(owner)||!hash(provider)||owner===provider)fail('Invalid imagery conversation.');
        const ids=new Set(),answers=new Map(),conflicts=new Map();
        for(const r of rows){
            if(!scope(r,'outbound',owner,provider))continue;
            const m=parse(r);
            if(exact(m,['type','version','request_id'])&&m.type==='maritime.service.capabilities.request'&&m.version===1&&hash(m.request_id))ids.add(m.request_id);
        }
        for(const r of rows){
            if(!scope(r,'inbound',owner,provider))continue;
            const m=parse(r);
            if(!m||m.type!=='maritime.service.capabilities.response'||m.version!==1||!ids.has(m.request_id)||
                !stamp(m.observed_at)||Date.parse(m.observed_at)>now+300000||!Array.isArray(m.services)||m.services.length>12||
                (r.attachments!=null&&(!Array.isArray(r.attachments)||r.attachments.length)))continue;
            const candidates=m.services.filter(s=>s?.product==='satellite.test.image');
            const profiles=candidates.length===1?service(candidates[0]):null;
            const realCandidates=m.services.filter(s=>s?.product==='satellite.live.image');
            const live=realCandidates.length===1?liveService(realCandidates[0]):null;
            const answer={observedAt:m.observed_at,profiles,live};
            // Reordered profile entries are equivalent; conflicting replies fail closed.
            const fingerprint=JSON.stringify([answer.observedAt,profiles&&Object.entries(profiles).sort(),
                live&&[live.products,Object.entries(live.profiles).sort()]]);
            const old=answers.get(m.request_id);
            if(old&&old.fingerprint!==fingerprint)conflicts.set(m.request_id,Math.max(
                conflicts.get(m.request_id)||0,Date.parse(old.answer.observedAt),Date.parse(answer.observedAt)));
            if(!old||Date.parse(answer.observedAt)>=Date.parse(old.answer.observedAt))answers.set(m.request_id,{answer,fingerprint});
        }
        // Never fall back to an older capability when a newer one is ambiguous.
        const ranked=[...answers.entries()].sort((a,b)=>Date.parse(b[1].answer.observedAt)-Date.parse(a[1].answer.observedAt));
        if(!ranked.length)return null;
        const [,latest]=ranked[0];
        if([...conflicts.values()].some(t=>t>=Date.parse(latest.answer.observedAt))||ranked.slice(1).some(([,x])=>x.answer.observedAt===latest.answer.observedAt&&x.fingerprint!==latest.fingerprint))return {observedAt:latest.answer.observedAt,profiles:null,live:null};
        return latest.answer;
    }
    function requestArgs(owner,provider,rid,c,cap){
        if(!hash(owner)||!hash(provider)||owner===provider)fail('Invalid provider or identity.');
        const contract=protocol(c?.product);c=contract.normalize(c);
        const profiles=offered(cap)[c.product];
        if(!profiles||!Object.hasOwn(profiles,c.profile)||c.maxBytes>profiles[c.profile])
            fail('Profile or budget not reported by this provider; read capabilities.');
        return {dest_hash:provider,identity_hash:owner,title:contract===p?'Maritime synthetic imagery request':'Maritime live imagery request',delivery_method:'auto',
            client_msg_id:'out_'+rid,renderer:0,content:JSON.stringify(contract.request(rid,c))};
    }
    function eligible(r){return !!r&&!r.conflict&&!r.rejected&&!r.errors.length&&r.replies.length===1;}
    function validRecord(r){
        if(!exact(r,['schema','filename','provider','owner','max_bytes','manifest'])||r.schema!==1||
            !hash(r.provider)||!hash(r.owner)||r.provider===r.owner)return false;
        const m=r.manifest;
        try{
            const contract=protocol(m.product),c=contract.normalize({product:m.product,profile:m.profile,maxBytes:r.max_bytes});
            return !!contract.validManifest(m,c,m.request_id)&&r.filename===m.product+'-'+r.provider+'-'+r.owner+'-'+m.request_id+'.webp';
        }catch(_){return false;}
    }
    function inventory(raw){
        if(!raw||typeof raw.directory!=='string'||!Array.isArray(raw.entries)||raw.entries.length>2048||
            !Number.isSafeInteger(raw.invalid_metadata)||raw.invalid_metadata<0||
            !Number.isSafeInteger(raw.unregistered_files)||raw.unregistered_files<0)fail('Invalid imagery inventory.');
        const seen=new Set(),entries=[];let invalid=raw.invalid_metadata;
        for(const e of raw.entries){
            if(!validRecord(e?.record)||!Object.hasOwn(states,e.file_status)||seen.has(e.record.filename)){invalid++;continue;}
            seen.add(e.record.filename);entries.push(e);
        }
        return {...raw,entries,invalid_metadata:invalid};
    }
    async function readVerified(invoke,e,crypto){
        if(!validRecord(e?.record)||e.file_status!=='listed')fail('Imagery file is not available.');
        const r=e.record,m=r.manifest,raw=await invoke('read_maritime_imagery',{filename:r.filename,sha256:m.sha256});
        let bytes;
        if(raw instanceof ArrayBuffer)bytes=new Uint8Array(raw);
        else if(ArrayBuffer.isView(raw))bytes=new Uint8Array(raw.buffer,raw.byteOffset,raw.byteLength);
        else fail('Saved imagery response is not binary.');
        return protocol(m.product).verifyBlob(new Blob([bytes]),m,{product:m.product,profile:m.profile,maxBytes:r.max_bytes},m.request_id,crypto);
    }
    function mount(doc,RS,crypto){
        const $=id=>doc.getElementById('mi-'+id);
        if(!$('panel'))return;
        const desktop=typeof isTauriDesktop==='function'&&isTauriDesktop();
        $('library').hidden=!desktop;
        if(!desktop)$('storage-note').textContent='Desktop required for persistent imagery storage.';
        const call=(...args)=>RS.invoke(...args);
        const el=(tag,text,cls)=>{const e=doc.createElement(tag);if(text)e.textContent=text;if(cls)e.className=cls;return e;};
        const status=(text,error=false)=>{$('status').textContent=text;$('status').dataset.error=String(error);};
        const libStatus=(text,error=false)=>{$('library-status').textContent=text;$('library-status').dataset.error=String(error);};
        let busy=false,version=0,cap=null,capScope=null,preview=null,url=null,zoom=1,actual=false,drag=null,data=null;
        const provider=()=>{const v=$('provider').value.trim().toLowerCase();if(!hash(v))fail('Enter a provider LXMF address.');return v;};
        async function identity(){
            const i=await call('api_identity');if(!hash(i?.hash)||!hash(i?.lxmf_destination))fail('Active identity unavailable.');
            return {hash:i.hash,destination:i.lxmf_destination};
        }
        async function context(){
            const p=provider(),v=version,id=await identity();
            if(p!==provider()||v!==version)fail('Provider changed; read replies again.');
            if(p===id.destination)fail('Choose a separate provider.');return {provider:p,id,version:v};
        }
        function same(a,b){return !!a&&!!b&&a.provider===b.provider&&a.id.hash===b.id.hash&&a.id.destination===b.id.destination&&a.version===b.version;}
        async function guard(sc){if(!same(sc,await context()))fail('Provider or identity changed; read replies again.');}
        function updateBudget(reset){
            const product=$('product').value,profile=$('profile').value;
            const profiles=offered(cap)[product];
            const ceiling=profiles?.[profile]??0;
            $('budget').disabled=busy||!ceiling;
            $('budget').max=String(ceiling||1);
            if(reset)$('budget').value=ceiling?String(ceiling):'';
            $('request').disabled=busy||!ceiling;
            $('profile').disabled=busy||!profiles;
            $('product').disabled=busy||!Object.keys(offered(cap)).length;
        }
        function updateProfiles(reset){
            const old=$('profile').value,profiles=offered(cap)[$('product').value];
            $('profile').replaceChildren();
            if(profiles){
                for(const [id,b] of Object.entries(profiles)){
                    const [w,h]=protocol($('product').value).PROFILES[id];
                    const option=el('option',label(id)+' · '+w+' × '+h+' · max '+Math.floor(b/1024)+' KiB');
                    option.value=id;$('profile').append(option);
                }
                if(Object.hasOwn(profiles,old))$('profile').value=old;
            }
            updateBudget(reset||$('profile').value!==old);
        }
        function updateProducts(){
            const old=$('product').value,products=offered(cap);
            $('product').replaceChildren();
            const placeholder=el('option',Object.keys(products).length?'Select an imagery product…':'Read provider capabilities');
            placeholder.value='';$('product').append(placeholder);
            for(const product of Object.keys(products)){
                const option=el('option',productNames[product]);option.value=product;$('product').append(option);
            }
            $('product').value=Object.hasOwn(products,old)?old:'';
            updateProfiles($('product').value!==old);
        }
        function release(){
            if(url)URL.revokeObjectURL(url);
            url=null;preview=null;drag=null;$('image').removeAttribute('src');$('image').style.width='';
            $('viewer').hidden=true;$('attribution').hidden=true;$('attribution').textContent='';$('view-provenance').replaceChildren();$('trust').checked=false;$('save').disabled=true;$('save-status').textContent='';
        }
        function reset(){
            version++;cap=null;capScope=null;release();$('history').replaceChildren();
            $('reported').textContent='Request capabilities, then read replies.';updateProducts();
        }
        function button(text,fn){const b=el('button',text,'ui-btn');b.type='button';b.addEventListener('click',fn);return b;}
        function renderInfo(m){
            const details=el('details','','mh-detail');
            details.append(el('summary','File and provenance'),
                el('p',(m.synthetic?'Test bounds':'Area')+' (W, S, E, N): '+m.bounds.join(', ')+' · '+m.crs),
                el('p','Source: '+m.source_id),el('p','SHA-256: '+m.sha256),el('p','Request: '+m.request_id));
            if(m.synthetic)details.append(el('p','Generated: '+m.generated_at+' · not an observation'));
            else details.append(el('p','Nominal WMS time: '+m.requested_observation_at),
                el('p','WMS-selected time: '+(m.selected_observation_at??'not separately reported')),
                el('p','Retrieved: '+m.retrieved_at),el('p','Reported cadence: '+m.advertised_cadence_minutes+' minutes'),
                el('p','Time evidence: '+m.time_evidence.replaceAll('_',' ')),
                el('p','WMS warning: '+(m.wms_warning??'none reported')),el('p',m.attribution+' · '+m.licence+' · '+m.licence_url),
                el('p',m.changes),el('p','Source URL: '+m.source_url),el('p','Source PNG SHA-256: '+m.source_sha256),
                el('p','Capabilities SHA-256: '+m.capabilities_sha256));
            return details;
        }
        function title(m){return productNames[m.product]+' · '+label(m.profile);}
        function renderHistory(rows,sc){
            $('history').replaceChildren();
            for(const r of records(rows,sc.id.destination,sc.provider)){
                const card=el('article','','mw-record');
                card.append(el('h3',r.imagery?title(r.imagery):'Invalid imagery request'),
                    el('p',r.id,'mp-identity'));
                if(r.imagery)card.append(el('p','Maximum '+r.imagery.maxBytes.toLocaleString()+' bytes','mw-note'));
                if(!eligible(r)){
                    card.append(el('p',r.conflict||r.rejected||r.replies.length>1||(r.errors.length&&r.replies.length)?
                        'Conflicting or rejected response':r.errors.length?'Provider error: '+r.errors.join(', '):'Awaiting response','mw-note'));
                }else{
                    const m=r.replies[0].manifest;
                    card.append(el('p',m.size.toLocaleString()+' bytes · '+m.width+' × '+m.height+' · lossless WebP','mw-note'),
                        el('p',ageInfo(m),'mw-warning'),...(m.synthetic?[]:[el('p',m.attribution+' · '+m.licence,'mw-note')]),
                        renderInfo(m),button('Verify and view',()=>run(()=>viewReply(r,sc))));
                }
                $('history').append(card);
            }
            if(!$('history').children.length)$('history').append(el('p','No correlated imagery requests.','mw-empty'));
        }
        function renderLibrary(){
            $('library-list').replaceChildren();
            if(!data)return;
            const entries=data.entries.filter(e=>($('filter').value==='all'||e.record.manifest.profile===$('filter').value)&&
                ($('product-filter').value==='all'||e.record.manifest.product===$('product-filter').value));
            for(const e of entries){
                const r=e.record,m=r.manifest,card=el('article','','mw-record');
                card.append(el('h3',title(m)),
                    el('p',m.size.toLocaleString()+' bytes · '+m.width+' × '+m.height,'mw-note'),
                    el('p',ageInfo(m),'mw-warning'),...(m.synthetic?[]:[el('p',m.attribution+' · '+m.licence,'mw-note')]),
                    el('p',states[e.file_status],'mh-file-status'),el('p','Provider: '+r.provider,'mp-identity'),renderInfo(m));
                if(e.file_status==='listed')card.append(button('Verify and open',()=>run(()=>viewSaved(e),true)));
                $('library-list').append(card);
            }
            if(!entries.length)$('library-list').append(el('p','No registered images for this selection.','mw-empty'));
        }
        async function refreshLibrary(){
            data=inventory(await call('list_maritime_imagery'));
            $('directory').textContent=data.directory;renderLibrary();
            libStatus(data.entries.length+' registered image(s) · '+data.invalid_metadata+' invalid metadata · '+data.unregistered_files+' unregistered image(s)');
        }
        async function run(fn,local=false){
            if(busy)return;
            busy=true;
            const controls=[...$('root').querySelectorAll('button,input,select')];
            const previous=controls.map(x=>x.disabled);controls.forEach(x=>x.disabled=true);
            try{await fn();}catch(e){(local?libStatus:status)(String(e.message||e),true);}
            finally{
                busy=false;controls.forEach((x,i)=>x.disabled=previous[i]);updateBudget(false);
                $('save').disabled=!desktop||!preview?.reply||!$('trust').checked;
            }
        }
        async function read(){
            const sc=await context(),rows=await call('api_conversation',{destHash:sc.provider});await guard(sc);
            release();cap=latestCapabilities(rows,sc.id.destination,sc.provider);capScope=sc;
            const products=Object.keys(offered(cap));
            $('reported').textContent=products.length?'Imagery products reported '+cap.observedAt+': '+products.map(x=>productNames[x]).join(', '):
                cap?'No unambiguous imagery capability reported.':'No correlated capabilities yet.';
            updateProducts();renderHistory(rows,sc);status('Local conversation read. No request sent.');
        }
        async function sendCapability(){
            const sc=await context(),client=RS.maritimeServices.createClient({identityHash:sc.id.hash,invoke:call,
                newRequestId:()=>hex(crypto.getRandomValues(new Uint8Array(16)))});
            await guard(sc);
            const r=await client.requestCapabilities(sc.provider);status('Capability request queued. Read replies when received. '+r.requestId);
        }
        async function send(){
            const sc=await context();if(!same(sc,capScope))fail('Read capabilities for this identity and provider first.');
            const rid=hex(crypto.getRandomValues(new Uint8Array(16)));
            const args=requestArgs(sc.id.hash,sc.provider,rid,{product:$('product').value,profile:$('profile').value,maxBytes:Number($('budget').value)},cap);
            await guard(sc);
            try{const r=await call('send_lxmf_message',{args});
                if(!r?.msg_id||r.cancelled||(r.client_msg_id&&r.client_msg_id!==args.client_msg_id))fail('Not confirmed');
            }catch(_){fail('Request acceptance uncertain; read replies before retrying. '+rid);}
            status('Imagery request queued. Read replies when received. '+rid);
        }
        function scale(){
            if(!preview)return;
            const base=actual?preview.m.width:Math.max(1,$('scroll').clientWidth);
            $('image').style.width=Math.max(1,Math.round(base*zoom))+'px';
            $('zoom').textContent=Math.round(100*zoom)+'% '+(actual?'of original':'of fit');
        }
        async function display(blob,m,selection){
            let candidate=URL.createObjectURL(blob);
            try{
                const image=$('image');
                await new Promise((resolve,reject)=>{image.onload=resolve;image.onerror=()=>reject(new Error('WebP could not be decoded.'));image.src=candidate;});
                if(image.naturalWidth!==m.width||image.naturalHeight!==m.height)fail('Decoded image dimensions differ.');
                if(selection.sc)await guard(selection.sc);
                url=candidate;candidate=null;preview={m,...selection};actual=false;zoom=1;
                $('caption').textContent=title(m)+' · '+ageInfo(m)+' (at opening)';
                $('image').alt=m.synthetic?'Verified synthetic test image, not weather':title(m)+' — '+m.requested_observation_at;
                $('attribution').hidden=m.synthetic;
                $('attribution').textContent=m.synthetic?'':m.attribution+' · '+m.licence+' · '+m.licence_url+' · '+m.changes;
                $('view-provenance').replaceChildren(renderInfo(m));
                $('viewer').hidden=false;$('trust-row').hidden=!selection.reply||!desktop;$('save-row').hidden=!selection.reply||!desktop;
                scale();$('scroll').scrollLeft=0;$('scroll').scrollTop=0;$('viewer').scrollIntoView({block:'start'});
            }catch(e){release();throw e;}
            finally{if(candidate)URL.revokeObjectURL(candidate);}
        }
        async function viewReply(r,sc){
            await guard(sc);release();if(!eligible(r))fail('No unique eligible imagery reply.');
            const reply=r.replies[0],m=reply.manifest,meta=await RS.fileMetadata(reply.storedName);
            if(meta?.size!==m.size)fail('Stored attachment size mismatch.');
            const file=await RS.fileDownload(reply.storedName,meta);
            try{
                const blob=await protocol(m.product).verifyBlob(file.blob,m,r.imagery,r.id,crypto);
                await guard(sc);await display(blob,m,{reply,sc,c:r.imagery});
                status('SHA-256, lossless WebP framing and decoded dimensions verified. Sender signature evidence unavailable in Core client API.');
            }finally{if(file?.url)URL.revokeObjectURL(file.url);}
        }
        async function viewSaved(e){
            release();const blob=await readVerified(call,e,crypto);
            await display(blob,e.record.manifest,{});
            libStatus('Saved image verified and opened locally. No Core or provider request.');
        }
        async function save(){
            if(!desktop||!preview?.reply||!$('trust').checked)fail('Verify imagery and recognize the provider first.');
            const selected=preview;await guard(selected.sc);
            const path=await call('save_maritime_imagery',{storedName:selected.reply.storedName,manifest:selected.m,
                provider:selected.sc.provider,owner:selected.sc.id.destination,maxBytes:selected.c.maxBytes});
            if(typeof path!=='string'||!path)fail('Export was not confirmed.');
            $('save-status').textContent='Verified imagery saved: '+path+(selected.m.synthetic?'':' · Keep WebP and its .json provenance together when sharing.');status('Verified imagery and provenance saved.');
            try{await refreshLibrary();}catch(e){libStatus('Saved, but library refresh failed: '+String(e.message||e),true);}
        }
        for(const id of Object.keys(p.PROFILES)){
            const f=el('option',label(id));f.value=id;$('filter').append(f);
        }
        for(const [id,name] of Object.entries(productNames)){
            const option=el('option',name);option.value=id;$('product-filter').append(option);
        }
        $('product').addEventListener('change',()=>updateProfiles(true));
        $('product-filter').addEventListener('change',renderLibrary);
        $('provider').addEventListener('input',reset);
        $('use-provider').addEventListener('click',()=>{$('provider').value=doc.getElementById('mw-provider').value;reset();});
        $('capabilities').addEventListener('click',()=>run(sendCapability));
        $('read').addEventListener('click',()=>run(read));
        $('form').addEventListener('submit',e=>{e.preventDefault();run(send);});
        $('profile').addEventListener('change',()=>updateBudget(true));
        $('refresh').addEventListener('click',()=>run(refreshLibrary,true));
        $('filter').addEventListener('change',renderLibrary);
        $('close').addEventListener('click',release);
        $('fit').addEventListener('click',()=>{actual=false;zoom=1;scale();});
        $('actual').addEventListener('click',()=>{actual=true;zoom=1;scale();});
        $('in').addEventListener('click',()=>{zoom=Math.min(4,zoom*1.25);scale();});
        $('out').addEventListener('click',()=>{zoom=Math.max(.25,zoom/1.25);scale();});
        $('trust').addEventListener('change',()=>{$('save').disabled=busy||!desktop||!preview?.reply||!$('trust').checked;});
        $('save').addEventListener('click',()=>run(save));
        const area=$('scroll');
        area.addEventListener('pointerdown',e=>{if(e.button!==0||e.pointerType==='touch')return;
            drag={id:e.pointerId,x:e.clientX,y:e.clientY,left:area.scrollLeft,top:area.scrollTop};area.setPointerCapture(e.pointerId);e.preventDefault();});
        area.addEventListener('pointermove',e=>{if(drag?.id===e.pointerId){area.scrollLeft=drag.left+drag.x-e.clientX;area.scrollTop=drag.top+drag.y-e.clientY;}});
        for(const type of ['pointerup','pointercancel','lostpointercapture'])area.addEventListener(type,()=>{drag=null;});
        updateProducts();
    }
    return Object.freeze({service,liveService,offered,records,ageInfo,latestCapabilities,requestArgs,eligible,validRecord,inventory,readVerified,mount});
});

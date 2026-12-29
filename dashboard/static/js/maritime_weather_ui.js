// Initial weather UI. No automatic network transmission or file import.
(function (root, factory) {
    if (typeof module === 'object' && module.exports) {
        module.exports = factory(require('./maritime.js'), require('./maritime_lxmf.js'), require('./maritime_parameters.js'));
    } else {
        const api = factory(root.RS.maritime, root.RS.maritimeLxmf, root.RS.maritimeParameters);
        root.RS.weatherUI = api;
        api.mount(root.document, root.RS, root.crypto);
    }
})(typeof window !== 'undefined' ? window : globalThis, function (maritime, lxmf, parameters) {
    'use strict';
    const LIMIT = 16 * 1024 * 1024;
    const ERRORS = Object.freeze({
        invalid_request: 'Request is invalid or exceeds this provider’s limits.',
        forecast_unavailable: 'No compatible forecast could be supplied. Check model availability, coverage, dates, grid, parameters and size.',
        provider_error: 'Forecast processing failed. Contact the provider operator.',
        model_required: 'Select an explicit forecast model for this provider.',
        unsupported_model: 'Requested model is not supported by this provider.',
        unsupported_grid: 'Requested grid resolution is not supported.',
        unsupported_area: 'Requested area is outside the source extent or not aligned to the grid.',
        unsupported_parameters: 'Requested weather parameters are not supported.',
        unsupported_times: 'Requested forecast duration, interval or time count exceeds source limits.',
        file_limit: 'Requested maximum file size is insufficient for this forecast.',
        source_unavailable: 'The upstream forecast source or compatible model run is unavailable.',
        validation_failed: 'The acquired GRIB2 failed validation; no file was sent.',
    });
    const FIELDS = parameters.fields;
    const hash = x => typeof x === 'string' && /^[a-f0-9]{32}$/i.test(x);
    const sha = x => typeof x === 'string' && /^[a-f0-9]{64}$/.test(x);
    const equal = (a,b) => JSON.stringify(a) === JSON.stringify(b);
    const fail = msg => { throw new Error(msg); };
    const hex = bytes => Array.from(bytes, b => b.toString(16).padStart(2,'0')).join('');

    function normalize(input) {
        const w = maritime.normalizeWeatherRequest(input);
        if (w.bounds.west >= w.bounds.east) fail('This provider requires a non-antimeridian area.');
        if (w.forecastHours > 384 || w.forecastHours % w.stepHours ||
            w.maxBytes > LIMIT || !w.parameters.every(p => Object.hasOwn(FIELDS,p))) {
            fail('Unsupported forecast duration, interval, parameters or file size.');
        }
        return w;
    }
    function parse(row) {
        try { return JSON.parse(row.content); } catch (_) { return null; }
    }
    function matches(m,w) {
        if (!m || m.type !== 'maritime.weather.response' || m.version !== 1 || m.fixture_only ||
            !sha(m.sha256) || !sha(m.source_version) || typeof m.source_id !== 'string' || !m.source_id ||
            typeof m.model !== 'string' || !m.model.trim() ||
            (w.model && m.model.trim().toUpperCase() !== w.model) ||
            !Number.isSafeInteger(m.size) || m.size <= 0 || m.size > w.maxBytes ||
            typeof m.filename !== 'string' || !/^[a-zA-Z0-9][a-zA-Z0-9._-]{0,120}\.grib2$/.test(m.filename) ||
            !equal(m.bounds, [w.bounds.west,w.bounds.south,w.bounds.east,w.bounds.north]) ||
            !maritime.sameGrid(m,w)) return false;
        const modelFields=parameters.fieldsForModel(m.model);
        if(!w.parameters.every(p=>Object.hasOwn(modelFields,p)))return false;
        const fields = w.parameters.flatMap(p => modelFields[p]).map(f => JSON.stringify(f)).sort();
        if (!Array.isArray(m.fields) || !equal(m.fields.map(f => JSON.stringify(f)).sort(),fields)) return false;
        if (!Array.isArray(m.forecast_times) || m.forecast_times.length !== w.forecastHours/w.stepHours+1 ||
            m.message_count !== m.forecast_times.length * fields.length) return false;
        const times = m.forecast_times.map(t => typeof t === 'string' ? Date.parse(t) : NaN);
        const run = typeof m.run === 'string' ? Date.parse(m.run) : NaN;
        return Number.isFinite(run) && run <= times[0] &&
            times.every((t,i) => Number.isFinite(t) && t === times[0]+i*w.stepHours*3600000);
    }
    const DELIVERY = Object.freeze({
        waiting:'Waiting to send',sending:'Sending',sent:'Sent — delivery not confirmed',
        delivered:'Delivered to destination',propagated:'In an offline inbox — awaiting retrieval',
        failed:'Not delivered',rejected:'Rejected',cancelled:'Sending cancelled',unknown:'Delivery state not reported',
    });
    function nativeDelivery(row) {
        const state=row?.state;
        if(state==='timeout'||state==='error')return 'failed';
        if(state==='sending'&&row.copy_sent===true)return 'sent';
        return typeof state==='string'&&Object.hasOwn(DELIVERY,state)?state:'unknown';
    }
    function timestamp(value) {
        if(typeof value!=='number'||!Number.isFinite(value)||value<=0)return null;
        const ms=value<1e11?value*1000:value;
        return Number.isFinite(new Date(ms).getTime())?ms:null;
    }
    function requestStatus(r) {
        const replies=r.replies.length,errors=r.errors.length,missing=r.unavailable.length;
        if(replies&&(errors||r.rejected||missing))return {group:'attention',label:'Mixed responses — review'};
        if(replies)return {group:'received',label:'Forecast received'};
        if(errors)return {group:'attention',label:'Provider reported an error'};
        if(missing)return {group:'attention',label:'Forecast attachment unavailable'};
        if(r.rejected)return {group:'attention',label:'Response could not be validated'};
        if(r.delivery.length&&r.delivery.every(x=>['failed','rejected','cancelled'].includes(x)))
            return {group:'attention',label:'Request not delivered'};
        return {group:'pending',label:'Awaiting forecast'};
    }
    function freshness(m,now=Date.now()) {
        const start=Date.parse(m.forecast_times[0]),end=Date.parse(m.forecast_times.at(-1));
        return end<now?'Forecast validity ended — historical file':start<now?'Forecast period already started':'Forecast period has not started';
    }
    function collectRecords(rows, owner, provider) {
        if (!Array.isArray(rows) || !hash(owner) || !hash(provider)) fail('Invalid message history or address.');
        const requests = new Map(), conflicts = new Set();
        for (const row of rows) {
            if (row.direction !== 'outbound' || row.source !== owner || row.destination !== provider) continue;
            const m = parse(row);
            if (!m || m.type !== 'maritime.weather.request' || m.version !== 1 || !hash(m.request_id)) continue;
            try {
                const weather = normalize(m.weather);
                const existing=requests.get(m.request_id),at=timestamp(row.timestamp),delivery=nativeDelivery(row);
                if (existing && !equal(existing.weather,weather)) {
                    conflicts.add(m.request_id);
                } else if(existing) {
                    if(!existing.delivery.includes(delivery))existing.delivery.push(delivery);
                    if(at!==null&&(existing.at===null||at<existing.at))existing.at=at;
                } else requests.set(m.request_id,{id:m.request_id,weather,at,delivery:[delivery],
                    replies:[],errors:[],unavailable:[],rejected:0});
            } catch (_) { /* malformed requests are not eligible */ }
        }
        for (const id of conflicts) requests.delete(id);
        let rejected = 0;
        for (const row of rows) {
            if (row.direction !== 'inbound' || row.source !== provider || row.destination !== owner) continue;
            const m = parse(row);
            if (!m || !['maritime.weather.response','maritime.weather.error'].includes(m.type)) continue;
            const r = requests.get(m.request_id), files = row.attachments;
            if (m.type === 'maritime.weather.error') {
                if (!r || m.version !== 1 || typeof m.code !== 'string' || !Object.hasOwn(ERRORS,m.code) ||
                    (files != null && (!Array.isArray(files) || files.length !== 0))) {
                    rejected++; if(r)r.rejected++; continue;
                }
                if (!r.errors.includes(m.code)) r.errors.push(m.code);
                continue;
            }
            if (!r || !matches(m,r.weather)) {
                rejected++; if(r)r.rejected++; continue;
            }
            if (!Array.isArray(files) || files.length !== 1 || typeof files[0]?.stored_name !== 'string' ||
                !files[0].stored_name || files[0].unavailable) {
                // Metadata matched but there is no usable native attachment.
                if(!r.unavailable.some(x=>x.sha256===m.sha256))r.unavailable.push(m);
                rejected++; continue;
            }
            if (!r.replies.some(x => x.manifest.sha256 === m.sha256 && x.storedName === files[0].stored_name)) {
                r.replies.push({manifest:m,storedName:files[0].stored_name,at:timestamp(row.timestamp)});
            }
        }
        // A later available copy can resolve the earlier missing attachment.
        for(const r of requests.values())r.unavailable=r.unavailable.filter(m=>!r.replies.some(x=>x.manifest.sha256===m.sha256));
        return {records:[...requests.values()].reverse().sort((a,b)=>(b.at||0)-(a.at||0)),rejected};
    }
    function exportName(manifest) {
        const model = manifest.model.trim().replace(/[^A-Za-z0-9._-]+/g,'-').slice(0,48);
        const run = new Date(manifest.run).toISOString().replace(/[-:]/g,'').slice(0,15);
        return 'forecast-'+model+'-'+run+'Z-'+manifest.request_id+'.grib2';
    }
    function countFrames(buffer) {
        const v = new DataView(buffer);
        let offset = 0, count = 0;
        while (offset < v.byteLength) {
            if (v.byteLength-offset < 20 || v.getUint32(offset) !== 0x47524942 ||
                v.getUint8(offset+7) !== 2 || v.getUint32(offset+8) !== 0) fail('Invalid GRIB2 framing.');
            const n = v.getUint32(offset+12);
            if (n < 20 || n > v.byteLength-offset || v.getUint32(offset+n-4) !== 0x37373737)
                fail('Incomplete GRIB2 message.');
            offset += n; count++;
        }
        return count;
    }
    async function verifyBlob(blob, manifest, crypto) {
        if (!blob || blob.size !== manifest.size || blob.size > LIMIT || !sha(manifest.sha256))
            fail('Attachment size or manifest mismatch.');
        if (!crypto || !crypto.subtle) fail('SHA-256 unavailable in this browser.');
        const bytes = await blob.arrayBuffer();
        if (hex(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes))) !== manifest.sha256)
            fail('Attachment checksum mismatch.');
        if (countFrames(bytes) !== manifest.message_count) fail('GRIB2 message count mismatch.');
    }
    async function exportDesktop(RS,reply,provider) {
        const m=reply.manifest;
        const path=await RS.invoke('save_maritime_forecast',{
            storedName:reply.storedName,filename:exportName(m),size:m.size,
            sha256:m.sha256,messageCount:m.message_count,provider,manifest:m
        });
        if(typeof path!=='string'||!path.trim())fail('Native export did not confirm a file path.');
        return path;
    }
    function mount(doc, RS, crypto) {
        const $ = id => doc.getElementById('mw-'+id);
        if (!$('form')) return;
        parameters.mount(doc,$('parameters'));
        const send = $('send'), retry = $('new'), providerInput = $('provider');
        let pending = null, busy = false, generation = 0, history=null, fileBusy=false;
        const checks=new Map(); // session-only verification history, not saved files
        const utc=ms=>ms===null?'Time not reported':new Date(ms).toISOString().slice(0,16).replace('T',' ')+' UTC';
        const dateText=value=>utc(Date.parse(value));
        const filter=$('history-filter');
        const desktop=typeof isTauriDesktop==='function'&&isTauriDesktop();
        function status(id, value, error=false) {
            $(id).textContent = value; $(id).dataset.error = String(error);
        }
        function provider() {
            const p = providerInput.value.trim().toLowerCase();
            if (!hash(p)) fail('Enter a valid LXMF provider address.');
            return p;
        }
        async function identity() {
            const id = await RS.invoke('api_identity');
            if (!id || !hash(id.hash) || !hash(id.lxmf_destination)) fail('Active Ratspeak identity unavailable.');
            return {hash:id.hash.toLowerCase(),destination:id.lxmf_destination.toLowerCase()};
        }
        function readForm() {
            const number = id => !$(id)||$(id).value === '' ? NaN : Number($(id).value);
            return normalize({
                bounds:{west:number('west'),east:number('east'),south:number('south'),north:number('north')},
                parameters:parameters.ids.filter(p => $(p)?.checked),
                model:$('model').value,
                forecastHours:number('hours'),stepHours:number('step'),...maritime.formGrid($('model').value,number('resolution'),number('resolution-lon'),number('resolution-lat')),
                maxBytes:number('budget')*1024,
            });
        }
        function syncForm() {
            for (const el of $('form').querySelectorAll('input, select')) el.disabled = busy || !!pending;
            send.disabled = busy; send.textContent = pending ? 'Retry same request' : 'Request forecast';
            retry.hidden = !pending; retry.disabled = busy;
        }
        $('form').addEventListener('submit',async e => {
            e.preventDefault();
            if (busy) return;
            busy = true; syncForm();
            try {
                const id = await identity();
                if (!pending) {
                    const p = provider();
                    if (p === id.destination) fail('Choose a different provider identity.');
                    const adapter = lxmf.createAdapter({invoke:(...args)=>RS.invoke(...args),
                        identityHash:id.hash,providers:[{destination:p}],
                        newRequestId:()=>hex(crypto.getRandomValues(new Uint8Array(16)))});
                    const weather=readForm();
                    RS.maritimeForecastConfig?.checkBeforeSend(p,id,weather);
                    pending = {adapter,prepared:adapter.prepareWeather(p,weather),id};
                }
                if (!equal(id,pending.id)) fail('Active identity changed; discard this retry.');
                const result = await pending.adapter.submitWeather(pending.prepared);
                pending = null;
                status('send-status','Queued by Ratspeak Core. Delivery is not yet confirmed. Request '+result.requestId);
            } catch (e) { status('send-status',String(e.message || e),true); }
            finally { busy = false; syncForm(); }
        });
        retry.addEventListener('click',() => {
            if (busy) return;
            pending = null; syncForm();
            status('send-status','Retry discarded. The earlier request may already have been accepted; refresh before sending again.');
        });
        function element(tag,text,cls) {
            const el = doc.createElement(tag); if (text) el.textContent = text; if (cls) el.className = cls; return el;
        }
        async function transferFile(reply,id,p,g,exportFile,onStage) {
            const m=reply.manifest;
            let file,exportRequested=false;
            const check=async()=>{
                const active=await identity();
                if(g!==generation||provider()!==p||!equal(active,id))
                    fail('Provider or active identity changed; refresh forecast history.');
            };
            await check();
            if(exportFile&&desktop){
                onStage('Verifying and exporting to Downloads…');
                const path=await exportDesktop(RS,reply,p);
                return {path};
            }
            onStage('Checking stored attachment…');
            const metadata=await RS.fileMetadata(reply.storedName);
            if(!metadata||metadata.size!==m.size)fail('Stored attachment size mismatch.');
            try {
                onStage('Reading and verifying GRIB2…');
                file=await RS.fileDownload(reply.storedName,metadata);
                await verifyBlob(file.blob,m,crypto);
                await check();
                onStage('File bytes verified');
                if(exportFile){
                    onStage('Opening file save…');
                    await RS.saveDownloadedFile({...file,filename:exportName(m)});
                    exportRequested=true;
                }
            }finally{
                if(!exportRequested&&file?.url)URL.revokeObjectURL(file.url);
            }
        }
        const fileKey=(id,p,r,reply)=>JSON.stringify([id.hash,p,r.id,reply.manifest.sha256,reply.storedName]);
        function remember(k,value){
            checks.delete(k);checks.set(k,value);
            if(checks.size>128)checks.delete(checks.keys().next().value);
        }
        function render(data,id,p,g) {
            const out=$('results');out.replaceChildren();
            const groups={received:0,pending:0,attention:0};
            for(const r of data.records)groups[requestStatus(r).group]++;
            if($('history-summary'))$('history-summary').textContent=
                groups.received+' received · '+groups.pending+' awaiting · '+groups.attention+' need attention';
            const selected=filter?.value||'all';
            const records=data.records.filter(r=>selected==='all'||requestStatus(r).group===selected);
            if(!records.length)out.append(element('p',data.records.length?'No requests in this category.':'No correlated weather requests in returned history.','mw-empty'));
            for(const r of records){
                const w=r.weather,state=requestStatus(r),card=element('article',null,'mw-record');
                const head=element('div',null,'mh-head'),badge=element('span',state.label,'mh-badge');
                badge.dataset.group=state.group;
                head.append(element('h3',(w.model||'Auto')+' forecast request'),badge);
                card.append(head,element('p',utc(r.at),'mw-note'),
                    element('p','Area (W, S, E, N): '+[w.bounds.west,w.bounds.south,w.bounds.east,w.bounds.north].join(', '),'mw-note'),
                    element('p',w.parameters.map(parameters.label).join(' · ')+' · '+maritime.gridLabel(w)+' · '+w.forecastHours+' h / '+w.stepHours+' h interval','mw-note'),
                    element('p','Request delivery: '+r.delivery.map(x=>DELIVERY[x]).join(' / '),'mw-note'));
                const detail=element('details',null,'mh-detail');
                detail.append(element('summary','Request details'),element('p','ID: '+r.id,'mw-note'),
                    element('p','Maximum GRIB2 file: '+w.maxBytes.toLocaleString()+' bytes','mw-note'));
                card.append(detail);
                if(state.group==='pending')card.append(element('p','No usable forecast response in the returned history. A delivery receipt is not a forecast response.','mw-note'));
                if(r.rejected)card.append(element('p',r.rejected+' response(s) rejected because content or metadata did not match.','mw-warning'));
                for(const code of r.errors)card.append(element('p',ERRORS[code]+' (provider response; signature evidence unavailable).','mw-warning'));
                for(const m of r.unavailable)card.append(element('p',m.model+' reply metadata received, but its GRIB2 attachment is unavailable. Refresh or check the native conversation.','mw-warning'));
                for(const reply of r.replies){
                    const m=reply.manifest,block=element('div',null,'mh-file');
                    const k=fileKey(id,p,r,reply),previous=checks.get(k);
                    block.append(element('h4',m.model+' · '+m.size.toLocaleString()+' bytes'),
                        element('p','Model run: '+dateText(m.run),'mw-note'),
                        element('p','Valid: '+dateText(m.forecast_times[0])+' – '+dateText(m.forecast_times.at(-1)),'mw-note'),
                        element('p',freshness(m),'mw-note'),
                        element('p',m.message_count+' GRIB2 messages · '+(reply.at===null?'Receipt time not reported':'Received '+utc(reply.at)),'mw-note'));
                    const fileStatus=element('p',previous?
                        previous.text+' · '+utc(previous.at):'Attachment listed in Core; file bytes not yet checked.','mh-file-status');
                    fileStatus.setAttribute('role','status');
                    const label=element('label',null,'mw-review'),box=element('input');box.type='checkbox';
                    label.append(box,doc.createTextNode('I recognise this provider. Sender signature evidence is not exposed by Core.'));
                    const verify=element('button','Verify file','ui-btn'),save=element('button',desktop?'Save to Downloads':'Verify & save','ui-btn');
                    verify.type=save.type='button';verify.disabled=save.disabled=true;
                    box.addEventListener('change',()=>{verify.disabled=save.disabled=!box.checked;});
                    async function perform(exportFile){
                        if(!box.checked||fileBusy||g!==generation)return;
                        fileBusy=true;verify.disabled=save.disabled=box.disabled=true;
                        if(filter)filter.disabled=true;
                        $('refresh').disabled=true;
                        let verified=false;
                        const current=()=>g===generation;
                        const stage=text=>{
                            if(text==='File bytes verified'){
                                verified=true;
                                remember(k,{text:'Checksum and GRIB2 framing verified in this session',at:Date.now()});
                            }
                            if(current())fileStatus.textContent=text;
                        };
                        try{
                            const result=await transferFile(reply,id,p,g,exportFile,stage);
                            const text=result?.path?'GRIB2 verified and registered in Forecast library: '+result.path:exportFile?'File verified; save requested (completion not confirmed)':'Checksum and GRIB2 framing verified in this session';
                            remember(k,{text,at:Date.now()});
                            if(current())fileStatus.textContent=text;
                        }catch(e){
                            const text=(exportFile&&desktop?'Export failed: ':verified?'File verified; save not completed: ':'File check failed: ')+String(e.message||e);
                            remember(k,{text,at:Date.now()});if(current())fileStatus.textContent=text;
                        }finally{
                            fileBusy=false;box.disabled=false;verify.disabled=save.disabled=!box.checked;
                            if(filter)filter.disabled=false;
                            $('refresh').disabled=false;
                        }
                    }
                    verify.addEventListener('click',()=>perform(false));
                    save.addEventListener('click',()=>perform(true));
                    const actions=element('div',null,'mw-actions');actions.append(verify,save);
                    block.append(fileStatus,label,actions);card.append(block);
                }
                out.append(card);
            }
        }
        filter?.addEventListener('change',()=>{
            if(history&&history.g===generation&&!fileBusy)render(history.data,history.id,history.p,history.g);
        });
        providerInput.addEventListener('input',()=>{
            generation++;history=null;
            if($('history-summary'))$('history-summary').textContent='';
            if(filter)filter.value='all';
            $('results').replaceChildren(element('p','Select Refresh for this provider.','mw-empty'));
            status('files-status','');
        });
        $('refresh').addEventListener('click',async ()=>{
            const g = ++generation;history=null;
            if($('history-summary'))$('history-summary').textContent='';
            $('refresh').disabled = true;
            $('results').replaceChildren();
            status('files-status','Reading native message history…');
            try {
                const p = provider(), id = await identity();
                const rows = await RS.invoke('api_conversation',{destHash:p});
                const active = await identity();
                if (g !== generation || !equal(id,active)) return;
                const data = collectRecords(rows,id.destination,p);
                history={data,id,p,g};render(data,id,p,g);
                status('files-status',data.records.length+' correlated request(s).'+
                    (data.rejected ? ' '+data.rejected+' response(s) rejected.' : ''));
            } catch(e) { if (g === generation) status('files-status',String(e.message || e),true); }
            finally { $('refresh').disabled = false; }
        });
    }
    return Object.freeze({normalize,collectRecords,nativeDelivery,requestStatus,freshness,exportName,countFrames,verifyBlob,exportDesktop,mount});
});

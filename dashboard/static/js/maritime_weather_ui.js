// Initial weather UI. No automatic network transmission or file import.
(function (root, factory) {
    if (typeof module === 'object' && module.exports) {
        module.exports = factory(require('./maritime.js'), require('./maritime_lxmf.js'));
    } else {
        const api = factory(root.RS.maritime, root.RS.maritimeLxmf);
        root.RS.weatherUI = api;
        api.mount(root.document, root.RS, root.crypto);
    }
})(typeof window !== 'undefined' ? window : globalThis, function (maritime, lxmf) {
    'use strict';
    const LIMIT = 16 * 1024 * 1024;
    const ERRORS = Object.freeze({
        invalid_request: 'Request is invalid or exceeds this provider’s limits.',
        forecast_unavailable: 'No compatible forecast could be supplied. Check model availability, coverage, dates, grid, parameters and size.',
        provider_error: 'Forecast processing failed. Contact the provider operator.',
    });
    const FIELDS = {wind: [['10u','heightAboveGround',10], ['10v','heightAboveGround',10]],
        pressure: [['prmsl','meanSea',0]]};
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
            m.resolutionDegrees !== w.resolutionDegrees) return false;
        const fields = w.parameters.flatMap(p => FIELDS[p]).map(f => JSON.stringify(f)).sort();
        if (!Array.isArray(m.fields) || !equal(m.fields.map(f => JSON.stringify(f)).sort(),fields)) return false;
        if (!Array.isArray(m.forecast_times) || m.forecast_times.length !== w.forecastHours/w.stepHours+1 ||
            m.message_count !== m.forecast_times.length * fields.length) return false;
        const times = m.forecast_times.map(t => typeof t === 'string' ? Date.parse(t) : NaN);
        const run = typeof m.run === 'string' ? Date.parse(m.run) : NaN;
        return Number.isFinite(run) && run <= times[0] &&
            times.every((t,i) => Number.isFinite(t) && t === times[0]+i*w.stepHours*3600000);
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
                if (requests.has(m.request_id) && !equal(requests.get(m.request_id).weather,weather)) {
                    conflicts.add(m.request_id);
                } else requests.set(m.request_id,{id:m.request_id,weather,replies:[],errors:[]});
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
                    rejected++; continue;
                }
                if (!r.errors.includes(m.code)) r.errors.push(m.code);
                continue;
            }
            if (!r || !matches(m,r.weather) || !Array.isArray(files) || files.length !== 1 ||
                typeof files[0].stored_name !== 'string' || !files[0].stored_name || files[0].unavailable) {
                rejected++; continue;
            }
            if (!r.replies.some(x => x.manifest.sha256 === m.sha256 && x.storedName === files[0].stored_name)) {
                r.replies.push({manifest:m,storedName:files[0].stored_name});
            }
        }
        return {records:[...requests.values()].reverse(),rejected};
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
    function mount(doc, RS, crypto) {
        const $ = id => doc.getElementById('mw-'+id);
        if (!$('form')) return;
        const send = $('send'), retry = $('new'), providerInput = $('provider');
        let pending = null, busy = false, generation = 0;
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
            const number = id => $(id).value === '' ? NaN : Number($(id).value);
            return normalize({
                bounds:{west:number('west'),east:number('east'),south:number('south'),north:number('north')},
                parameters:['wind','pressure'].filter(p => $(p).checked),
                model:$('model').value,
                forecastHours:number('hours'),stepHours:number('step'),resolutionDegrees:number('resolution'),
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
        async function save(reply,id,p,g) {
            const m = reply.manifest;
            let file;
            const check = async () => {
                const active = await identity();
                if (g !== generation || provider() !== p || !equal(active,id))
                    fail('Provider or active identity changed; refresh forecast messages.');
            };
            await check();
            const metadata = await RS.fileMetadata(reply.storedName);
            if (!metadata || metadata.size !== m.size) fail('Stored attachment size mismatch.');
            try {
                file = await RS.fileDownload(reply.storedName,metadata);
                await verifyBlob(file.blob,m,crypto);
                await check();
                await RS.saveDownloadedFile({...file,filename:exportName(m)});
            } catch (e) {
                if (file && file.url) URL.revokeObjectURL(file.url);
                throw e;
            }
        }
        function render(data,id,p,g) {
            const out = $('results'); out.replaceChildren();
            if (!data.records.length) out.append(element('p','No correlated weather requests in returned history.','mw-empty'));
            for (const r of data.records) {
                if (!r.replies.length && !r.errors.length) {
                    const card = element('article',null,'mw-record');
                    card.append(element('h3','Request recorded'),element('p','Model: '+(r.weather.model || 'Auto')+' · '+r.id,'mw-note'),
                        element('p','No matching response in returned history. Check delivery in Messages.','mw-note'));
                    out.append(card);
                }
                for (const code of r.errors) {
                    const card = element('article',null,'mw-record');
                    card.append(element('h3','Provider reported an error'),element('p',ERRORS[code],'mw-note'),
                        element('p','Requested model: '+(r.weather.model || 'Auto'),'mw-note'),
                        element('p','Request '+r.id+' · Sender signature evidence unavailable.','mw-note'));
                    out.append(card);
                }
                for (const reply of r.replies) {
                    const m = reply.manifest, card = element('article',null,'mw-record');
                    card.append(element('h3',m.model+' forecast'),element('p','Model run: '+m.run,'mw-note'),element('p',m.forecast_times[0]+' – '+m.forecast_times.at(-1),'mw-note'),
                        element('p',m.filename+' · '+m.size.toLocaleString()+' bytes · '+m.message_count+' GRIB2 messages','mw-note'),
                        element('p','Request '+r.id,'mw-note'));
                    const label = element('label',null,'mw-review'), box = element('input');
                    box.type = 'checkbox';
                    label.append(box,doc.createTextNode('I recognise this provider. Sender signature evidence is not exposed by Core; inspect the file before use.'));
                    const button = element('button','Verify bytes and save GRIB2','ui-btn');
                    button.type = 'button'; button.disabled = true;
                    box.addEventListener('change',()=> { button.disabled = !box.checked; });
                    button.addEventListener('click',async ()=>{
                        if (!box.checked || button.disabled) return;
                        button.disabled = true; box.disabled = true;
                        try {
                            await save(reply,id,p,g);
                            status('files-status','Checksum and GRIB2 framing verified; file save requested.');
                        } catch(e) { status('files-status',String(e.message || e),true); }
                        finally { box.disabled = false; button.disabled = !box.checked; }
                    });
                    card.append(label,button); out.append(card);
                }
            }
        }
        providerInput.addEventListener('input',()=>{
            generation++;
            $('results').replaceChildren(element('p','Select Refresh for this provider.','mw-empty'));
            status('files-status','');
        });
        $('refresh').addEventListener('click',async ()=>{
            const g = ++generation;
            $('refresh').disabled = true;
            $('results').replaceChildren();
            status('files-status','Reading native message history…');
            try {
                const p = provider(), id = await identity();
                const rows = await RS.invoke('api_conversation',{destHash:p});
                const active = await identity();
                if (g !== generation || !equal(id,active)) return;
                const data = collectRecords(rows,id.destination,p);
                render(data,id,p,g);
                status('files-status',data.records.length+' correlated request(s).'+
                    (data.rejected ? ' '+data.rejected+' response(s) rejected.' : ''));
            } catch(e) { if (g === generation) status('files-status',String(e.message || e),true); }
            finally { $('refresh').disabled = false; }
        });
    }
    return Object.freeze({normalize,collectRecords,exportName,countFrames,verifyBlob,mount});
});

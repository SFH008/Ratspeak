// Desktop-only inventory of explicitly saved GRIB2 files; no service requests.
(function(root,factory){
    if(typeof module==='object'&&module.exports)module.exports=factory(require('./maritime_parameters.js'),require('./maritime.js'));
    else {
        const api=factory(root.RS.maritimeParameters,root.RS.maritime);
        api.mount(root.document,root.RS,typeof isTauriDesktop==='function'&&isTauriDesktop());
    }
})(typeof window!=='undefined'?window:globalThis,function(parameters,maritime){
    'use strict';
    const states={listed:'File present · size matches (checksum not rechecked)',
        missing:'File missing',size_or_type_mismatch:'File size or type differs',unavailable:'File unavailable'};
    function validity(m,now=Date.now()){
        const times=Array.isArray(m?.forecast_times)?m.forecast_times.map(Date.parse):[];
        if(!times.length||times.some(t=>!Number.isFinite(t)))return 'Validity unknown';
        const start=Math.min(...times),end=Math.max(...times);
        return now>end?'Historical forecast':now>=start?'Forecast period started':'Forecast period ahead';
    }
    function select(entries,model){
        return entries.filter(e=>model==='all'||e.record?.manifest?.model===model);
    }
    function parameterLabels(fields,model){
        const id=f=>Array.isArray(f)?f.join(' '):'Unknown field';
        const raw=fields.map(id);
        const u='10u heightAboveGround 10',v='10v heightAboveGround 10';
        const paired=raw.includes(u)&&raw.includes(v);
        const labels=[];
        for(const [index,f] of raw.entries()){
            let label=f;
            if(f===u||f===v)label=paired?'Wind (10 m)':f===u?'Eastward wind (10 m)':'Northward wind (10 m)';
            label=parameters.fieldLabel(fields[index],model)||label;
            if(!labels.includes(label))labels.push(label);
        }
        return labels;
    }
    function entryKey(e){return e.record.filename+'|'+e.record.manifest.sha256;}
    function selectedPaths(data,verified,chosen){
        return data.filter(e=>verified.has(entryKey(e))&&chosen.has(entryKey(e))).map(e=>e.path);
    }
    function selectedRecords(data,verified,chosen){
        return data.filter(e=>verified.has(entryKey(e))&&chosen.has(entryKey(e)));
    }
    function time(s){
        const date=new Date(s);
        return Number.isFinite(date.getTime())?date.toISOString().slice(0,16).replace('T',' ')+' UTC':'Unknown';
    }
    function mount(doc,RS,desktop){
        const $=id=>doc.getElementById('ml-'+id),panel=$('panel');
        if(!panel||!desktop)return;
        panel.hidden=false;
        const refresh=$('refresh'),filter=$('filter'),status=$('status'),list=$('list');
        const copy=$('copy'),selection=$('selection');
        const skServer=$('sk-server'),skToken=$('sk-token'),skTokenFile=$('sk-token-file'),skPublish=$('sk-publish'),skStatus=$('sk-status');
        let data=[],busy=false,confirmKey=null;
        const verified=new Set(),chosen=new Set(),feedback=new Map();
        const element=(tag,text,cls)=>{const el=doc.createElement(tag);if(text)el.textContent=text;if(cls)el.className=cls;return el;};
        function selectionStatus(){
            const paths=selectedPaths(data,verified,chosen);
            copy.disabled=busy||!paths.length;
            const hasToken=!!skToken.value.trim(),hasFile=!!skTokenFile.value.trim();
            const twoAxis=selectedRecords(data,verified,chosen).some(e=>e.record.manifest.gridResolutionDegrees);
            const gridNotice='Signal K publication deferred for two-axis grids. GRIB2 file export remains available.';
            if(twoAxis)skStatus.textContent=gridNotice;
            else if(skStatus.textContent===gridNotice)skStatus.textContent='';
            skPublish.disabled=busy||twoAxis||!paths.length||!skServer.value.trim()||hasToken===hasFile;
            skServer.disabled=busy;skToken.disabled=busy;skTokenFile.disabled=busy;
            selection.textContent=paths.length?paths.length+' verified file(s) selected':'No verified files selected';
        }
        function button(label,action,disabled=false){
            const b=element('button',label,'ui-btn');
            b.type='button';b.disabled=busy||disabled;b.addEventListener('click',action);return b;
        }
        function setBusy(value){
            busy=value;refresh.disabled=value;filter.disabled=value;render();
        }
        async function verify(e){
            if(busy)return;
            const key=entryKey(e);
            verified.delete(key);chosen.delete(key);feedback.delete(key);
            confirmKey=null;setBusy(true);
            try{
                const path=await RS.invoke('verify_maritime_forecast',{filename:e.record.filename,sha256:e.record.manifest.sha256});
                if(path!==e.path)throw Error('Verified path differs; refresh the library');
                verified.add(key);feedback.set(key,'SHA-256 and GRIB2 framing verified in this session.');
            }catch(err){feedback.set(key,'Verification failed: '+String(err.message||err));}
            finally{setBusy(false);}
        }
        async function remove(e){
            const key=entryKey(e);
            if(busy||confirmKey!==key)return;
            confirmKey=null;verified.delete(key);chosen.delete(key);setBusy(true);
            try{
                await RS.invoke('delete_maritime_forecast',{filename:e.record.filename,sha256:e.record.manifest.sha256});
                data=data.filter(row=>entryKey(row)!==key);
                try{
                    await load();
                    status.textContent='Deleted local forecast or stale entry. '+status.textContent;
                }catch(err){status.textContent='Deleted locally; refresh failed: '+String(err.message||err);}
            }catch(err){feedback.set(key,'Deletion failed: '+String(err.message||err));}
            finally{setBusy(false);}
        }
        function render(){
            list.replaceChildren();
            selectionStatus();
            const rows=select(data,filter.value||'all');
            if(!rows.length)list.append(element('p','No registered forecasts in this selection.','mw-empty'));
            for(const e of rows){
                const r=e.record,m=r.manifest,key=entryKey(e);
                const article=element('article',null,'mw-record');
                const head=element('div',null,'mh-head');
                const badge=element('span',validity(m),'mh-badge');
                head.append(element('h3',m.model+' · '+m.size.toLocaleString()+' bytes'),badge);
                article.append(head,
                    element('p','Run: '+time(m.run),'mw-note'),
                    element('p','Valid: '+time(m.forecast_times[0])+' – '+time(m.forecast_times.at(-1)),'mw-note'),
                    element('p','Area (W, S, E, N): '+m.bounds.join(', ')+' · '+maritime.gridLabel(m),'mw-note'),
                    element('p',parameterLabels(m.fields,m.model).join(' · '),'mw-note'),
                    element('p',feedback.get(key)||states[e.file_status]||'File status unknown','mh-file-status'));
                const detail=element('details',null,'mh-detail');
                detail.append(element('summary','File and provenance'),
                    element('p',e.path,'mh-file-status'),
                    element('p','GRIB fields: '+m.fields.map(f=>Array.isArray(f)?f.join(' '):'Unknown field').join(' · '),'mw-note'),
                    element('p','Provider: '+r.provider,'mw-note'),
                    element('p','Source: '+m.source_id+' · '+m.source_version,'mw-note'),
                    element('p','Request: '+m.request_id,'mw-note'),
                    element('p','SHA-256: '+m.sha256,'mw-note'),
                    element('p','Registered: '+time(r.saved_at*1000),'mw-note'));
                const actions=element('div',null,'mw-actions');
                const label=element('label',null,'mw-note');
                const checkbox=element('input');checkbox.type='checkbox';
                checkbox.checked=chosen.has(key);checkbox.disabled=busy||!verified.has(key);
                checkbox.addEventListener('change',()=>{
                    if(checkbox.checked)chosen.add(key);else chosen.delete(key);
                    selectionStatus();
                });
                label.append(checkbox,doc.createTextNode(' Select for external use'));
                actions.append(button('Verify file',()=>verify(e),e.file_status!=='listed'),label,
                    button('Delete…',()=>{confirmKey=key;render();}));
                article.append(detail,actions);
                if(confirmKey===key){
                    const review=element('div',null,'mw-delete-confirm');
                    const confirmActions=element('div',null,'mw-actions');
                    confirmActions.append(button('Cancel',()=>{confirmKey=null;render();}),
                        button('Delete file and metadata',()=>remove(e)));
                    review.append(element('p','Permanently delete this local file and its library metadata? The original received message remains in Core.','mw-note'),
                        element('p',e.path,'mh-file-status'),confirmActions);
                    article.append(review);
                }
                list.append(article);
            }
        }
        async function load(){
                verified.clear();chosen.clear();feedback.clear();confirmKey=null;
                status.textContent='Reading local forecast library…';
                const result=await RS.invoke('list_maritime_forecasts');
                if(!result||!Array.isArray(result.entries))throw Error('Local inventory unavailable');
                data=result.entries;
                const previous=filter.value;
                const all=element('option','All models');all.value='all';filter.replaceChildren(all);
                for(const model of [...new Set(data.map(e=>e.record.manifest.model))].sort()){
                    const option=element('option',model);option.value=model;filter.append(option);
                }
                filter.value=[...filter.options].some(o=>o.value===previous)?previous:'all';
                $('directory').textContent=result.directory;
                status.textContent=data.length+' registered forecast(s)'+
                    (result.unregistered_files?' · '+result.unregistered_files+' unregistered file(s); use Save to Downloads on their original request to register':'')+
                    (result.invalid_metadata?' · '+result.invalid_metadata+' invalid metadata file(s) ignored':'');
        }
        refresh.addEventListener('click',async()=>{
            if(busy)return;
            setBusy(true);
            try{await load();}
            catch(e){data=[];status.textContent=String(e.message||e);}
            finally{setBusy(false);}
        });
        copy.addEventListener('click',async()=>{
            if(busy)return;
            const paths=selectedPaths(data,verified,chosen);
            if(!paths.length)return;
            try{
                const ok=await RS.copyText(paths.join('\n'));
                selection.textContent=ok?paths.length+' file path(s) copied for external use':'Could not copy paths; see File and provenance';
            }catch(_){selection.textContent='Could not copy paths; see File and provenance';}
        });
        skServer.addEventListener('input',selectionStatus);
        skToken.addEventListener('input',selectionStatus);
        skTokenFile.addEventListener('input',selectionStatus);
        skPublish.addEventListener('click',async()=>{
            const rows=selectedRecords(data,verified,chosen);
            const server=skServer.value.trim();
            const token=skToken.value.trim();
            const tokenFile=skTokenFile.value.trim()||null;
            if(busy||!rows.length||!server||!!token===!!tokenFile||rows.some(e=>e.record.manifest.gridResolutionDegrees))return;
            skToken.value='';confirmKey=null;setBusy(true);
            const receipts=[];
            try{
                for(const e of rows){
                    skStatus.textContent='Publishing or checking '+e.record.manifest.model+' ('+(receipts.length+1)+'/'+rows.length+')…';
                    const r=await RS.invoke('publish_maritime_forecast',{
                        filename:e.record.filename,sha256:e.record.manifest.sha256,server,token,tokenFile
                    });
                    if(!r?.dataset_id||!r?.version)throw Error('Missing publication confirmation');
                    receipts.push(e.record.manifest.model+': '+(r.already_published?'already published, verified':'published and verified')+' · '+r.dataset_id);
                }
                skStatus.textContent=receipts.join(' | ');
            }catch(err){
                skStatus.textContent=(receipts.length?receipts.join(' | ')+' | ':'')+'Stopped: '+String(err.message||err);
            }finally{setBusy(false);}
        });
        filter.addEventListener('change',()=>{confirmKey=null;render();});
    }
    return Object.freeze({validity,select,parameterLabels,entryKey,selectedPaths,selectedRecords,mount});
});

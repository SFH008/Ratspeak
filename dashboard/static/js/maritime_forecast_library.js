// Desktop-only inventory of explicitly saved GRIB2 files; no service requests.
(function(root,factory){
    if(typeof module==='object'&&module.exports)module.exports=factory();
    else {
        const api=factory();
        api.mount(root.document,root.RS,typeof isTauriDesktop==='function'&&isTauriDesktop());
    }
})(typeof window!=='undefined'?window:globalThis,function(){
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
    function time(s){
        const date=new Date(s);
        return Number.isFinite(date.getTime())?date.toISOString().slice(0,16).replace('T',' ')+' UTC':'Unknown';
    }
    function mount(doc,RS,desktop){
        const $=id=>doc.getElementById('ml-'+id),panel=$('panel');
        if(!panel||!desktop)return;
        panel.hidden=false;
        const refresh=$('refresh'),filter=$('filter'),status=$('status'),list=$('list');
        let data=[];
        const element=(tag,text,cls)=>{const el=doc.createElement(tag);if(text)el.textContent=text;if(cls)el.className=cls;return el;};
        function render(){
            list.replaceChildren();
            const rows=select(data,filter.value||'all');
            if(!rows.length)list.append(element('p','No registered forecasts in this selection.','mw-empty'));
            for(const e of rows){
                const r=e.record,m=r.manifest;
                const article=element('article',null,'mw-record');
                const head=element('div',null,'mh-head');
                const badge=element('span',validity(m),'mh-badge');
                head.append(element('h3',m.model+' · '+m.size.toLocaleString()+' bytes'),badge);
                article.append(head,
                    element('p','Run: '+time(m.run),'mw-note'),
                    element('p','Valid: '+time(m.forecast_times[0])+' – '+time(m.forecast_times.at(-1)),'mw-note'),
                    element('p','Area (W, S, E, N): '+m.bounds.join(', ')+' · '+m.resolutionDegrees+'°','mw-note'),
                    element('p',m.fields.map(f=>Array.isArray(f)?f.join(' '):'Unknown field').join(' · '),'mw-note'),
                    element('p',states[e.file_status]||'File status unknown','mh-file-status'));
                const detail=element('details',null,'mh-detail');
                detail.append(element('summary','File and provenance'),
                    element('p',e.path,'mh-file-status'),
                    element('p','Provider: '+r.provider,'mw-note'),
                    element('p','Source: '+m.source_id+' · '+m.source_version,'mw-note'),
                    element('p','Request: '+m.request_id,'mw-note'),
                    element('p','SHA-256: '+m.sha256,'mw-note'),
                    element('p','Registered: '+time(r.saved_at*1000),'mw-note'));
                article.append(detail);list.append(article);
            }
        }
        refresh.addEventListener('click',async()=>{
            refresh.disabled=true;status.textContent='Reading local forecast library…';
            try{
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
                render();
            }catch(e){data=[];list.replaceChildren();status.textContent=String(e.message||e);}
            finally{refresh.disabled=false;}
        });
        filter.addEventListener('change',render);
    }
    return Object.freeze({validity,select,mount});
});

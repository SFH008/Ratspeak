// User-initiated provider search, local saved list, explicit capability requests.
(function(root,factory){
    if(typeof module==='object'&&module.exports) module.exports=factory;
    else factory(root.document,root.RS,root.crypto,()=>root.localStorage);
})(typeof window!=='undefined'?window:globalThis,function(doc,RS,crypto,getStorage){
    'use strict';
    const $=id=>doc.getElementById(id);
    if(!$('mp-find')) return;
    const services=RS.maritimeServices, panel=$('mp-list');
    const parameterLabel=p=>RS.maritimeParameters?.label(p)||p;
    const hash=x=>typeof x==='string'&&/^[a-f0-9]{32}$/i.test(x);
    let active=null, known=[], rows=[], cap=new Map(), busy=false, storageWarning=false;
    // Read-only, identity-scoped snapshot of the explicitly read capabilities.
    RS.maritimeProviderSnapshot=destination=>active&&cap.has(destination)?
        {owner:{...active},reply:cap.get(destination)}:null;
    // Names are local peer/saved labels, never provider accreditation.
    RS.maritimeProviderInfo=destination=>{
        if(!active)return null;
        const row=rows.find(r=>r.destination===destination)||known.find(r=>r.destination===destination);
        return row?{name:row.name,owner:{...active}}:null;
    };
    const text=(tag,value,cls)=>{const e=doc.createElement(tag);e.textContent=value;if(cls)e.className=cls;return e;};
    const status=(value,error=false)=>{$('mp-status').textContent=value;$('mp-status').dataset.error=String(error);};
    const key=()=> 'maritime.providers.v1.'+active.hash;
    function load(){
        try{
            const saved=JSON.parse(getStorage().getItem(key())||'[]');
            return Array.isArray(saved)?services.candidates([],saved.slice(0,128)).map(({destination,name})=>({destination,name})):[];
        }catch(_){storageWarning=true;return [];}
    }
    function persist(){
        try{getStorage().setItem(key(),JSON.stringify(known));}
        catch(_){storageWarning=true;}
    }
    async function identity(){
        const id=await RS.invoke('api_identity');
        if(!hash(id?.hash)||!hash(id?.lxmf_destination)) throw new Error('Active Ratspeak identity unavailable');
        return {hash:id.hash.toLowerCase(),destination:id.lxmf_destination.toLowerCase()};
    }
    async function ensure(){
        const id=await identity();
        if(!active||active.hash!==id.hash||active.destination!==id.destination){
            active=id;storageWarning=false;known=load();rows=[];cap.clear();render();
        }
        return id;
    }
    function client(id){
        return services.createClient({identityHash:id.hash,invoke:(...args)=>RS.invoke(...args),
            newRequestId:()=>Array.from(crypto.getRandomValues(new Uint8Array(16)),b=>b.toString(16).padStart(2,'0')).join('')});
    }
    async function unchanged(id){
        const current=await identity();
        if(current.hash!==id.hash||current.destination!==id.destination){
            active=null;known=[];rows=[];cap.clear();
            throw new Error('Active identity changed. Find providers again.');
        }
    }
    function button(label,fn){
        const b=text('button',label,'ui-btn');b.type='button';b.disabled=busy;
        b.addEventListener('click',()=>run(fn));return b;
    }
    async function run(fn){
        if(busy)return;
        busy=true;$('mp-find').disabled=true;$('mp-add').disabled=true;
        for(const b of panel.querySelectorAll('button'))b.disabled=true;
        try{await fn();if(storageWarning)status('Provider storage unavailable; saved addresses are session-only.',true);}
        catch(e){status(String(e.message||e),true);}
        finally{busy=false;$('mp-find').disabled=false;$('mp-add').disabled=false;render();}
    }
    function seen(r){
        if(r.lastSeen===null)return 'No announcement observed';
        const age=Math.max(0,Math.floor((Date.now()-r.lastSeen*1000)/60000));
        return (age<1?'Seen less than a minute ago':age<60?'Last seen '+age+' min ago':'Last seen '+Math.floor(age/60)+' h ago')+
            (r.hops===null?'':' · '+r.hops+' hop(s)');
    }
    async function read(r,id){
        const data=await RS.invoke('api_conversation',{destHash:r.destination});
        await unchanged(id);
        const reply=services.latestCapabilities(data,id.destination,r.destination);
        if(reply)cap.set(r.destination,reply);else cap.delete(r.destination);
        return reply;
    }
    function render(){
        panel.replaceChildren();
        const merged=new Map(rows.map(r=>[r.destination,{...r,saved:known.some(k=>k.destination===r.destination)}]));
        for(const k of known)if(!merged.has(k.destination))merged.set(k.destination,services.candidates([],[k])[0]);
        const values=[...merged.values()].filter(r=>r.destination!==active?.destination);
        if(!values.length)panel.append(text('p','No providers listed. Select Find providers or add a known address.','mw-empty'));
        for(const r of values){
            const scope=active;
            async function rowIdentity(){
                const id=await ensure();
                if(!scope||id.hash!==scope.hash||id.destination!==scope.destination)
                    throw new Error('Active identity changed. Find providers again.');
                return id;
            }
            const reply=cap.get(r.destination),row=text('article','','mp-row'),info=text('div',''),actions=text('div','','mp-actions');
            info.append(text('h3',r.name),text('p',r.destination,'mp-identity'),text('p',seen(r),'mw-note'));
            if(reply){
                const models=[...new Set(reply.services.flatMap(s=>[...s.datasets,...(s.inventory==='on_demand'?s.sources:[])].map(d=>d.model)))];
                info.append(text('p',models.length?models.join(' · '):'No current datasets reported','mw-note'),
                    text('p','Capabilities reported '+reply.observedAt+' · signature evidence unavailable in client API','mw-note'));
            }else info.append(text('p','Capabilities not yet read','mw-note'));
            const selected=$('mw-provider').value.trim().toLowerCase()===r.destination;
            row.dataset.selected=String(selected);
            const choose=button(selected?'Selected · use form':'Use provider',async()=>{
                const id=await rowIdentity();await unchanged(id);
                const field=$('mw-provider');
                if(field.disabled)throw new Error('Finish or discard the current forecast retry first.');
                field.value=r.destination;field.dispatchEvent(new Event('input',{bubbles:true}));
                status('Selected '+r.name+'. Configure and submit your forecast manually.');
                $('mw-form').scrollIntoView({block:'start'});
            });
            choose.setAttribute('aria-pressed',String(selected));
            actions.append(choose,button('Request capabilities',async()=>{
                const id=await rowIdentity();
                if(id.destination===r.destination)throw new Error('Choose a different provider');
                const result=await client(id).requestCapabilities(r.destination);
                status('Capability request queued. Select Read replies when received. '+result.requestId);
            }),button('Read replies',async()=>{
                const id=await rowIdentity();const found=await read(r,id);
                status(found?'Correlated capability reply read from Core.':'No correlated capability reply yet.');
            }),button(r.saved?'Forget':'Save',async()=>{
                await rowIdentity();
                known=r.saved?known.filter(k=>k.destination!==r.destination):[...known.filter(k=>k.destination!==r.destination),{destination:r.destination,name:r.name}].slice(-128);
                persist();status(r.saved?'Provider removed from saved list.':'Provider saved.');
            }));
            row.append(info,actions);
            if(reply){
                const detail=text('div','','mp-detail');
                for(const service of reply.services)for(const d of service.datasets){
                    const item=text('div','','mp-dataset');
                    item.append(text('strong',d.model),text('p','Area (W, S, E, N): '+d.bounds.join(', '),'mw-note'),
                        text('p','Forecast: '+d.from+' – '+d.to,'mw-note'),
                        text('p',(d.parameters?.map(parameterLabel).join(' · ')||'Parameters not confirmed')+
                            (d.resolutionDegrees||d.gridResolutionDegrees?' · '+services.gridLabel(d):'')+
                            (d.stepHours?' · '+d.stepHours+' h interval':'')+
                            (d.size?' · '+d.size.toLocaleString()+' bytes':''),'mw-note'));
                    if(Date.parse(d.to)<Date.now()||(service.inventory==='prepared_manifest'&&Date.parse(d.from)<Date.now()))
                        item.append(text('p','Reported forecast window has expired or started; request fresh capability information.','mw-note'));
                    detail.append(item);
                }
                for(const service of reply.services)if(service.inventory==='on_demand')for(const source of service.sources){
                    const item=text('div','','mp-dataset');
                    item.append(text('strong',source.model+' · On demand'),
                        text('p',source.sourceId+' · '+source.parameters.map(parameterLabel).join(' · ')+' · '+services.gridLabel(source),'mw-note'),
                        text('p','Aligned regional area · up to '+source.maxTimes+' valid times per request','mw-note'),
                        text('p','Source run, forecast availability and file size checked only when requested.','mw-note'));
                    if(source.stepHoursMultiple)item.append(text('p','Forecast interval: multiples of '+source.stepHoursMultiple+' h','mw-note'));
                    if(source.maxFieldTimes)item.append(text('p','Maximum fields × times: '+source.maxFieldTimes,'mw-note'));
                    if(source.gridProcessing)item.append(text('p','Output grid: '+source.gridProcessing+' remapping','mw-note'));
                    if(source.coverageBounds)item.append(text('p','Approximate source extent (W, S, E, N): '+source.coverageBounds.join(', ')+' · actual coverage checked on request','mw-note'));
                    detail.append(item);
                }
                row.append(detail);
            }
            panel.append(row);
        }
        doc.dispatchEvent(new Event('maritime-capabilities-changed'));
    }
    $('mw-provider').addEventListener('input',render);
    $('mp-find').addEventListener('click',()=>run(async()=>{
        const id=await ensure();rows=await client(id).find(known);await unchanged(id);
        // Only local conversation reads, bounded; no automatic capability messages.
        cap.clear();
        for(const r of rows.filter(r=>r.destination!==id.destination).slice(0,12)){
            try{await read(r,id);}catch(_){/* Unreadable local history remains unknown. */}
        }
        await unchanged(id);
        status(rows.filter(r=>r.destination!==id.destination).length+' provider candidate(s). Select a provider manually.');
    }));
    $('mp-add').addEventListener('click',()=>run(async()=>{
        const id=await ensure(),destination=$('mp-address').value.trim().toLowerCase();
        if(!hash(destination)||destination===id.destination)throw new Error('Enter another valid LXMF destination.');
        const name=$('mp-name').value.trim().slice(0,80)||destination;
        known=[...known.filter(k=>k.destination!==destination),{destination,name}].slice(-128);
        persist();$('mp-name').value='';$('mp-address').value='';status('Provider saved.');
    }));
});

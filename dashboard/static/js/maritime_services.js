// Explicit catalogue lookup and capability requests; no automatic transmissions.
(function(root,factory){
    if (typeof module === 'object' && module.exports) module.exports=factory(require('./maritime.js'));
    else root.RS.maritimeServices=factory(root.RS.maritime);
})(typeof window !== 'undefined' ? window : globalThis,function(maritime){
    'use strict';
    const PREFIX='MARITIME/1 ', LEGACY='OMCN Weather Development';
    const hash=x=>typeof x==='string' && /^[a-f0-9]{32}$/i.test(x);
    function address(x){
        if(!hash(x)) throw new TypeError('Invalid LXMF address');
        return x.toLowerCase();
    }
    function candidates(rows,saved=[]){
        if(!Array.isArray(rows)||!Array.isArray(saved)) throw new TypeError('Invalid provider inventory');
        const result=new Map();
        for(const item of saved){
            if(!item||!hash(item.destination)) continue;
            const destination=address(item.destination);
            result.set(destination,{destination,name: String(item.name||destination).slice(0,80),
                saved:true,lastSeen:null,hops:null,discovery:'manual'});
        }
        for(const row of rows){
            if(!row||!hash(row.hash)||typeof row.display_name!=='string') continue;
            const destination=address(row.hash), known=result.get(destination);
            const marked=row.display_name.startsWith(PREFIX), legacy=row.display_name===LEGACY;
            if(!marked&&!legacy&&!known) continue;
            const stamp=typeof row.last_seen==='number'&&Number.isFinite(row.last_seen)&&row.last_seen>0?
                row.last_seen:null;
            if(known&&known.lastSeen!==null&&(stamp===null||stamp<known.lastSeen)) continue;
            result.set(destination,{destination,name:(marked?row.display_name.slice(PREFIX.length):
                known?.name||row.display_name).slice(0,80),saved:!!known?.saved,lastSeen:stamp,
                hops:Number.isInteger(row.hops)&&row.hops>=0?row.hops:null,
                discovery:marked?'advertised-candidate':legacy?'legacy-candidate':'manual'});
        }
        return [...result.values()].sort((a,b)=>(b.lastSeen||0)-(a.lastSeen||0));
    }
    const parse=row=>{try{return JSON.parse(row.content);}catch(_){return null;}};
    const stamp=x=>typeof x==='string'?Date.parse(x):NaN;
    const validModel=x=>typeof x==='string'&&/^[A-Za-z0-9][A-Za-z0-9 ._/-]{0,63}$/.test(x);
    function validDataset(d){
        if(!d||!validModel(d.model)||!Array.isArray(d.bounds)||d.bounds.length!==4||
            !d.bounds.every(Number.isFinite)) return false;
        const [w,s,e,n]=d.bounds;
        if(!(-180<=w&&w<e&&e<=180&&-90<=s&&s<n&&n<=90)) return false;
        const times=[d.run,d.from,d.to].map(stamp);
        if(!times.every(Number.isFinite)||times[0]>times[1]||times[1]>times[2]) return false;
        return ((!Object.hasOwn(d,'resolutionDegrees')&&!Object.hasOwn(d,'gridResolutionDegrees'))||!!maritime.gridDefinition(d))
            &&(d.size===undefined||(Number.isSafeInteger(d.size)&&d.size>0))
            &&(d.parametersExact===undefined||typeof d.parametersExact==='boolean')
            &&(d.stepHours===undefined||(Number.isInteger(d.stepHours)&&d.stepHours>=1&&d.stepHours<=384&&
                times[2]>times[1]&&(times[2]-times[1])%(d.stepHours*3600000)===0&&
                times[2]-times[1]<=384*3600000))
            &&(d.parameters===undefined||(Array.isArray(d.parameters)&&d.parameters.length<=32&&
                d.parameters.every(v=>typeof v==='string'&&v.length>0&&v.length<=64)));
    }
    function validCoverageBounds(b){
        return Array.isArray(b)&&b.length===4&&b.every(Number.isFinite)&&
            -180<=b[0]&&b[0]<b[2]&&b[2]<=180&&-90<=b[1]&&b[1]<b[3]&&b[3]<=90;
    }
    function validSource(s){
        return !!s&&validModel(s.model)&&typeof s.sourceId==='string'&&
            /^[A-Za-z0-9][A-Za-z0-9:._/-]{0,127}$/.test(s.sourceId)&&
            Array.isArray(s.parameters)&&s.parameters.length>0&&s.parameters.length<=32&&
            new Set(s.parameters).size===s.parameters.length&&
            s.parameters.every(p=>typeof p==='string'&&p.length>0&&p.length<=64)&&
            !!maritime.gridDefinition(s)&&
            Number.isInteger(s.maxTimes)&&s.maxTimes>=2&&s.maxTimes<=385&&
            Number.isInteger(s.maxForecastHour)&&s.maxForecastHour>=1&&s.maxForecastHour<=384&&
            Number.isInteger(s.hourlyThrough)&&(s.hourlyThrough>=1||(s.hourlyThrough===0&&s.stepHoursMultiple>1))&&s.hourlyThrough<=s.maxForecastHour&&
            Number.isSafeInteger(s.maxGridValues)&&s.maxGridValues>0&&
            (s.stepHoursMultiple===undefined||(Number.isInteger(s.stepHoursMultiple)&&s.stepHoursMultiple>=1&&s.stepHoursMultiple<=384))&&
            (s.maxFieldTimes===undefined||(Number.isInteger(s.maxFieldTimes)&&s.maxFieldTimes>=1&&s.maxFieldTimes<=2000))&&
            s.coverage==='aligned_nonwrapping_regional'&&
            (s.coverageBounds===undefined||validCoverageBounds(s.coverageBounds))&&
            (s.gridProcessing===undefined||s.gridProcessing==='nearest-neighbour');
    }
    function validWeather(s){
        if(!s||s.type!=='weather'||s.product!=='forecast.grib2'||!Number.isSafeInteger(s.maxBytes)||
            s.maxBytes<=0||!Array.isArray(s.datasets)||s.datasets.length>12||!s.datasets.every(validDataset))return false;
        if(s.inventory==='on_demand')return (s.requiresModel===undefined||typeof s.requiresModel==='boolean')&&
            s.datasets.length===0&&Array.isArray(s.sources)&&
            s.sources.length>0&&s.sources.length<=12&&s.sources.every(validSource);
        return ['prepared_manifest','catalogue_summary'].includes(s.inventory);
    }
    function latestCapabilities(rows,owner,provider,now=Date.now()){
        owner=address(owner);provider=address(provider);
        if(!Array.isArray(rows)) throw new TypeError('Invalid message history');
        const requested=new Set(), replies=new Map(), conflicts=new Set();
        for(const row of rows){
            if(row.direction!=='outbound'||row.source!==owner||row.destination!==provider) continue;
            const m=parse(row);
            if(m?.type==='maritime.service.capabilities.request'&&m.version===1&&hash(m.request_id))
                requested.add(m.request_id);
        }
        for(const row of rows){
            if(row.direction!=='inbound'||row.source!==provider||row.destination!==owner) continue;
            const m=parse(row);
            if(!m||m.type!=='maritime.service.capabilities.response'||m.version!==1||!requested.has(m.request_id)||
                (row.attachments!=null&&(!Array.isArray(row.attachments)||row.attachments.length!==0))||
                !Number.isFinite(stamp(m.observed_at))||stamp(m.observed_at)>now+300000||
                !Array.isArray(m.services)||m.services.length>12) continue;
            const weather=m.services.filter(validWeather);
            if(!weather.length) continue;
            const candidate={requestId:m.request_id,observedAt:m.observed_at,services:weather};
            if(replies.has(m.request_id)&&JSON.stringify(replies.get(m.request_id))!==JSON.stringify(candidate))
                conflicts.add(m.request_id);
            else replies.set(m.request_id,candidate);
        }
        for(const id of conflicts) replies.delete(id);
        return [...replies.values()].sort((a,b)=>stamp(b.observedAt)-stamp(a.observedAt))[0]||null;
    }
    function createClient({invoke,identityHash,newRequestId}){
        const identity=address(identityHash);
        if(typeof invoke!=='function'||typeof newRequestId!=='function') throw new TypeError('Client adapter required');
        return Object.freeze({
            async find(saved=[]){return candidates(await invoke('api_get_peers_snapshot'),saved);},
            async requestCapabilities(destination){
                destination=address(destination);
                const requestId=address(newRequestId());
                const content=JSON.stringify({type:'maritime.service.capabilities.request',version:1,request_id:requestId});
                const args={dest_hash:destination,identity_hash:identity,content,
                    title:'Maritime service capabilities request',delivery_method:'auto',
                    client_msg_id:'out_'+requestId,renderer:0};
                const res=await invoke('send_lxmf_message',{args});
                if(!res||res.cancelled||!res.msg_id||(res.client_msg_id&&res.client_msg_id!==args.client_msg_id))
                    throw new Error('Capability request not accepted');
                return {status:'queued',requestId,messageId:res.msg_id};
            }
        });
    }
    return Object.freeze({candidates,createClient,latestCapabilities,gridLabel:maritime.gridLabel});
});

// Configuration advice from explicitly retrieved provider manifests. No network calls.
(function(root,factory){
    if(typeof module==='object'&&module.exports)module.exports=factory();
    else root.RS.maritimeForecastConfig=factory().mount(root.document,root.RS);
})(typeof window!=='undefined'?window:globalThis,function(){
    'use strict';
    const H=3600000,PARAMS=['wind','pressure'];
    const upper=s=>typeof s==='string'?s.trim().toUpperCase():'';
    const same=(a,b)=>a.length===b.length&&[...a].sort().every((v,i)=>v===[...b].sort()[i]);
    const box=w=>['west','south','east','north'].map(k=>w.bounds[k]);
    const contains=(a,b)=>a[0]<=b[0]&&a[1]<=b[1]&&a[2]>=b[2]&&a[3]>=b[3];
    const duration=d=>(Date.parse(d.to)-Date.parse(d.from))/H;
    const validRun=(d,now)=>Date.parse(d.run)<=now&&Date.parse(d.run)>=now-24*H;
    const fresh=(d,kind,now)=>validRun(d,now)&&
        Date.parse(kind==='prepared_manifest'?d.from:d.to)>=now;
    function entries(reply){
        return (reply?.services||[]).flatMap(service=>service.datasets.map(d=>({d,kind:service.inventory,maxBytes:service.maxBytes})));
    }
    function sources(reply){
        return (reply?.services||[]).filter(s=>s.inventory==='on_demand')
            .flatMap(s=>s.sources.map(d=>({d,maxBytes:s.maxBytes})));
    }
    function sourceFailures(d,w,maxBytes){
        const why=[],b=box(w),r=d.resolutionDegrees,[west,south,east,north]=b;
        const want=upper(w.model);
        if(want&&want!=='AUTO'&&want!==upper(d.model))why.push('model');
        if(w.maxBytes>maxBytes)why.push('provider maximum file budget');
        if(!w.parameters.every(p=>d.parameters.includes(p)))why.push('parameters');
        if(w.resolutionDegrees!==r)why.push('grid resolution');
        if(!(west>=-180&&east<180&&south>=-90&&north<=90&&east-west<180&&
             east-west>=r&&north-south>=r&&b.every(v=>Number.isInteger(v/r))))why.push('aligned regional area');
        if(d.coverageBounds&&!contains(d.coverageBounds,b))why.push('source geographic extent');
        const times=w.forecastHours/w.stepHours+1;
        if(!Number.isInteger(times)||times>d.maxTimes||w.forecastHours>d.maxForecastHour)why.push('forecast time limit');
        if(w.forecastHours>d.hourlyThrough&&w.stepHours%3!==0)why.push('long-range interval');
        const fields=w.parameters.reduce((n,p)=>n+(p==='wind'?2:1),0);
        if(((east-west)/r+1)*((north-south)/r+1)*times*fields>d.maxGridValues)why.push('grid value limit');
        return why;
    }
    function settings(entry,now=Date.now()){
        const {d,kind}=entry,h=duration(d);
        if(kind!=='prepared_manifest'||!fresh(d,kind,now)||d.parametersExact!==true||
            !Array.isArray(d.parameters)||!d.parameters.length||!d.parameters.every(p=>PARAMS.includes(p))||
            new Set(d.parameters).size!==d.parameters.length||!Number.isInteger(h)||h<1||h>384||
            !Number.isInteger(d.stepHours)||d.stepHours<1||h%d.stepHours||
            !(d.resolutionDegrees>=.001&&d.resolutionDegrees<=180)||!Number.isSafeInteger(d.size)||d.size<1)
            return null;
        return {model:upper(d.model),bounds:Object.fromEntries(['west','south','east','north'].map((k,i)=>[k,d.bounds[i]])),
            parameters:[...d.parameters],forecastHours:h,stepHours:d.stepHours,resolutionDegrees:d.resolutionDegrees};
    }
    function assess(reply,w,now=Date.now()){
        if(!reply)return {state:'unknown',message:'No provider capability reply read. Configure manually.'};
        const want=upper(w.model),b=box(w),reports=entries(reply),failures=[];
        const dynamic=sources(reply);
        if(!reports.length&&!dynamic.length)return {state:'mismatch',message:'No forecast datasets were listed in this capability reply.'};
        for(const {d,maxBytes} of dynamic){
            const why=sourceFailures(d,w,maxBytes);
            if(!why.length)return {state:'unknown',message:'Matches reported on-demand source constraints. Actual run, forecast coverage, interval and file size are checked when requested.'};
            failures.push({why,model:upper(d.model),sameModel:!want||want==='AUTO'||want===upper(d.model)});
        }
        let incomplete=false;const matches=[];
        for(const entry of reports){
            const {d,kind,maxBytes}=entry,why=[];
            if(want&&want!=='AUTO'&&want!==upper(d.model))why.push('model');
            if(!fresh(d,kind,now))why.push('forecast window or model run freshness');
            if(w.maxBytes>maxBytes)why.push('provider maximum file budget');
            if(kind==='prepared_manifest'){
                if(!sameBounds(d.bounds,b))why.push('exact prepared area');
                if(d.resolutionDegrees!==undefined&&d.resolutionDegrees!==w.resolutionDegrees)why.push('grid resolution');
                if(d.parameters&&(!same(d.parameters,w.parameters)||d.parametersExact===false))why.push('prepared parameters');
                if(duration(d)!==w.forecastHours)why.push('forecast duration');
                if(d.stepHours!==undefined&&d.stepHours!==w.stepHours)why.push('forecast interval');
                if(d.size!==undefined&&d.size>w.maxBytes)why.push('file size limit');
                if(!why.length){
                    if(settings(entry,now))matches.push(entry);else incomplete=true;
                }
            }else{
                if(!contains(d.bounds,b))why.push('geographic coverage');
                if((Date.parse(d.to)-Math.max(now,Date.parse(d.from)))/H<w.forecastHours)why.push('forecast duration');
                // Catalogue time range/coverage does not prove grid, field or export size compatibility.
                if(!why.length)incomplete=true;
            }
            if(why.length)failures.push({why,model:upper(d.model),sameModel:!want||want==='AUTO'||want===upper(d.model)});
        }
        if(matches.length){
            const sizes=matches.map(x=>x.d.size),range=Math.min(...sizes)===Math.max(...sizes)?
                sizes[0].toLocaleString()+' bytes':
                Math.min(...sizes).toLocaleString()+'–'+Math.max(...sizes).toLocaleString()+' bytes';
            return {state:'match',message:'Matches reported prepared forecast settings. Reported GRIB2 file: '+range+
                ' (excluding LXMF overhead). Availability not guaranteed.'};
        }
        if(incomplete)return {state:'unknown',message:'Reported coverage or settings may match; interval, fields, grid or file size cannot be fully confirmed. Export size unknown.'};
        failures.sort((a,b)=>Number(b.sameModel)-Number(a.sameModel)||a.why.length-b.why.length);
        return {state:'mismatch',message:'No match in the reported inventory. Closest '+failures[0].model+
            ': '+failures[0].why.join(', ')+'. Refresh capabilities or review the request.'};
    }
    function sameBounds(a,b){return a.length===b.length&&a.every((v,i)=>v===b[i]);}
    function mount(doc,RS){
        const $=id=>doc.getElementById(id);
        const form=$('mw-form'),model=$('mw-model'),picker=$('mf-dataset'),apply=$('mf-apply'),ack=$('mf-ack');
        if(!form||!model||!picker)return null;
        const field=k=>$('mw-'+k),num=k=>field(k).value.trim()===''?NaN:Number(field(k).value);
        const fallback=[...model.options].map(o=>({value:o.value,label:o.textContent}));
        let selectKey='',choices=[],ackKey='',shownKey='';
        const dest=()=>field('provider').value.trim().toLowerCase();
        const snapshot=()=>RS.maritimeProviderSnapshot?.(dest())||null;
        const read=()=>({model:model.value,bounds:{west:num('west'),south:num('south'),east:num('east'),north:num('north')},
            parameters:PARAMS.filter(p=>field(p).checked),forecastHours:num('hours'),stepHours:num('step'),
            resolutionDegrees:num('resolution'),maxBytes:num('budget')*1024});
        const ready=w=>Object.values(w.bounds).every(Number.isFinite)&&w.bounds.west<w.bounds.east&&w.bounds.south<w.bounds.north&&
            w.parameters.length&&Number.isInteger(w.forecastHours)&&Number.isInteger(w.stepHours)&&w.stepHours>0&&
            w.forecastHours>=w.stepHours&&w.forecastHours%w.stepHours===0&&w.resolutionDegrees>0&&Number.isSafeInteger(w.maxBytes)&&w.maxBytes>0;
        const option=(parent,label,value)=>{const o=doc.createElement('option');o.textContent=label;o.value=value;parent.append(o);};
        const group=(label,parent)=>{const el=doc.createElement('optgroup');el.label=label;parent.append(el);return el;};
        const key=(snap,w)=>JSON.stringify([dest(),snap?.owner?.hash,snap?.reply?.requestId,w]);
        function render(){
            const snap=snapshot(),reply=snap?.reply,reported=entries(reply),now=Date.now();
            const inventoryKey=JSON.stringify([dest(),snap?.owner,reply]);
            if(inventoryKey!==selectKey){
                selectKey=inventoryKey;
                const prev=model.value;
                model.replaceChildren();option(model,fallback[0].label,'AUTO');
                const offered=[...new Set([...reported,...sources(reply)].map(e=>upper(e.d.model)).filter(m=>m&&m!=='AUTO'))];
                if(offered.length){const g=group('Reported by this provider',model);for(const m of offered)option(g,m,m);}
                const other=fallback.slice(1).filter(o=>!offered.includes(o.value));
                if(prev&&prev!=='AUTO'&&!offered.includes(prev)&&!other.some(o=>o.value===prev))other.push({value:prev,label:prev});
                if(other.length){const g=group(reply?'Other models — not confirmed':'Manual model choices',model);for(const o of other)option(g,o.label,o.value);}
                model.value=prev||'AUTO';
                choices=reported.filter(e=>settings(e,now));
                picker.replaceChildren();option(picker,'Choose prepared forecast…','');
                choices.forEach((e,i)=>option(picker,e.d.model+' · '+e.d.resolutionDegrees+'° · '+e.d.stepHours+' h · '+e.d.size.toLocaleString()+' B · '+e.d.from+' – '+e.d.to,String(i)));
                picker.value='';
            }
            const params=[...new Set([...reported,...sources(reply)].flatMap(e=>e.d.parameters||[]))];
            const resolutions=[...new Set([...reported,...sources(reply)].map(e=>e.d.resolutionDegrees).filter(x=>x!==undefined))];
            const steps=[...new Set(reported.map(e=>e.d.stepHours).filter(x=>x!==undefined))];
            $('mf-reported').textContent=reply?'Reported '+reply.observedAt+' · parameters: '+(params.join(', ')||'not confirmed')+
                ' · grids: '+(resolutions.length?resolutions.join('°, ')+'°':'not confirmed')+
                ' · intervals: '+(steps.length?steps.join(', ')+' h':sources(reply).length?'checked on request':'not confirmed')+(sources(reply).length?' · on-demand source':''):'No capabilities read for this provider. Manual configuration remains available.';
            const w=read(),result=ready(w)?assess(reply,w,now):{state:'unknown',message:'Complete the forecast settings to check compatibility.'};
            const currentKey=key(snap,w);
            if(currentKey!==shownKey){shownKey=currentKey;ack.checked=false;ackKey='';}
            $('mf-advice').textContent=result.message;$('mf-advice').dataset.state=result.state;
            $('mf-override').hidden=result.state!=='mismatch';
            // Keep the new controls consistent with the normal retry lock.
            apply.disabled=field('provider').disabled||picker.value===''||!choices[Number(picker.value)]||
                !settings(choices[Number(picker.value)],now);
        }
        form.addEventListener('input',e=>{if(e.target!==ack){ack.checked=false;ackKey='';}render();});
        form.addEventListener('change',e=>{if(e.target===ack){ackKey=ack.checked?key(snapshot(),read()):'';}render();});
        doc.addEventListener('maritime-capabilities-changed',render);
        apply.addEventListener('click',()=>{
            if(field('provider').disabled||picker.value==='')return;
            const entry=choices[Number(picker.value)],w=entry&&settings(entry);
            if(!w)return;
            model.value=w.model;
            for(const [k,v] of Object.entries(w.bounds))field(k).value=String(v);
            for(const p of PARAMS)field(p).checked=w.parameters.includes(p);
            field('hours').value=String(w.forecastHours);field('step').value=String(w.stepHours);
            field('resolution').value=String(w.resolutionDegrees);
            // Do not increase or otherwise change the user's byte budget.
            for(const k of ['model','west','south','east','north','wind','pressure','hours','step','resolution'])
                field(k).dispatchEvent(new Event('input',{bubbles:true}));
            render();
        });
        new MutationObserver(render).observe(field('provider'),{attributes:true,attributeFilter:['disabled']});
        function checkBeforeSend(p,id,w){
            const snap=RS.maritimeProviderSnapshot?.(p);
            if(!snap||snap.owner.hash!==id.hash||snap.owner.destination!==id.destination)return;
            const result=assess(snap.reply,w);
            // Compare against the precise current form fields; normalizer omits Auto.
            if(result.state==='mismatch'&&(!ack.checked||ackKey!==key(snap,read())))
                throw new Error('Review reported forecast mismatch and acknowledge it before sending.');
        }
        render();return Object.freeze({checkBeforeSend});
    }
    return Object.freeze({entries,settings,assess,mount});
});

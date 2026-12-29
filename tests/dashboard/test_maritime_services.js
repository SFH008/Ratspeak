const {test}=require('node:test');
const assert=require('node:assert/strict');
const service=require('../../dashboard/static/js/maritime_services.js');
const a='a'.repeat(32),b='b'.repeat(32),c='c'.repeat(32);
test('manual lookup reads the native peer snapshot only; names are hints not verified services',async()=>{
    const calls=[];
    const api=service.createClient({identityHash:a,newRequestId:()=>c,invoke:async(cmd)=>{
        calls.push(cmd);
        return [{hash:b,display_name:'MARITIME/1 Atlantic',last_seen:123,identity_hash:'d'.repeat(32),services:['lxmf.delivery']},
                {hash:c,display_name:'Ordinary peer',last_seen:124,services:['lxmf.delivery']}];
    }});
    assert.deepEqual(calls,[]);
    const rows=await api.find();
    assert.equal(rows.length,1);
    assert.equal(rows[0].name,'Atlantic');
    assert.equal(rows[0].discovery,'advertised-candidate');
    assert.equal(rows[0].lastSeen,123);
    assert.equal(rows[0].destination,b);
    assert.equal(rows[0].hops,null);
    assert.deepEqual(calls,['api_get_peers_snapshot']);
});
test('explicit capability request is normal LXMF; no automatic selection or polling',async()=>{
    const calls=[];
    const api=service.createClient({identityHash:a,newRequestId:()=>c,invoke:async(...args)=>{
        calls.push(args);return {msg_id:'native'};
    }});
    const result=await api.requestCapabilities(b);
    assert.equal(result.requestId,c);
    assert.equal(calls.length,1);
    assert.equal(calls[0][0],'send_lxmf_message');
    assert.deepEqual(JSON.parse(calls[0][1].args.content),{
        type:'maritime.service.capabilities.request',version:1,request_id:c});
});
test('saved destinations survive missing announcements without pretending they are reachable',()=>{
    assert.equal(service.candidates([],[{destination:b,name:'Saved'}])[0].lastSeen,null);
});

test('native peer snapshot uses LXMF hash and last_seen, not identity hash or first_seen',()=>{
    const rows=service.candidates([
        {hash:b,identity_hash:'d'.repeat(32),display_name:'MARITIME/1 Atlantic Weather Service',
            first_seen:100,last_seen:200,services:['lxmf.delivery']},
        {hash:c,display_name:'OMCN Weather Development',first_seen:50,last_seen:150,services:['lxmf.delivery']}
    ]);
    assert.deepEqual(rows.map(r=>[r.destination,r.name,r.lastSeen,r.hops]),[
        [b,'Atlantic Weather Service',200,null],[c,'OMCN Weather Development',150,null]
    ]);
});
test('correlated on-demand capability accepts source limits without inventing datasets',()=>{
    const source={model:'GFS',sourceId:'NOAA:NCEP:GFS-0.25',parameters:['wind','pressure'],
        resolutionDegrees:.25,maxTimes:25,maxForecastHour:384,hourlyThrough:120,maxGridValues:2000000,
        coverage:'aligned_nonwrapping_regional'};
    const rows=[{direction:'outbound',source:a,destination:b,content:JSON.stringify({
        type:'maritime.service.capabilities.request',version:1,request_id:c})},
        {direction:'inbound',source:b,destination:a,content:JSON.stringify({
            type:'maritime.service.capabilities.response',version:1,request_id:c,
            observed_at:'2026-12-28T15:00:00Z',services:[{type:'weather',product:'forecast.grib2',
                inventory:'on_demand',maxBytes:65536,datasets:[],sources:[source]}]})}];
    const now=Date.parse('2026-12-28T15:01:00Z');
    assert.deepEqual(service.latestCapabilities(rows,a,b,now).services[0].sources,[source]);
    const bad=JSON.parse(rows[1].content);bad.services[0].sources[0].maxTimes=0;
    rows[1].content=JSON.stringify(bad);
    assert.equal(service.latestCapabilities(rows,a,b,now),null);
});
test('capability preserves validated explicit model requirement',()=>{
    const source={model:'GFS',sourceId:'NOAA:NCEP:GFS-0.25',parameters:['wind','pressure'],
        resolutionDegrees:.25,maxTimes:25,maxForecastHour:384,hourlyThrough:120,maxGridValues:2000000,
        coverage:'aligned_nonwrapping_regional'};
    const rows=[{direction:'outbound',source:a,destination:b,content:JSON.stringify({
        type:'maritime.service.capabilities.request',version:1,request_id:c})},
        {direction:'inbound',source:b,destination:a,content:JSON.stringify({
            type:'maritime.service.capabilities.response',version:1,request_id:c,
            observed_at:'2026-12-28T15:00:00Z',services:[{type:'weather',product:'forecast.grib2',
                inventory:'on_demand',maxBytes:65536,datasets:[],sources:[source],requiresModel:true}]})}];
    const now=Date.parse('2026-12-28T15:01:00Z');
    assert.equal(service.latestCapabilities(rows,a,b,now).services[0].requiresModel,true);
    const bad=JSON.parse(rows[1].content);bad.services[0].requiresModel='true';
    rows[1].content=JSON.stringify(bad);
    assert.equal(service.latestCapabilities(rows,a,b,now),null);
});
test('mixed-model capability reply preserves the EWAM two-axis geometry without a scalar alias',()=>{
    const source={model:'EWAM',sourceId:'DWD:EWAM',parameters:['wave_height_significant'],
        gridResolutionDegrees:{longitude:.1,latitude:.05},maxTimes:11,maxForecastHour:78,
        hourlyThrough:78,stepHoursMultiple:1,maxFieldTimes:32,maxGridValues:2000000,
        coverage:'aligned_nonwrapping_regional',coverageBounds:[-10.5,30,42,66]};
    const gfs={...source,model:'GFS',sourceId:'NOAA:GFS',resolutionDegrees:.25,parameters:['wind']};
    delete gfs.gridResolutionDegrees;
    const rows=[{direction:'outbound',source:a,destination:b,content:JSON.stringify({
        type:'maritime.service.capabilities.request',version:1,request_id:c})},
        {direction:'inbound',source:b,destination:a,content:JSON.stringify({
            type:'maritime.service.capabilities.response',version:1,request_id:c,
            observed_at:'2026-12-29T15:00:00Z',services:[{type:'weather',product:'forecast.grib2',
                inventory:'on_demand',maxBytes:65536,datasets:[],sources:[gfs,source],requiresModel:true}]})}];
    const now=Date.parse('2026-12-29T15:01:00Z');
    assert.deepEqual(service.latestCapabilities(rows,a,b,now).services[0].sources,[gfs,source]);
    assert.equal(service.gridLabel(source),'0.1° lon × 0.05° lat');
    const bad=JSON.parse(rows[1].content);bad.services[0].sources[1].resolutionDegrees=.1;
    rows[1].content=JSON.stringify(bad);
    assert.equal(service.latestCapabilities(rows,a,b,now),null);
});

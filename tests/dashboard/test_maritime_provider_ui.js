const {test}=require('node:test');
const assert=require('node:assert/strict');
const {latestCapabilities}=require('../../dashboard/static/js/maritime_services.js');
const owner='a'.repeat(32),provider='b'.repeat(32),id='c'.repeat(32);
const observed='2026-12-28T09:29:07Z';
const req={direction:'outbound',source:owner,destination:provider,content:JSON.stringify({
    type:'maritime.service.capabilities.request',version:1,request_id:id})};
const manifest={type:'maritime.service.capabilities.response',version:1,request_id:id,observed_at:observed,
    services:[{type:'weather',product:'forecast.grib2',inventory:'prepared_manifest',maxBytes:65536,
        datasets:[{model:'ICON-EU',bounds:[-5,46,-4.5,46.5],run:'2026-12-28T00:00:00Z',
            from:'2026-12-28T11:00:00Z',to:'2026-12-28T12:00:00Z',resolutionDegrees:0.0625}]}]};
const reply={direction:'inbound',source:provider,destination:owner,content:JSON.stringify(manifest),attachments:[]};
const now=Date.parse(observed)+1000;
test('capabilities require a matching outbound request and native source/destination',()=>{
    assert.equal(latestCapabilities([reply,req],owner,provider,now).services[0].datasets[0].model,'ICON-EU');
    assert.equal(latestCapabilities([reply],owner,provider,now),null);
    assert.equal(latestCapabilities([req,{...reply,source:'d'.repeat(32)}],owner,provider,now),null);
});
test('malformed capabilities, attachments and conflicting duplicate replies are refused',()=>{
    assert.equal(latestCapabilities([req,{...reply,attachments:[{}]}],owner,provider,now),null);
    const bad=structuredClone(manifest);bad.services[0].datasets[0].bounds=[9,1,2,3];
    assert.equal(latestCapabilities([req,{...reply,content:JSON.stringify(bad)}],owner,provider,now),null);
    const diff=structuredClone(manifest);diff.services[0].datasets[0].model='GFS';
    assert.equal(latestCapabilities([req,reply,{...reply,content:JSON.stringify(diff)}],owner,provider,now),null);
});

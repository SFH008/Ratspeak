const test = require('node:test');
const assert = require('node:assert/strict');
const {webcrypto,createHash} = require('node:crypto');
const ui = require('../../dashboard/static/js/maritime_weather_ui.js');
const OWNER = 'a'.repeat(32), PROVIDER = 'b'.repeat(32), ID = 'c'.repeat(32);
const weather = {bounds:{west:-5,south:46,east:-4.75,north:46.25},
    parameters:['wind','pressure'],forecastHours:1,stepHours:1,resolutionDegrees:0.025,maxBytes:65536,format:'grib2'};
const manifest = {type:'maritime.weather.response',version:1,request_id:ID,
    model:'AROME',run:'2026-12-27T15:00:00Z',source_id:'dataset',source_version:'f'.repeat(64),
    bounds:[-5,46,-4.75,46.25],forecast_times:['2026-12-27T20:00:00Z','2026-12-27T21:00:00Z'],
    fields:[['10u','heightAboveGround',10],['10v','heightAboveGround',10],['prmsl','meanSea',0]],
    resolutionDegrees:0.025,message_count:6,size:2121,sha256:'e'.repeat(64),filename:'forecast.grib2'};
const req = {direction:'outbound',source:OWNER,destination:PROVIDER,
    content:JSON.stringify({type:'maritime.weather.request',version:1,request_id:ID,weather})};
function response(m=manifest,overrides={}) {
    return {direction:'inbound',source:PROVIDER,destination:OWNER,content:JSON.stringify(m),
        attachments:[{stored_name:'native-file'}],...overrides};
}
function collect(...rows) { return ui.collectRecords(rows,OWNER,PROVIDER); }

test('request history matches one native reply, duplicate not repeated',()=>{
    const r=collect(req,response(),response());
    assert.equal(r.records.length,1); assert.equal(r.records[0].replies.length,1);
    assert.equal(r.records[0].replies[0].storedName,'native-file');
});
test('unanswered request is not marked delivered',()=>{
    assert.deepEqual(collect(req).records[0].replies,[]);
});
test('response without matching request is rejected',()=>{
    assert.equal(collect(response()).rejected,1);
    assert.equal(collect(req,response({...manifest,request_id:'d'.repeat(32)})).rejected,1);
});
test('wrong provider or identity is not displayed',()=>{
    assert.equal(collect(req,response(manifest,{source:OWNER})).records[0].replies.length,0);
    assert.equal(collect(req,response(manifest,{destination:PROVIDER})).records[0].replies.length,0);
});
test('incompatible metadata and unavailable attachment are rejected',()=>{
    for (const change of [{size:65537},{bounds:[0,0,1,1]},{resolutionDegrees:1},
        {forecast_times:['2026-12-27T20:00:00Z']},{fields:[manifest.fields[0]]},
        {filename:'../unsafe.grib2'},{message_count:7},{fixture_only:true}]) {
        assert.equal(collect(req,response({...manifest,...change})).rejected,1);
    }
    assert.equal(collect(req,response(manifest,{attachments:[{stored_name:'x',unavailable:true}]})).rejected,1);
});
test('conflicting request ID does not accept a reply',()=>{
    const other={...req,content:JSON.stringify({type:'maritime.weather.request',version:1,request_id:ID,
        weather:{...weather,maxBytes:4096}})};
    assert.equal(collect(req,other,response()).records.length,0);
});
test('backend request constraints are enforced',()=>{
    assert.throws(()=>ui.normalize({...weather,forecastHours:3,stepHours:2}));
    assert.throws(()=>ui.normalize({...weather,bounds:{...weather.bounds,west:179}}));
    assert.throws(()=>ui.normalize({...weather,parameters:['temperature']}));
});
function frame() {
    // Synthetic framing only, not a meteorologically valid forecast.
    const b=Buffer.alloc(20); b.write('GRIB'); b[7]=2; b.writeUInt32BE(20,12); b.write('7777',16); return b;
}
test('verify SHA256, frame count and size before export',async()=>{
    const data=Buffer.concat([frame(),frame()]);
    const m={size:data.length,sha256:createHash('sha256').update(data).digest('hex'),message_count:2};
    await ui.verifyBlob(new Blob([data]),m,webcrypto);
    await assert.rejects(ui.verifyBlob(new Blob([data]),{...m,sha256:'0'.repeat(64)},webcrypto),/checksum/);
    await assert.rejects(ui.verifyBlob(new Blob([data]),{...m,message_count:1},webcrypto),/count/);
    await assert.rejects(ui.verifyBlob(new Blob([data]),{...m,size:20},webcrypto),/size/);
    const bad=Buffer.from(data); bad[39]=0;
    await assert.rejects(ui.verifyBlob(new Blob([bad]),{...m,sha256:createHash('sha256').update(bad).digest('hex')},webcrypto),/Incomplete/);
});
test('mount is passive; explicit submit retries identical native client ID',async()=>{
    class El {
        constructor(){this.value='';this.checked=false;this.dataset={};this.handlers={};}
        addEventListener(name,fn){this.handlers[name]=fn;}
        querySelectorAll(){return [];}
    }
    const ids=['form','send','new','provider','model','west','south','east','north','wind','pressure',
        'hours','step','resolution','budget','send-status','files-status','results','refresh'];
    const elements=Object.fromEntries(ids.map(id=>[id,new El()]));
    for (const [k,v] of Object.entries({provider:PROVIDER,model:'GFS',west:'-5',south:'46',east:'-4.75',north:'46.25',
        hours:'1',step:'1',resolution:'0.025',budget:'64'})) elements[k].value=v;
    elements.wind.checked=true; elements.pressure.checked=true;
    const calls=[];
    const RS={invoke:async(name,args)=>{
        calls.push([name,args]);
        if(name==='api_identity')return {hash:'1'.repeat(32),lxmf_destination:OWNER};
        if(calls.filter(c=>c[0]==='send_lxmf_message').length===1)throw Error('Connection lost');
        return {msg_id:'accepted',client_msg_id:args.args.client_msg_id};
    }};
    ui.mount({getElementById:k=>elements[k.slice(3)]},RS,webcrypto);
    assert.equal(calls.length,0);
    const submit=elements.form.handlers.submit;
    await submit({preventDefault(){}});
    assert.equal(elements.send.textContent,'Retry same request');
    await submit({preventDefault(){}});
    const sends=calls.filter(c=>c[0]==='send_lxmf_message');
    assert.equal(sends.length,2);
    assert.deepEqual(sends[0][1],sends[1][1]);
    assert.equal(JSON.parse(sends[0][1].args.content).weather.model,'GFS');
    assert.match(elements['send-status'].textContent,/Queued.*not yet confirmed/);
});
test('correlated provider errors are displayed separately from forecast files',()=>{
    const error={type:'maritime.weather.error',version:1,request_id:ID,code:'forecast_unavailable',message:'untrusted text'};
    const row=response(error,{attachments:[]});
    const result=collect(req,row,row);
    assert.deepEqual(result.records[0].errors,['forecast_unavailable']);
    assert.equal(result.records[0].replies.length,0);
    assert.equal(collect(req,response({...error,code:'__proto__'},{attachments:[]})).rejected,1);
    assert.equal(collect(req,response(error)).rejected,1);
    assert.equal(collect(req,response({...error,request_id:'d'.repeat(32)},{attachments:[]})).rejected,1);
});
test('model selection binds request, response and comparison history; no substitution',()=>{
    const explicit={...req,content:JSON.stringify({type:'maritime.weather.request',version:1,
        request_id:ID,weather:{...weather,model:'ICON'}})};
    assert.equal(collect(explicit,response()).rejected,1);
    assert.equal(collect(explicit,response({...manifest,model:'ICON-EU'})).rejected,1);
    assert.equal(collect(explicit,response({...manifest,model:'icon'})).records[0].replies.length,1);
    const second='d'.repeat(32);
    const request2={...req,content:JSON.stringify({type:'maritime.weather.request',version:1,
        request_id:second,weather:{...weather,model:'GFS'}})};
    const result=collect(explicit,request2,response({...manifest,model:'ICON'}),
        response({...manifest,model:'GFS',request_id:second}));
    assert.deepEqual(result.records.map(r=>r.replies[0].manifest.model),['GFS','ICON']);
});
test('export names preserve model, run and request identity',()=>{
    assert.match(ui.exportName(manifest),/^forecast-AROME-20261227T150000Z-[c]{32}\.grib2$/);
    assert.notEqual(ui.exportName(manifest),ui.exportName({...manifest,model:'GFS'}));
    assert.notEqual(ui.exportName(manifest),ui.exportName({...manifest,request_id:'d'.repeat(32)}));
});
test('native delivery receipt is not a forecast and failed requests need attention',()=>{
    for(const state of ['waiting','sending','sent','delivered','propagated',undefined]){
        const record=collect({...req,state}).records[0];
        assert.equal(ui.requestStatus(record).group,'pending');
    }
    for(const state of ['failed','rejected','cancelled','timeout']){
        assert.equal(ui.requestStatus(collect({...req,state}).records[0]).group,'attention');
    }
    assert.equal(ui.nativeDelivery({state:'sending',copy_sent:true}),'sent');
    assert.equal(ui.nativeDelivery({state:'unrecognised'}),'unknown');
    assert.equal(ui.requestStatus(collect({...req,state:'failed'},response()).records[0]).group,'received');
});
test('file availability and provider errors are separate from transport status',()=>{
    const missing=response(manifest,{attachments:[]});
    const error=response({type:'maritime.weather.error',version:1,request_id:ID,code:'forecast_unavailable'},{attachments:[]});
    assert.match(ui.requestStatus(collect(req,missing).records[0]).label,/unavailable/);
    assert.match(ui.requestStatus(collect(req,error).records[0]).label,/Provider/);
    assert.equal(ui.requestStatus(collect(req,missing,response()).records[0]).group,'received');
    assert.equal(ui.requestStatus(collect(req,error,response()).records[0]).group,'attention');
});
test('history timestamps, ordering and forecast freshness are independent',()=>{
    const other='d'.repeat(32);
    const second={...req,timestamp:1798400001000,content:JSON.stringify({type:'maritime.weather.request',version:1,request_id:other,weather})};
    const result=collect(second,{...req,timestamp:1798400000});
    assert.deepEqual(result.records.map(x=>x.id),[other,ID]);
    assert.equal(result.records[1].at,1798400000000);
    assert.match(ui.freshness(manifest,Date.parse('2026-12-28T00:00:00Z')),/historical/);
    assert.match(ui.freshness(manifest,Date.parse('2026-12-27T20:30:00Z')),/started/);
    assert.match(ui.freshness(manifest,Date.parse('2026-12-27T19:00:00Z')),/not started/);
});
test('desktop export invokes the local command with the correlated file and manifest, requiring a confirmed path',async()=>{
    const reply=collect(req,response()).records[0].replies[0];
    const expected='/home/dots/Downloads/Ratspeak/Weather/'+ui.exportName(manifest);
    const calls=[];
    const RS={invoke:async(name,args)=>{calls.push([name,args]);return expected;}};
    assert.equal(await ui.exportDesktop(RS,reply,PROVIDER),expected);
    assert.deepEqual(calls,[['save_maritime_forecast',{
        storedName:'native-file',filename:ui.exportName(manifest),size:2121,
        sha256:manifest.sha256,messageCount:6,provider:PROVIDER,manifest:reply.manifest
    }]]);
    await assert.rejects(ui.exportDesktop({invoke:async()=>''},reply,PROVIDER),/confirm a file path/);
    await assert.rejects(ui.exportDesktop({invoke:async()=>{throw Error('already exists');}},reply,PROVIDER),/already exists/);
});
test('new bounded provider error codes are accepted without trusting arbitrary message text',()=>{
    for(const code of ['model_required','unsupported_model','unsupported_grid','unsupported_area','unsupported_parameters',
        'unsupported_times','file_limit','source_unavailable','validation_failed']){
        const m={type:'maritime.weather.error',version:1,request_id:ID,code,message:'untrusted text'};
        const result=collect(req,response(m,{attachments:[]}));
        assert.deepEqual(result.records[0].errors,[code]);
        assert.equal(result.records[0].replies.length,0);
    }
});
test('EWAM request correlation requires exclusive exact two-axis grid metadata',()=>{
    const {resolutionDegrees,...base}=weather;
    const ew={...base,model:'EWAM',gridResolutionDegrees:{longitude:.1,latitude:.05},
        parameters:['wave_height_significant'],bounds:{west:-10,south:38,east:-8,north:39}};
    const r={...req,content:JSON.stringify({type:'maritime.weather.request',version:1,request_id:ID,weather:ew})};
    const m={...manifest,model:'EWAM',gridResolutionDegrees:ew.gridResolutionDegrees,
        fields:[['swh','meanSea',0]],bounds:[-10,38,-8,39],message_count:2};
    delete m.resolutionDegrees;
    assert.equal(collect(r,response(m)).records[0].replies.length,1);
    assert.equal(collect(r,response({...m,resolutionDegrees:.1})).rejected,1);
    assert.equal(collect(r,response({...m,gridResolutionDegrees:{longitude:.05,latitude:.1}})).rejected,1);
    assert.throws(()=>ui.normalize({...ew,resolutionDegrees:.1}));
    assert.throws(()=>ui.normalize({...base,model:'EWAM',resolutionDegrees:.1}));
});

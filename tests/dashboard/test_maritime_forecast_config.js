const {test}=require('node:test');
const assert=require('node:assert/strict');
const config=require('../../dashboard/static/js/maritime_forecast_config.js');
const now=Date.parse('2026-12-28T10:00:00Z');
const dataset={model:'ICON-EU',bounds:[-5,46,-4.5,46.5],run:'2026-12-28T00:00:00Z',
    from:'2026-12-28T11:00:00Z',to:'2026-12-28T12:00:00Z',
    parameters:['wind','pressure'],parametersExact:true,resolutionDegrees:.0625,stepHours:1,size:2694};
const reply={observedAt:'2026-12-28T09:52:51Z',services:[{inventory:'prepared_manifest',maxBytes:1048576,datasets:[dataset]}]};
const entry=config.entries(reply)[0],w={...config.settings(entry,now),maxBytes:65536};
test('prepared dataset explicit settings use real model, box, fields, grid, horizon and interval; no budget change',()=>{
    assert.deepEqual(config.settings(entry,now),{model:'ICON-EU',bounds:{west:-5,south:46,east:-4.5,north:46.5},
        parameters:['wind','pressure'],forecastHours:1,stepHours:1,resolutionDegrees:.0625});
    assert.equal(config.assess(reply,w,now).state,'match');
    assert.match(config.assess(reply,w,now).message,/2,694 bytes|2694 bytes/);
});
test('prepared forecast mismatch: model, exact area, interval, fields, grid, size and expiry',()=>{
    for(const override of [{model:'GFS'},{bounds:{...w.bounds,west:-5.25}},{parameters:['wind']},
        {stepHours:2},{forecastHours:2},{resolutionDegrees:.25},{maxBytes:1024},{maxBytes:2097152}]){
        assert.equal(config.assess(reply,{...w,...override},now).state,'mismatch');
    }
    assert.equal(config.assess(reply,w,now+2*3600000).state,'mismatch');
    assert.equal(config.settings(entry,now+2*3600000),null);
    assert.equal(config.assess(reply,{...w,model:'AUTO'},now).state,'match');
});
test('older reply or catalogue summary does not invent an interval, fields, resolution or byte count',()=>{
    const legacy={...dataset,stepHours:undefined,parametersExact:undefined};
    const old={...reply,services:[{...reply.services[0],datasets:[legacy]}]};
    assert.equal(config.settings(config.entries(old)[0],now),null);
    assert.equal(config.assess(old,w,now).state,'unknown');
    const catalogue={...reply,services:[{inventory:'catalogue_summary',maxBytes:1048576,
        datasets:[{model:'ICON-EU',bounds:[-10,40,5,50],run:dataset.run,from:dataset.from,to:'2026-12-29T12:00:00Z'}]}]};
    assert.equal(config.assess(catalogue,w,now).state,'unknown');
    assert.equal(config.assess(catalogue,{...w,bounds:{...w.bounds,west:-15}},now).state,'mismatch');
    assert.equal(config.settings(config.entries(catalogue)[0],now),null);
    assert.equal(config.assess(null,w,now).state,'unknown');
});
test('manifest fields not exactly represented cannot be applied or declared compatible',()=>{
    const partial={...reply,services:[{...reply.services[0],datasets:[{...dataset,parametersExact:false}]}]};
    assert.equal(config.settings(config.entries(partial)[0],now),null);
    assert.equal(config.assess(partial,w,now).state,'mismatch');
});
test('on-demand constraints are advisory, not a prepared file or guaranteed availability',()=>{
    const reply={services:[{inventory:'on_demand',maxBytes:1048576,datasets:[],sources:[{
        model:'GFS',sourceId:'NOAA:NCEP:GFS-0.25',parameters:['wind','pressure'],
        resolutionDegrees:.25,maxTimes:25,maxForecastHour:384,hourlyThrough:120,
        maxGridValues:2000000,coverage:'aligned_nonwrapping_regional'}]}]};
    const req={...w,model:'GFS',resolutionDegrees:.25};
    assert.equal(config.entries(reply).length,0);
    assert.equal(config.assess(reply,req,now).state,'unknown');
    assert.match(config.assess(reply,req,now).message,/on-demand/);
    for(const override of [{model:'ICON-EU'},{resolutionDegrees:.0625},
        {bounds:{...req.bounds,west:-5.01}},{forecastHours:25},{maxBytes:2097152},
        {forecastHours:144,stepHours:8}]){
        assert.equal(config.assess(reply,{...req,...override},now).state,'mismatch');
    }
});
test('ICON-EU extent limits are advisory and no false coverage guarantee is shown',()=>{
    const reply={services:[{inventory:'on_demand',maxBytes:1048576,datasets:[],sources:[{
        model:'ICON-EU',sourceId:'DWD:ICON-EU',parameters:['wind','pressure'],
        resolutionDegrees:.0625,maxTimes:9,maxForecastHour:48,hourlyThrough:48,
        maxGridValues:2000000,coverage:'aligned_nonwrapping_regional',
        coverageBounds:[-25.5,24.8,64,71.7],gridProcessing:'nearest-neighbour'}]}]};
    const req={...w,model:'ICON-EU',resolutionDegrees:.0625};
    assert.equal(config.assess(reply,req,now).state,'unknown');
    const outside={...req,bounds:{west:-45,south:46,east:-44.5,north:46.5}};
    assert.match(config.assess(reply,outside,now).message,/source geographic extent/);
});

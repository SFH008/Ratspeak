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
test('reported grids are model-specific and do not silently modify the request',()=>{
    const dynamic={services:[{inventory:'on_demand',maxBytes:1048576,datasets:[],sources:[
        {model:'GFS',resolutionDegrees:.25},{model:'ICON-EU',resolutionDegrees:.0625}]}]};
    assert.deepEqual(config.reportedGrids(dynamic,'GFS',now),[.25]);
    assert.deepEqual(config.reportedGrids(dynamic,'ICON-EU',now),[.0625]);
    assert.deepEqual(config.reportedGrids(dynamic,'AUTO',now),[.0625,.25]);
    assert.deepEqual(config.reportedGrids(dynamic,'AROME',now),[]);
    assert.deepEqual(config.reportedGrids(null,'GFS',now),[]);
});
test('outward grid alignment is a preview only, refuses coverage clipping and blocks known mismatches',()=>{
    const dynamic={services:[{inventory:'on_demand',maxBytes:1048576,datasets:[],sources:[{
        model:'ICON-EU',resolutionDegrees:.0625,parameters:['wind','pressure'],
        maxTimes:9,maxForecastHour:48,hourlyThrough:48,maxGridValues:2000000,
        coverageBounds:[-25.5,24.8,64,71.7]}]}]};
    const req={...w,bounds:{west:-5.01,east:-4.49,south:46.01,north:46.49}};
    const original=structuredClone(req);
    const preview=config.alignedArea(dynamic,req);
    assert.deepEqual(preview.to,[-5.0625,46,-4.4375,46.5]);
    assert.equal(preview.possible,true);
    assert.deepEqual(req,original);
    assert.equal(config.assess(dynamic,req,now).blocking,true);
    assert.equal(config.assess(dynamic,{...req,bounds:preview.bounds},now).state,'unknown');
    assert.equal(config.alignedArea(dynamic,{...req,bounds:preview.bounds}),null);
    assert.equal(config.alignedArea(null,req),null);
    assert.equal(config.alignedArea(dynamic,{...req,bounds:{...req.bounds,west:-25.51}}).possible,false);
    assert.notEqual(config.assess(reply,{...w,resolutionDegrees:.25},now).blocking,true);
});
test('decimal Météo-France grids align without phantom outward expansion',()=>{
    for(const [model,r] of [['AROME',.025],['ARPEGE',.1]]){
        const reply={services:[{inventory:'on_demand',maxBytes:1048576,datasets:[],sources:[{
            model,resolutionDegrees:r,parameters:['wind','pressure'],maxTimes:9,
            maxForecastHour:42,hourlyThrough:42,maxGridValues:2000000}]}]};
        const req={...w,model,resolutionDegrees:r,bounds:{west:-5.3,south:46.1,east:-5.2,north:46.2}};
        assert.equal(config.assess(reply,req,now).state,'unknown');
        assert.equal(config.alignedArea(reply,req),null);
        const off={...req,bounds:{...req.bounds,west:-5.31}};
        const preview=config.alignedArea(reply,off);
        assert.equal(preview.possible,true);
        assert.equal(preview.to[1],46.1);
        assert.equal(preview.to[2],-5.2);
        assert.equal(config.assess(reply,{...off,bounds:preview.bounds},now).state,'unknown');
    }
});
test('configured multi-model provider requires explicit selection and never aligns Auto',()=>{
    const reply={services:[{inventory:'on_demand',requiresModel:true,maxBytes:65536,datasets:[],
        sources:[{model:'GFS',resolutionDegrees:.25,maxTimes:25,maxForecastHour:384,hourlyThrough:120,
            parameters:['wind','pressure'],maxGridValues:2000000},
            {model:'ARPEGE',resolutionDegrees:.1,maxTimes:9,maxForecastHour:102,hourlyThrough:102,
            parameters:['wind','pressure'],maxGridValues:2000000}]}]};
    const req={...w,model:'AUTO',resolutionDegrees:.25};
    assert.equal(config.assess(reply,req,now).blocking,true);
    assert.match(config.assess(reply,req,now).message,/explicit forecast model/);
    assert.equal(config.assess(reply,{...req,model:undefined},now).blocking,true);
    assert.deepEqual(config.reportedGrids(reply,'AUTO',now),[]);
    assert.equal(config.alignedArea(reply,{...req,bounds:{...req.bounds,west:-5.01}}),null);
    assert.deepEqual(config.reportedGrids(reply,'GFS',now),[.25]);
    assert.deepEqual(config.reportedGrids(reply,'ARPEGE',now),[.1]);
    assert.equal(config.assess(reply,{...req,model:'GFS'},now).state,'unknown');
    assert.equal(config.assess(reply,{...req,model:'ARPEGE'},now).blocking,true);
    assert.equal(config.assess(reply,{...req,model:'ARPEGE',resolutionDegrees:.1},now).state,'unknown');
    const legacy={services:[{...reply.services[0],requiresModel:undefined}]};
    assert.equal(config.assess(legacy,req,now).state,'unknown');
});
test('model-specific parameter inventory never implicitly selects an unsupported field',()=>{
    const source=(model,parameters,resolutionDegrees)=>({model,parameters,resolutionDegrees,
        maxTimes:9,maxForecastHour:42,hourlyThrough:42,maxGridValues:2000000});
    const reply={services:[{inventory:'on_demand',requiresModel:true,datasets:[],maxBytes:65536,
        sources:[source('AROME',['wind','pressure','gust_10m_1h_max'],.025),
            source('ARPEGE',['wind','pressure','gust_10m_1h_max','air_temperature_2m'],.1)]}]};
    assert.deepEqual(config.reportedParameters(reply,'AROME',now),['wind','pressure','gust_10m_1h_max']);
    assert.deepEqual(config.reportedParameters(reply,'AUTO',now),[]);
    assert.deepEqual(config.reportedParameters(null,'AROME',now),null);
    const req={...w,model:'AROME',resolutionDegrees:.025,parameters:['air_temperature_2m']};
    assert.equal(config.assess(reply,req,now).blocking,true);
    assert.deepEqual(req.parameters,['air_temperature_2m']);
    assert.equal(config.assess(reply,{...req,model:'ARPEGE',resolutionDegrees:.1},now).state,'unknown');
});
test('EWAM geometry uses both distinct native increments for assessment and outward alignment',()=>{
    const source={model:'EWAM',gridResolutionDegrees:{longitude:.1,latitude:.05},
        parameters:['wave_height_significant'],maxTimes:11,maxForecastHour:78,hourlyThrough:78,
        maxFieldTimes:32,stepHoursMultiple:1,maxGridValues:2000000,coverageBounds:[-10.5,30,42,66]};
    const reply={services:[{inventory:'on_demand',requiresModel:true,maxBytes:65536,datasets:[],sources:[source]}]};
    const req={model:'EWAM',gridResolutionDegrees:source.gridResolutionDegrees,parameters:source.parameters,
        bounds:{west:-10,south:38.05,east:-8,north:39},forecastHours:1,stepHours:1,maxBytes:65536};
    assert.equal(config.assess(reply,req,now).state,'unknown');
    assert.deepEqual(config.reportedGridDefinitions(reply,'EWAM',now),[{model:'EWAM',gridResolutionDegrees:source.gridResolutionDegrees}]);
    assert.deepEqual(config.reportedGrids(reply,'EWAM',now),[]);
    assert.equal(config.alignedArea(reply,req),null);
    const off={...req,bounds:{west:-10.03,south:38.02,east:-8.02,north:39.03}};
    assert.deepEqual(config.alignedArea(reply,off).to,[-10.1,38,-8,39.05]);
    assert.equal(config.assess(reply,{...req,gridResolutionDegrees:{longitude:.05,latitude:.1}},now).blocking,true);
    assert.equal(config.assess(reply,{...req,resolutionDegrees:.1},now).blocking,true);
});

const test=require('node:test');
const assert=require('node:assert/strict');
const lib=require('../../dashboard/static/js/maritime_forecast_library.js');
test('validity describes historical, current and future periods independently of storage',()=>{
    const m={forecast_times:['2026-12-28T11:00:00Z','2026-12-28T12:00:00Z']};
    assert.equal(lib.validity(m,Date.parse('2026-12-28T10:00:00Z')),'Forecast period ahead');
    assert.equal(lib.validity(m,Date.parse('2026-12-28T11:30:00Z')),'Forecast period started');
    assert.equal(lib.validity(m,Date.parse('2026-12-28T12:01:00Z')),'Historical forecast');
    assert.equal(lib.validity({forecast_times:['bad']}),'Validity unknown');
});
test('model filters do not combine or replace different forecasts',()=>{
    const g={record:{manifest:{model:'GFS'}}},i={record:{manifest:{model:'ICON-EU'}}};
    assert.deepEqual(lib.select([g,i],'all'),[g,i]);
    assert.deepEqual(lib.select([g,i],'ICON-EU'),[i]);
});
test('human-readable parameters preserve unknown fields and distinguish partial wind',()=>{
    const u=['10u','heightAboveGround',10],v=['10v','heightAboveGround',10];
    assert.deepEqual(lib.parameterLabels([u,v,['prmsl','meanSea',0],['sst','surface',0]]),
        ['Wind (10 m)','Mean sea-level pressure','sst surface 0']);
    assert.deepEqual(lib.parameterLabels([['cape','surface',0],['CAPE_ML','unknown',0]]),
        ['CAPE (surface-based)','CAPE (mean layer)']);
    assert.deepEqual(lib.parameterLabels([v]),['Northward wind (10 m)']);
});
test('external selection includes only explicitly selected and verified files across models',()=>{
    const e=(name,model)=>({path:'/Weather/'+name,record:{filename:name,manifest:{sha256:name,model}}});
    const g=e('gfs','GFS'),i=e('icon','ICON-EU'),a=e('arome','AROME');
    const chosen=new Set([lib.entryKey(g),lib.entryKey(i)]),verified=new Set([lib.entryKey(g),lib.entryKey(a)]);
    assert.deepEqual(lib.selectedPaths([g,i,a],verified,chosen),[g.path]);
    verified.add(lib.entryKey(i));
    assert.deepEqual(lib.selectedPaths([g,i,a],verified,chosen),[g.path,i.path]);
});
test('publication selection uses only verified, operator-selected records',()=>{
    const records=['GFS','ICON-EU','AROME'].map(model=>({path:'/Weather/'+model,record:{filename:model,manifest:{model,sha256:model}}}));
    const [g,i,a]=records;
    const verified=new Set([lib.entryKey(g),lib.entryKey(i)]);
    const chosen=new Set([lib.entryKey(i),lib.entryKey(a)]);
    assert.deepEqual(lib.selectedRecords(records,verified,chosen),[i]);
});
test('verified new fields retain real gust interval and air temperature labels',()=>{
    const library=require('../../dashboard/static/js/maritime_forecast_library.js');
    assert.deepEqual(library.parameterLabels([['max_i10fg','heightAboveGround',10],['2t','heightAboveGround',2],['unknown','surface',0]]),
        ['Wind gust (10 m, preceding 1 h maximum)','Air temperature (2 m)','unknown surface 0']);
});

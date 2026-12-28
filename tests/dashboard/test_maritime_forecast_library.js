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

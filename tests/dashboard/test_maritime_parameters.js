const {test}=require('node:test');
const assert=require('node:assert/strict');
const parameters=require('../../dashboard/static/js/maritime_parameters.js');
const {execFileSync}=require('node:child_process');
test('client registry fields exactly match provider registry',()=>{
    const py=JSON.parse(execFileSync(process.env.PYTHON||'python3',['-c',
        'import json; from services.maritime.weather_parameters import FIELDS; print(json.dumps(FIELDS))'],
        {encoding:'utf8'}));
    assert.deepEqual(parameters.fields,py);
    assert.equal(parameters.fieldCount(['wind','pressure','gust_10m_1h_max','air_temperature_2m']),5);
    assert.equal(parameters.registry.gust_10m_1h_max.default,false);
    assert.equal(parameters.registry.air_temperature_2m.default,false);
});
test('DWD and NOAA share physical product IDs but retain model-specific native fields',()=>{
    const py=JSON.parse(execFileSync(process.env.PYTHON||'python3',['-c',
        'import json; from services.maritime.weather_parameters import fields_for_model; print(json.dumps(fields_for_model("GWAM")))'],
        {encoding:'utf8'}));
    assert.deepEqual(parameters.fieldsForModel('GWAM'),py);
    assert.deepEqual(parameters.fieldsForModel('GFS-WAVE').wave_height_significant,[['swh','surface',1]]);
    assert.equal(parameters.fieldLabel(['swh','meanSea',0]),'Significant combined wave height');
});
test('MFWAM model-specific mean period does not get labelled DWD energy period',()=>{
    for(const model of ['MFWAM-GLOB01','MFWAM-FRANCE']){
        const py=JSON.parse(execFileSync(process.env.PYTHON||'python3',['-c',
            'import json,sys; from services.maritime.weather_parameters import fields_for_model; print(json.dumps(fields_for_model(sys.argv[1])))',model],
            {encoding:'utf8'}));
        assert.deepEqual(parameters.fieldsForModel(model),py);
        assert.equal(Object.keys(py).length,10);
        assert.equal(parameters.fieldLabel(['mwp','meanSea',0],model),'Combined wave mean period');
        assert.equal(parameters.fieldsForModel(model).wave_energy_period,undefined);
    }
    assert.equal(parameters.fieldLabel(['mwp','meanSea',0],'GWAM'),'Wave energy period (Tm-10)');
});

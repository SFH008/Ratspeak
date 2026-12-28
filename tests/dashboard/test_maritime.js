const assert = require('node:assert/strict');
const { test } = require('node:test');
const fs = require('node:fs');
const vm = require('node:vm');
const maritime = require('../../dashboard/static/js/maritime.js');

const destination = '0123456789abcdef0123456789abcdef';
const request = {
    bounds: { south: 30, north: 40, west: -15, east: -5 },
    parameters: ['wind', 'pressure'],
    forecastHours: 72, stepHours: 6, resolutionDegrees: 0.5, maxBytes: 65536,
};

test('browser load adds only the maritime namespace and does not transmit', () => {
    const source = fs.readFileSync(require.resolve('../../dashboard/static/js/maritime.js'), 'utf8');
    const window = { RS: { invoke() { assert.fail('Unexpected host call'); } } };
    vm.runInNewContext(source, { window });
    assert.equal(typeof window.RS.maritime.createClient, 'function');
    assert.equal(typeof window.RS.invoke, 'function');
});

test('weather request is local, immutable with respect to the input, and bearer-independent', () => {
    const normalized = maritime.normalizeWeatherRequest({ ...request, bearer: 'HF' });
    assert.deepEqual(normalized, { ...request, format: 'grib2' });
    normalized.bounds.north = 50;
    normalized.parameters.push('waves');
    assert.equal(request.bounds.north, 40);
    assert.equal(request.parameters.length, 2);
});

test('antimeridian regions are supported', () => {
    const bounds = { south: -20, north: 20, west: 170, east: -170 };
    assert.deepEqual(maritime.normalizeWeatherRequest({ ...request, bounds }).bounds, bounds);
});

test('invalid request inputs are refused', () => {
    for (const patch of [
        { bounds: { ...request.bounds, north: 100 } },
        { bounds: { ...request.bounds, north: 30 } },
        { bounds: { ...request.bounds, west: 180, east: -180 } },
        { maxBytes: 0 }, { maxBytes: Infinity }, { parameters: [] },
        { forecastHours: -1 }, { stepHours: 73 }, { resolutionDegrees: 0 },
    ]) assert.throws(() => maritime.normalizeWeatherRequest({ ...request, ...patch }), TypeError);
});

test('discover and submit delegate only to the injected adapter, preserving its result', async () => {
    const calls = [];
    const result = { status: 'queued', requestId: 'local-1' };
    const client = maritime.createClient({
        async discover(service) {
            calls.push([service]);
            return [{ destination: destination.toUpperCase(), name: 'Yacht C' }];
        },
        async request(...args) { calls.push(args); return result; },
    });
    assert.deepEqual(calls, []);
    assert.deepEqual(await client.discoverWeather(), [{ destination, name: 'Yacht C' }]);
    assert.equal(await client.requestWeather(destination.toUpperCase(), request), result);
    assert.deepEqual(calls, [['weather'], ['weather', destination, { ...request, format: 'grib2' }]]);
    await assert.rejects(client.requestWeather('123456789', request), TypeError);
    await assert.rejects(client.requestWeather(destination, { ...request, maxBytes: 0 }), TypeError);
    assert.equal(calls.length, 2);
});

test('missing adapters and real service failures are not reported as delivery', async () => {
    assert.throws(() => maritime.createClient(), /unavailable/);
    const client = maritime.createClient({
        async discover() { return []; },
        async request() { throw new Error('offline'); },
    });
    assert.deepEqual(await client.discoverWeather(), []);
    await assert.rejects(client.requestWeather(destination, request), /offline/);
});

test('model preference is optional, canonical and preserves legacy Auto payload',()=>{
    assert.equal(maritime.normalizeWeatherRequest({...request,model:' icon-eu '}).model,'ICON-EU');
    assert.deepEqual(maritime.normalizeWeatherRequest({...request,model:'AUTO'}),
        maritime.normalizeWeatherRequest(request));
    for (const model of [null, 1, '', 'GFS\nICON', 'x'.repeat(65)]) {
        assert.throws(()=>maritime.normalizeWeatherRequest({...request,model}),TypeError);
    }
});

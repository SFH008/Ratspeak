const assert = require('node:assert/strict');
const { test } = require('node:test');
const maritime = require('../../dashboard/static/js/maritime.js');
const native = require('../../dashboard/static/js/maritime_lxmf.js');
const provider = 'a'.repeat(32), identity = 'b'.repeat(32), requestId = 'c'.repeat(32);
const weather = {
    bounds: { south: 30, north: 40, west: -15, east: -5 },
    parameters: ['wind', 'pressure'], forecastHours: 72, stepHours: 6,
    resolutionDegrees: 0.5, maxBytes: 65536,
};

function setup(invoke, deliveryMethod = 'auto') {
    return native.createAdapter({
        invoke, identityHash: identity, providers: [{ destination: provider, name: 'Yacht C' }],
        newRequestId: () => requestId, deliveryMethod,
    });
}

test('explicit provider selection sends nothing during discovery', async () => {
    const client = maritime.createClient(setup(() => assert.fail('Unexpected transmission')));
    assert.deepEqual(await client.discoverWeather(), [{ destination: provider, name: 'Yacht C' }]);
    await assert.rejects(client.requestWeather('d'.repeat(32), weather), /not configured/);
    await assert.rejects(client.requestWeather(provider, { ...weather, maxBytes: 0 }), TypeError);
});

test('native send uses Core argument contract, identity binding and ordinary LXMF content', async () => {
    const calls = [];
    const client = maritime.createClient(setup(async (...args) => {
        calls.push(args);
        return { msg_id: 'native-message', client_msg_id: 'out_' + requestId };
    }));
    assert.deepEqual(await client.requestWeather(provider, weather),
        { status: 'queued', requestId, messageId: 'native-message' });
    assert.equal(calls.length, 1);
    const [command, { args }] = calls[0];
    assert.equal(command, 'send_lxmf_message');
    assert.equal(args.dest_hash, provider);
    assert.equal(args.identity_hash, identity);
    assert.equal(args.delivery_method, 'auto');
    assert.equal(args.client_msg_id, 'out_' + requestId);
    assert.deepEqual(JSON.parse(args.content), {
        type: 'maritime.weather.request', version: 1, request_id: requestId,
        weather: { ...weather, format: 'grib2' },
    });
});

test('explicit retry preserves request bytes and native client ID after an uncertain failure', async () => {
    const calls = [];
    const adapter = setup(async (command, payload) => {
        calls.push(payload);
        if (calls.length === 1) throw new Error('host unavailable');
        return { msg_id: 'same-message' };
    }, 'propagated');
    const prepared = adapter.prepareWeather(provider, weather);
    await assert.rejects(adapter.submitWeather(prepared), /host unavailable/);
    assert.equal((await adapter.submitWeather(prepared)).status, 'queued');
    assert.deepEqual(calls[0], calls[1]);
    assert.equal(calls[1].args.delivery_method, 'propagated');
});

test('native refusal or cancellation cannot be reported as queued', async () => {
    for (const result of [null, {}, { msg_id: 'x', cancelled: true },
        { msg_id: 'x', client_msg_id: 'wrong' }]) {
        await assert.rejects(setup(async () => result).request('weather', provider, weather), /not accepted/);
    }
});

test('invalid methods, identities, fabricated prepared requests and unknown services fail closed', async () => {
    const adapter = setup(() => assert.fail('Unexpected transmission'));
    assert.throws(() => setup(() => {}, 'paper'), TypeError);
    assert.throws(() => native.createAdapter({
        invoke() {}, identityHash: 'invalid', providers: [], newRequestId() {},
    }), TypeError);
    await assert.rejects(adapter.submitWeather({ ...adapter.prepareWeather(provider, weather) }), TypeError);
    await assert.rejects(adapter.discover('unknown'), TypeError);
});

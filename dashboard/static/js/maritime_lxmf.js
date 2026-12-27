// Initial outbound maritime adapter for the pinned Ratspeak Core IPC contract.
// No automatic service processing or network discovery is enabled here.
(function (root, factory) {
    if (typeof module === 'object' && module.exports) {
        module.exports = factory(require('./maritime.js'));
    } else {
        root.RS.maritimeLxmf = factory(root.RS.maritime);
    }
})(typeof window !== 'undefined' ? window : globalThis, function (maritime) {
    'use strict';

    const TITLE = 'Maritime weather request';
    const METHODS = ['auto', 'direct', 'propagated', 'opportunistic'];
    function hash(value) {
        if (typeof value !== 'string' || !/^[0-9a-f]{32}$/i.test(value)) {
            throw new TypeError('Expected native identity or destination hash');
        }
        return value.toLowerCase();
    }

    // Explicit provider configuration for the first interoperability increment.
    // These are addresses, not electronically verified capability advertisements.
    function createAdapter(options) {
        const { invoke, identityHash, providers, newRequestId, deliveryMethod = 'auto' } = options || {};
        if (typeof invoke !== 'function' || typeof newRequestId !== 'function' ||
            !Array.isArray(providers) || !METHODS.includes(deliveryMethod)) {
            throw new TypeError('Invalid native weather adapter configuration');
        }
        const identity = hash(identityHash);
        const configured = new Map(providers.map(p => {
            const destination = hash(p.destination);
            return [destination, Object.freeze({ destination, name: String(p.name || destination) })];
        }));

        const preparedRequests = new WeakSet();

        function prepareWeather(destination, request) {
            destination = hash(destination);
            if (!configured.has(destination)) throw new Error('Weather provider is not configured');
            const weather = maritime.normalizeWeatherRequest(request);
            const requestId = hash(newRequestId());
            // A provisional application payload inside ordinary signed LXMF content.
            // No new transport, LXMF field or Core command.
            const content = JSON.stringify({
                type: 'maritime.weather.request', version: 1, request_id: requestId, weather,
            });
            const prepared = Object.freeze({
                requestId,
                args: Object.freeze({
                    dest_hash: destination, identity_hash: identity, content, title: TITLE,
                    delivery_method: deliveryMethod, client_msg_id: 'out_' + requestId, renderer: 0,
                }),
            });
            preparedRequests.add(prepared);
            return prepared;
        }

        // Reusing the prepared request preserves the host's idempotent client ID.
        // On refusal or lost connection the caller, not this adapter, decides to retry.
        async function submitWeather(prepared) {
            if (!prepared || !preparedRequests.has(prepared) || prepared.args.identity_hash !== identity ||
                !configured.has(prepared.args.dest_hash) ||
                prepared.args.client_msg_id !== 'out_' + prepared.requestId) {
                throw new TypeError('Invalid prepared weather request');
            }
            const result = await invoke('send_lxmf_message', { args: prepared.args });
            if (!result || result.cancelled || !result.msg_id ||
                (result.client_msg_id && result.client_msg_id !== prepared.args.client_msg_id)) {
                throw new Error('Weather request was not accepted by Ratspeak Core');
            }
            return { status: 'queued', requestId: prepared.requestId, messageId: result.msg_id };
        }

        return Object.freeze({
            async discover(service) {
                if (service !== 'weather') throw new TypeError('Unsupported maritime service');
                return [...configured.values()];
            },
            async request(service, destination, weather) {
                if (service !== 'weather') throw new TypeError('Unsupported maritime service');
                return submitWeather(prepareWeather(destination, weather));
            },
            prepareWeather,
            submitWeather,
        });
    }

    return Object.freeze({ createAdapter });
});

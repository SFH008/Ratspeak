// Transport-independent application services. Not an LXMF wire protocol.
(function (root, factory) {
    const api = factory();
    if (typeof module === 'object' && module.exports) {
        module.exports = api;
    } else {
        root.RS = root.RS || {};
        root.RS.maritime = api;
    }
})(typeof window !== 'undefined' ? window : globalThis, function () {
    'use strict';

    function destinationHash(value) {
        if (typeof value !== 'string' || !/^[0-9a-f]{32}$/i.test(value)) {
            throw new TypeError('Expected a native LXMF destination hash');
        }
        return value.toLowerCase();
    }

    function coordinate(value, min, max, name) {
        if (!Number.isFinite(value) || value < min || value > max) {
            throw new TypeError('Invalid ' + name);
        }
        return value;
    }

    // A missing model means Auto; explicit model names match provider metadata
    // case-insensitively, without conflating global and regional variants.
    function normalizeModel(value) {
        if (value === undefined) return undefined;
        if (typeof value !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9 ._/-]{0,63}$/.test(value.trim())) {
            throw new TypeError('Invalid forecast model');
        }
        const model = value.trim().toUpperCase();
        return model === 'AUTO' ? undefined : model;
    }

    // Local request model; deliberately independent of provider and bearer.
    function normalizeWeatherRequest(request) {
        if (!request || !request.bounds) throw new TypeError('Weather bounds required');
        const { south, north, west, east } = request.bounds;
        const bounds = {
            south: coordinate(south, -90, 90, 'south'),
            north: coordinate(north, -90, 90, 'north'),
            west: coordinate(west, -180, 180, 'west'),
            east: coordinate(east, -180, 180, 'east'),
        };
        // West > east denotes a region crossing the antimeridian.
        if (south >= north || west === east || (west === 180 && east === -180)) {
            throw new TypeError('Empty or invalid weather region');
        }
        if (!Array.isArray(request.parameters) || !request.parameters.length ||
            !request.parameters.every(p => typeof p === 'string' && p.trim())) {
            throw new TypeError('Weather parameters required');
        }
        if (!Number.isInteger(request.forecastHours) || request.forecastHours <= 0 ||
            !Number.isInteger(request.stepHours) || request.stepHours <= 0 ||
            request.stepHours > request.forecastHours) {
            throw new TypeError('Invalid forecast period or step');
        }
        if (!Number.isFinite(request.resolutionDegrees) || request.resolutionDegrees <= 0 ||
            request.resolutionDegrees > 180) {
            throw new TypeError('Invalid grid resolution');
        }
        if (!Number.isSafeInteger(request.maxBytes) || request.maxBytes <= 0) {
            throw new TypeError('Positive response byte budget required');
        }
        const model = normalizeModel(request.model);
        return {
            bounds,
            ...(model === undefined ? {} : {model}),
            parameters: [...new Set(request.parameters.map(p => p.trim()))],
            forecastHours: request.forecastHours,
            stepHours: request.stepHours,
            resolutionDegrees: request.resolutionDegrees,
            maxBytes: request.maxBytes,
            format: 'grib2',
        };
    }

    // The adapter is supplied by the caller when a real service is available.
    // No implicit transmission, discovery or fallback occurs in this module.
    function createClient(adapter) {
        if (!adapter || typeof adapter.discover !== 'function' ||
            typeof adapter.request !== 'function') {
            throw new TypeError('Maritime service adapter unavailable');
        }
        return Object.freeze({
            async discoverWeather() {
                const providers = await adapter.discover('weather');
                if (!Array.isArray(providers)) throw new TypeError('Invalid provider list');
                return providers.map(provider => ({
                    ...provider,
                    destination: destinationHash(provider.destination),
                }));
            },
            async requestWeather(destination, request) {
                return adapter.request('weather', destinationHash(destination),
                    normalizeWeatherRequest(request));
            },
        });
    }

    return Object.freeze({ createClient, normalizeWeatherRequest });
});

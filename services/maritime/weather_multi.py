"""Operator-configured multi-model weather provider.

A request is dispatched to exactly one explicitly selected model. Underlying
adapters, private caches, transport, validation and identity remain separate
from the configuration. A source failure never causes model substitution.
"""
import json
import os
from pathlib import Path
import stat

if __package__:
    from . import weather_backend as backend, weather_acquisition as acquisition, weather_grib as grib
else:
    import weather_backend as backend
    import weather_acquisition as acquisition
    import weather_grib as grib

MODELS = ("GFS", "ICON-EU", "AROME", "ARPEGE", "GFS-WAVE", "GWAM", "EWAM", "MFWAM-GLOB01", "MFWAM-FRANCE")
AUTH_MODELS = ("AROME", "ARPEGE", "MFWAM-GLOB01", "MFWAM-FRANCE")
MAX_CONFIG_BYTES = 16384


def read_config(path):
    """Only explicit allowlisted adapter names and key-file references."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd,"rb") as stream:
            meta = os.fstat(stream.fileno())
            if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid()
                    or meta.st_mode & 0o077 or not 0 < meta.st_size <= MAX_CONFIG_BYTES):
                raise ValueError()
            raw = stream.read(MAX_CONFIG_BYTES+1)
        if len(raw) > MAX_CONFIG_BYTES:
            raise ValueError()

        def unique_keys(pairs):
            obj = {}
            for key, value in pairs:
                if key in obj:
                    raise ValueError()
                obj[key] = value
            return obj

        config = json.loads(raw, object_pairs_hook=unique_keys)
        if (not isinstance(config,dict) or set(config)!={"version","sources"}
                or type(config["version"]) is not int or config["version"] != 1
                or not isinstance(config["sources"],list) or not 1 <= len(config["sources"]) <= len(MODELS)):
            raise ValueError()
        result = {}
        for source in config["sources"]:
            if not isinstance(source, dict) or type(source.get("model")) is not str:
                raise ValueError()
            model = source["model"]
            if model not in MODELS or model in result:
                raise ValueError()
            if model in AUTH_MODELS:
                if set(source)!={"model","apiKeyFile"} or not isinstance(source["apiKeyFile"],str):
                    raise ValueError()
                path = Path(source["apiKeyFile"]).expanduser()
                if not path.is_absolute():
                    raise ValueError()
                result[model] = path
            else:
                if set(source)!={"model"}:
                    raise ValueError()
                result[model] = None
        return result
    except (OSError,ValueError,TypeError,RuntimeError,RecursionError):
        # No raw config, credential path, or contents in diagnostics.
        raise ValueError("Invalid private multi-model provider configuration") from None


class MultiModelBackend:
    def __init__(self, workers):
        if not workers or any(model not in MODELS for model in workers):
            raise ValueError("No compatible configured models")
        self.workers = dict(workers)
        self._sources = []
        # Every configured worker presents exactly its own capabilities. No
        # probing of NOAA/DWD/Météo-France during startup or capability reads.
        for model, worker in self.workers.items():
            sources = worker.source.capabilities()
            if len(sources) != 1 or sources[0].get("model") != model:
                raise ValueError("Invalid configured source model")
            self._sources.append(dict(sources[0]))

    def capabilities(self):
        return [dict(s) for s in self._sources]

    def fulfil(self, request, output):
        request = backend.parse_request(json.dumps(request),grib.MAX_RESPONSE_BYTES)
        model = grib.requested_model(request["weather"])
        if model is None:
            raise grib.AcquisitionRejected("model_required")
        if model not in self.workers:
            raise grib.AcquisitionRejected("unsupported_model")
        # No alternate worker even if the preferred source is unavailable.
        return self.workers[model].fulfil(request,output)


def configured_backend(config_path, cache_root):
    config = read_config(config_path)
    if __package__:
        from . import weather_gfs as gfs, weather_icon as icon, weather_meteofrance as mf, weather_wave_gfs as wave, weather_gwam as gwam, weather_mfwam as mfwam
    else:
        import weather_gfs as gfs
        import weather_icon as icon
        import weather_meteofrance as mf
        import weather_wave_gfs as wave
        import weather_gwam as gwam
        import weather_mfwam as mfwam
    workers = {}
    for model, key_file in config.items():
        # One bounded cache per model; no cross-model cache collisions or
        # eviction. The enclosing provider state lock protects all writers.
        cache = acquisition.SubsetCache(Path(cache_root)/model.lower())
        if model == "GFS":
            worker = acquisition.AcquisitionBackend(gfs.GfsSource(),cache)
        elif model == "GFS-WAVE":
            worker = acquisition.AcquisitionBackend(wave.GfsWaveSource(),cache)
        elif model in ("GWAM","EWAM"):
            worker = gwam.SystemGwamBackend(cache,model)
        elif model in mfwam.MODELS:
            worker = mfwam.SystemMfwamBackend(cache,model,key_file)
        elif model == "ICON-EU":
            worker = icon.SystemIconBackend(cache)
        else:
            worker = acquisition.AcquisitionBackend(mf.MeteoFranceSource(model,key_file),cache)
        workers[model] = worker
    return MultiModelBackend(workers)

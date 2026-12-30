#!/usr/bin/env python3
"""WS3-08 development weather provider: restricted loopback LXMF service.

The network service calls an injected backend. It does not own acquisition
credentials, dataset policies or physical transport selection. Only the
development listener is restricted to loopback; the service protocol is not.
"""
import argparse
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import queue
import signal
import sqlite3
import threading
import time

if __package__:
    from . import weather_backend as backend
    from . import service_capabilities as capabilities
    from . import weather_chart_dwd as chart
    from . import weather_satellite_test as imagery
    from . import weather_satellite_live as live_imagery
else:
    import weather_backend as backend
    import service_capabilities as capabilities
    import weather_chart_dwd as chart
    import weather_satellite_test as imagery
    import weather_satellite_live as live_imagery

MAX_RECORDS = 128
QUEUE_LIMIT = 8
ERRORS = {
    "invalid_request": "Request is invalid or exceeds this provider's limits.",
    "forecast_unavailable": "No compatible forecast could be supplied. Check model availability, coverage, dates, grid, parameters and size.",
    "provider_error": "Forecast processing failed. Contact the provider operator.",
    **backend.grib.REJECTION_MESSAGES,
}


def log(message):
    print(message, flush=True)


def auth_request(message, own, allowed):
    """Use the verified LXMF source hash, not any address supplied in JSON."""
    if (getattr(message, "signature_validated", None) is not True
            or message.destination_hash != own or message.source_hash not in allowed):
        return None
    content = getattr(message, "content", None)
    if not isinstance(content, bytes) or len(content) > backend.MAX_REQUEST_BYTES:
        return None
    try:
        raw = content.decode("utf-8")
        envelope = json.loads(raw)
    except (UnicodeError, ValueError, RecursionError):
        return None
    if (not isinstance(envelope, dict) or envelope.get("type") not in ("maritime.weather.request", capabilities.REQUEST, chart.REQUEST, imagery.REQUEST, live_imagery.REQUEST)
            or not backend.request_id(envelope.get("request_id"))):
        return None
    return message.source_hash.hex(), envelope["request_id"], raw


def error_response(rid, code):
    return {"type":"maritime.weather.error", "version":1, "request_id":rid,
            "code":code, "message":ERRORS[code]}


class Ledger:
    """Single worker ledger. No automatic replay after ambiguous termination."""
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("""CREATE TABLE IF NOT EXISTS requests (
            sender TEXT NOT NULL, request_id TEXT NOT NULL, body TEXT NOT NULL,
            status TEXT NOT NULL, updated TEXT NOT NULL, response TEXT,
            PRIMARY KEY(sender,request_id))""")
        self.db.commit()

    def reserve(self, sender, rid, raw):
        row = self.db.execute("SELECT body FROM requests WHERE sender=? AND request_id=?",
                              (sender,rid)).fetchone()
        if row:
            return "duplicate" if row[0] == raw else "conflict"
        if self.db.execute("SELECT count(*) FROM requests").fetchone()[0] >= MAX_RECORDS:
            return "capacity"
        self.db.execute("INSERT INTO requests VALUES(?,?,?,?,?,NULL)",
                        (sender,rid,raw,"accepted",datetime.now(timezone.utc).isoformat()))
        self.db.commit()
        return "accepted"

    def update(self, sender, rid, state, response=None):
        self.db.execute("""UPDATE requests SET status=?,updated=?,response=COALESCE(?,response)
                          WHERE sender=? AND request_id=?""",
                        (state,datetime.now(timezone.utc).isoformat(),
                         json.dumps(response) if response is not None else None,sender,rid))
        self.db.commit()

    def close(self):
        self.db.close()


def handle_job(ledger, data_backend, workdir, item, limit, send, charts=False, imagery_test=False, imagery_live=False):
    """One bounded job; send(destination, envelope, bytes|None) returns receipt state."""
    sender, rid, raw = item
    disposition = ledger.reserve(sender,rid,raw)
    if disposition != "accepted":
        log(f"{disposition.upper()} {sender} {rid}; no duplicate processing")
        return disposition
    log(f"REQUEST ACCEPTED {sender} {rid}")
    attachment = None
    try:
        envelope = json.loads(raw)
    except (ValueError,TypeError,RecursionError):
        envelope = None
    if isinstance(envelope,dict) and envelope.get("type") == capabilities.REQUEST:
        try:
            response = capabilities.response(data_backend,envelope,limit)
            if charts:
                response["services"].append(chart.capability(limit))
            if imagery_test:
                response["services"].append(imagery.capability(limit))
            if imagery_live:
                response["services"].append(live_imagery.capability(limit))
        except Exception as exc:
            response = {"type":"maritime.service.capabilities.error","version":1,
                        "request_id":rid,"code":"capabilities_unavailable"}
            log(f"CAPABILITIES UNAVAILABLE {rid} ({type(exc).__name__})")
        else:
            log(f"CAPABILITIES READY {rid}")
        ledger.update(sender,rid,"reply_pending",response)
        try:
            result = send(sender,response,None)
        except Exception:
            result = "unconfirmed"
        if result not in ("delivered","failed","unconfirmed"):
            result = "unconfirmed"
        ledger.update(sender,rid,result)
        log(f"REPLY {result.upper()} {rid} ({response['type']})")
        return result
    if isinstance(envelope,dict) and envelope.get("type") == chart.REQUEST:
        ledger.update(sender,rid,"generating")
        try:
            if not charts:
                raise chart.ChartError("chart_disabled")
            response,attachment = chart.fulfil(envelope,limit,workdir/(sender+"-"+rid))
            log(f"CHART VALIDATED {rid} {len(attachment)} bytes SHA256 {response['sha256']}")
        except chart.ChartError as exc:
            attachment = None
            response = chart.error(rid,exc.code)
            log(f"CHART REJECTED {rid} ({exc.code})")
        except Exception as exc:
            attachment = None
            response = chart.error(rid,"chart_processing_failed")
            log(f"CHART ERROR {rid} ({type(exc).__name__})")
    elif isinstance(envelope,dict) and envelope.get("type") == imagery.REQUEST:
        ledger.update(sender,rid,"generating")
        try:
            if not imagery_test:
                raise imagery.ImageryError("imagery_disabled")
            response,attachment = imagery.fulfil(envelope,limit,workdir/(sender+"-"+rid))
            imagery.verify(envelope,attachment,response,limit)
            log(f"SYNTHETIC IMAGERY VALIDATED {rid} {len(attachment)} bytes SHA256 {response['sha256']}")
        except imagery.ImageryError as exc:
            attachment = None
            response = imagery.error(rid,exc.code)
            log(f"IMAGERY REJECTED {rid} ({exc.code})")
        except Exception as exc:
            attachment = None
            response = imagery.error(rid,"imagery_processing_failed")
            log(f"IMAGERY ERROR {rid} ({type(exc).__name__})")
    elif isinstance(envelope,dict) and envelope.get("type") == live_imagery.REQUEST:
        ledger.update(sender,rid,"generating")
        try:
            if not imagery_live:
                raise live_imagery.ImageryError("imagery_disabled")
            response,attachment = live_imagery.fulfil(envelope,limit,workdir/(sender+"-"+rid))
            live_imagery.verify(envelope,attachment,response,limit)
            log(f"LIVE IMAGERY VALIDATED {rid} {len(attachment)} bytes SHA256 {response['sha256']}")
        except live_imagery.ImageryError as exc:
            attachment = None
            response = live_imagery.error(rid,exc.code)
            log(f"LIVE IMAGERY REJECTED {rid} ({exc.code})")
        except Exception as exc:
            attachment = None
            response = live_imagery.error(rid,"imagery_processing_failed")
            log(f"LIVE IMAGERY ERROR {rid} ({type(exc).__name__})")
    else:
        try:
            request = backend.parse_request(raw,limit)
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError):
            response = error_response(rid,"invalid_request")
        else:
            ledger.update(sender,rid,"generating")
            path = workdir / (sender+"-"+rid) / "forecast.grib2"
            try:
                path.parent.mkdir(mode=0o700)
                started = datetime.now(timezone.utc)
                response = data_backend.fulfil(request,path)
                # Validate at the common boundary, even if an adapter already checked.
                attachment = backend.verify_file(request,response,path,started)
                log(f"FORECAST VALIDATED {rid} {len(attachment)} bytes SHA256 {response['sha256']}")
            except backend.grib.AcquisitionRejected as error:
                response = error_response(rid,error.code)
                log(f"FORECAST REJECTED {rid} ({error.code})")
            except (ValueError,KeyError,TypeError,AttributeError):
                response = error_response(rid,"forecast_unavailable")
                log(f"FORECAST UNAVAILABLE {rid}")
            except Exception as exc:
                # Do not log or transmit credentials, URLs or traceback from backends.
                response = error_response(rid,"provider_error")
                log(f"PROVIDER ERROR {rid} ({type(exc).__name__})")
    ledger.update(sender,rid,"reply_pending",response)
    try:
        result = send(sender,response,attachment)
        if result not in ("delivered","failed","unconfirmed"):
            result = "unconfirmed"
    except Exception as exc:
        log(f"REPLY ERROR {rid} ({type(exc).__name__})")
        result = "unconfirmed"
    ledger.update(sender,rid,result)
    log(f"REPLY {result.upper()} {rid} ({response['type']})")
    return result


def config_text(port):
    return f"""[reticulum]
  enable_transport = No
  share_instance = No

[logging]
  loglevel = 4

[interfaces]
  [[OMCN Local Weather Provider]]
    type = TCPServerInterface
    enabled = Yes
    listen_ip = 127.0.0.1
    listen_port = {port}
"""


def serve(args, data_backend):
    import RNS
    import LXMF

    args.state.mkdir(mode=0o700,parents=True,exist_ok=True)
    state = args.state.resolve(strict=True)
    if state.stat().st_mode & 0o077:
        raise RuntimeError("Provider state directory must be private (chmod 700)")
    with (state/"provider.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        node = state/"rns"
        node.mkdir(mode=0o700,exist_ok=True)
        config = node/"config"
        wanted = config_text(args.port)
        if config.exists() and config.read_text() != wanted:
            raise RuntimeError("Existing RNS config differs; use a new dedicated state directory")
        if not config.exists():
            config.write_text(wanted)
        # No default RNS configuration, no shared production instance.
        rns = RNS.Reticulum(configdir=str(node),loglevel=4)
        key = state/"identity"
        if key.exists():
            identity = RNS.Identity.from_file(str(key))
            if identity is None:
                raise RuntimeError("Stored provider identity could not be loaded")
        else:
            identity = RNS.Identity()
            identity.to_file(str(key))
            key.chmod(0o600)
        router = LXMF.LXMRouter(identity=identity,storagepath=str(state/"lxmf"),autopeer=False)
        source = router.register_delivery_identity(identity,display_name=(capabilities.MARKER+args.service_name if args.service_name else "OMCN Weather Development"))
        allowed = {bytes.fromhex(v) for v in args.allow}
        if source.hash in allowed:
            raise RuntimeError("Provider and client must be different LXMF identities")
        jobs = queue.Queue(maxsize=QUEUE_LIMIT)
        stopped = threading.Event()
        for sig in (signal.SIGINT,signal.SIGTERM):
            signal.signal(sig,lambda *_:stopped.set())

        def on_receive(message):
            if stopped.is_set():
                return
            item = auth_request(message,source.hash,allowed)
            if item is None:
                return
            try:
                jobs.put_nowait(item)
            except queue.Full:
                log("REQUEST QUEUE FULL; request not accepted")

        def send(recipient, response, data):
            target = bytes.fromhex(recipient)
            identity = RNS.Identity.recall(target)
            if identity is None:
                raise RuntimeError("Remote public identity unavailable")
            destination = RNS.Destination(identity,RNS.Destination.OUT,RNS.Destination.SINGLE,
                                          "lxmf","delivery")
            if destination.hash != target:
                raise RuntimeError("Remote destination mismatch")
            fields = {LXMF.FIELD_FILE_ATTACHMENTS:[[response["filename"],data]]} if data is not None else {}
            msg = LXMF.LXMessage(destination,source,content=json.dumps(response),
                                title=("Maritime service capabilities" if response["type"].startswith("maritime.service.")
                                       else "Maritime synthetic imagery response" if response["type"] == imagery.RESPONSE
                                       else "Maritime imagery error" if response["type"] == imagery.ERROR
                                       else "Maritime live imagery response" if response["type"] == live_imagery.RESPONSE
                                       else "Maritime live imagery error" if response["type"] == live_imagery.ERROR
                                       else "Maritime chart response" if response["type"] == chart.RESPONSE
                                       else "Maritime chart error" if response["type"] == chart.ERROR
                                       else "Maritime weather response" if data is not None else "Maritime weather error"),
                                fields=fields,desired_method=LXMF.LXMessage.DIRECT)
            finished = threading.Event()
            outcome = []
            def complete(success):
                outcome.append(success)
                finished.set()
            msg.register_delivery_callback(lambda _msg:complete(True))
            msg.register_failed_callback(lambda _msg:complete(False))
            router.handle_outbound(msg)
            until = time.monotonic()+120
            while not stopped.is_set() and time.monotonic()<until:
                if finished.wait(0.5):
                    return "delivered" if outcome[0] else "failed"
            return "unconfirmed"  # No automatic resubmission; a late receipt is possible.

        router.register_delivery_callback(on_receive)
        files = state/"forecasts"
        files.mkdir(mode=0o700,exist_ok=True)
        ledger = Ledger(state/"requests.sqlite3")
        log(f"WEATHER PROVIDER LXMF ADDRESS: {source.hash.hex()}")
        log(f"LOCAL TCP LISTENER: 127.0.0.1:{args.port}")
        log(f"BACKEND: {args.backend}; allowed destinations: {len(allowed)}")
        if args.imagery_live:
            log("PUBLIC EUMETVIEW IMAGERY ENABLED; publisher-reported time is not independently verified")
        last = float("-inf")
        try:
            while not stopped.is_set():
                if time.monotonic()-last >= 15:
                    router.announce(source.hash)
                    for peer in allowed:
                        if not RNS.Transport.has_path(peer):
                            RNS.Transport.request_path(peer)
                    last = time.monotonic()
                try:
                    item = jobs.get(timeout=0.5)
                except queue.Empty:
                    continue
                handle_job(ledger,data_backend,files,item,args.max_bytes,send,charts=args.charts,imagery_test=args.imagery_test,imagery_live=args.imagery_live)
        finally:
            ledger.close()
            log("PROVIDER STOPPED; unresolved ledger entries require operator review")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state",required=True,type=Path)
    parser.add_argument("--allow",required=True,action="append",help="Allowed client LXMF destination hash")
    parser.add_argument("--port",default=18425,type=int)
    parser.add_argument("--service-name", help="Explicitly advertise a maritime service candidate")
    parser.add_argument("--max-bytes",default=1024*1024,type=int)
    parser.add_argument("--charts",action="store_true",help="Opt in to DWD chart acquisition (system Python with Pillow)")
    parser.add_argument("--imagery-test",action="store_true",help="Opt in to synthetic imagery tests, independently of live imagery")
    parser.add_argument("--imagery-live",action="store_true",help="Opt in to public EUMETView rendered imagery (CC BY 4.0; nominal WMS time only)")
    modes = parser.add_subparsers(dest="backend",required=True)
    local = modes.add_parser("local",help="Local GRIB2 files with response manifest sidecars")
    local.add_argument("--directory",required=True,type=Path)
    sk = modes.add_parser("signalk",help="Optional Signal K dataset export adapter")
    sk.add_argument("--base",default="http://127.0.0.1:3000")
    sk.add_argument("--token-file",required=True,type=Path)
    modes.add_parser("gfs",help="On-demand NOAA GFS regional GRIB2 acquisition")
    modes.add_parser("gfs-wave",help="On-demand NOAA GFS-Wave regional GRIB2 acquisition")
    modes.add_parser("icon-eu",help="On-demand DWD ICON-EU regional GRIB2 acquisition")
    for model in ("arome", "arpege"):
        mf = modes.add_parser(model, help="On-demand Météo-France native GRIB2 acquisition")
        mf.add_argument("--api-key-file", required=True, type=Path)
    multi = modes.add_parser("multi", help="Configured on-demand multi-model weather provider")
    multi.add_argument("--config", required=True, type=Path)
    args = parser.parse_args()
    if args.service_name and (not args.service_name.strip() or len(args.service_name.encode("utf-8")) > 40
                             or not args.service_name.isprintable()):
        parser.error("Service name must be printable and at most 40 UTF-8 bytes")
    args.allow = [v.lower() for v in args.allow]
    if not all(backend.request_id(v) for v in args.allow):
        parser.error("--allow requires a 32-character LXMF destination hash")
    if not 1024<=args.port<=65535 or not 1<=args.max_bytes<=backend.grib.MAX_RESPONSE_BYTES:
        parser.error("Invalid port or maximum file budget")
    os.umask(0o077)
    if args.backend == "local":
        data_backend = backend.LocalBackend(args.directory)
    elif args.backend == "signalk":
        data_backend = backend.SignalKBackend(args.base,args.token_file)
    else:
        if __package__:
            from . import weather_acquisition as acquisition, weather_gfs as gfs
        else:
            import weather_acquisition as acquisition
            import weather_gfs as gfs
        # The provider state lock protects this single-writer cache during jobs.
        args.state.mkdir(mode=0o700,parents=True,exist_ok=True)
        if args.state.stat().st_mode & 0o077:
            parser.error("Provider state directory must be private")
        cache = acquisition.SubsetCache(args.state/"acquisition-cache")
        if args.backend == "multi":
            if __package__:
                from . import weather_multi as multi
            else:
                import weather_multi as multi
            try:
                data_backend = multi.configured_backend(args.config,args.state/"multi-cache")
            except (ValueError,OSError):
                parser.error("Invalid private multi-model configuration or API key file")
        elif args.backend == "gfs":
            data_backend = acquisition.AcquisitionBackend(gfs.GfsSource(),cache)
        elif args.backend == "gfs-wave":
            if __package__:
                from . import weather_wave_gfs as wave
            else:
                import weather_wave_gfs as wave
            data_backend = acquisition.AcquisitionBackend(wave.GfsWaveSource(),cache)
        elif args.backend in ("arome", "arpege"):
            if __package__:
                from . import weather_meteofrance as mf
            else:
                import weather_meteofrance as mf
            try:
                data_backend = acquisition.AcquisitionBackend(
                    mf.MeteoFranceSource(args.backend.upper(), args.api_key_file), cache)
            except ValueError:
                parser.error("Readable owner-only Météo-France API key file required")
        else:
            if __package__:
                from . import weather_icon as icon
            else:
                import weather_icon as icon
            data_backend = icon.SystemIconBackend(cache)
    serve(args,data_backend)


if __name__ == "__main__":
    main()

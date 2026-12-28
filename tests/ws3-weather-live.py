#!/usr/bin/env python3
"""Isolated live weather acceptance test, not a production service daemon.
Ratspeak sends a signed native LXMF request; the provider authenticates it,
and a one-shot host-side worker obtains real Signal K weather. The reply
travels as native LXMF; the receiver exports and verifies standalone GRIB2.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import queue
import signal
import sys
from datetime import datetime, timedelta, timezone
import socket
import subprocess
import threading
import time

NODE_SEND = r"""
const path = require('node:path');
const crypto = require('node:crypto');
const { execFileSync } = require('node:child_process');
const [repo, ctl, profile, identity, provider] = process.argv.slice(1);
const maritime = require(path.join(repo, 'dashboard/static/js/maritime.js'));
const native = require(path.join(repo, 'dashboard/static/js/maritime_lxmf.js'));
const adapter = native.createAdapter({
    invoke: (command, payload) => JSON.parse(execFileSync(
        ctl, ['--data-dir',profile,command,JSON.stringify(payload)],
        {encoding:'utf8',timeout:30000})),
    identityHash: identity,
    providers: [{destination:provider,name:'WS3 Live Weather Provider'}],
    newRequestId: () => crypto.randomBytes(16).toString('hex'),
    deliveryMethod: 'direct',
});
const request = {
    bounds: {south:46,north:46.25,west:-5,east:-4.75},
    parameters:['wind','pressure'],forecastHours:1,stepHours:1,
    resolutionDegrees:0.025,maxBytes:65536,
};
maritime.createClient(adapter).requestWeather(provider,request)
    .then(result => console.log(JSON.stringify(result)))
    .catch(error => { console.error(error.message); process.exitCode = 1; });
"""

def log(message):
    print(message, flush=True)

def require(condition, message):
    if not condition:
        raise RuntimeError(message)

def wait_until(label, action, seconds=100, interval=1):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = action()
        if value:
            return value
        time.sleep(interval)
    raise TimeoutError(label)

EXPECTED_WEATHER = {
    "bounds": {"south": 46, "north": 46.25, "west": -5, "east": -4.75},
    "parameters": ["wind", "pressure"], "forecastHours": 1, "stepHours": 1,
    "resolutionDegrees": .025, "maxBytes": 65536, "format": "grib2",
}


def atomic_json(path, value):
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(value, indent=2) + "\n")
    os.replace(pending, path)


def verify_forecast(service, path, manifest, payload, earliest):
    require(manifest.get("type") == "maritime.weather.response" and manifest.get("version") == 1
            and manifest.get("request_id") == payload["request_id"], "Forecast correlation mismatch")
    w = payload["weather"]
    fields = sorted({f for p in w["parameters"] for f in service.FIELDS[p]})
    box = [w["bounds"][k] for k in ("west", "south", "east", "north")]
    times = [service.utc(t) for t in manifest["forecast_times"]]
    require(times and times[0] >= earliest and times == [
        times[0] + timedelta(hours=i) for i in range(0, w["forecastHours"] + 1, w["stepHours"])],
        "Forecast times do not satisfy request")
    require(manifest["bounds"] == box and manifest["resolutionDegrees"] == w["resolutionDegrees"]
            and manifest["fields"] == [list(f) for f in fields]
            and manifest["message_count"] == len(fields) * len(times), "Forecast metadata mismatch")
    require(service.hash_ok(manifest["source_version"]) and bool(manifest["source_id"]),
            "Missing forecast provenance")
    model_run = service.utc(manifest["run"])
    require(model_run <= datetime.now(timezone.utc) and
            datetime.now(timezone.utc) - model_run <= timedelta(hours=24), "Forecast run not fresh")
    raw = path.read_bytes()
    require(len(raw) == manifest["size"] and 0 < len(raw) <= w["maxBytes"]
            and hashlib.sha256(raw).hexdigest() == manifest["sha256"], "Forecast file integrity mismatch")
    count = service.validate_grib(path, {"fields": fields, "times": times, "box": box,
        "run": manifest["run"], "resolution": w["resolutionDegrees"]})
    require(count == manifest["message_count"], "GRIB2 message count mismatch")
    return raw


def isolated(args, run):
    require({name for _, name in socket.if_nameindex()} == {"lo"},
            "Refusing to run outside the isolated loopback-only network namespace")
    profile, ctl, repo = args.profile, args.ctl, args.repo
    require(profile.name.startswith("ws3-core-") and profile.is_dir(),
            "Use the dedicated WS3 Core test profile")
    sys.path.insert(0, str(repo))
    from services.maritime import weather_signalk as service

    def core(command, payload=None, binary=False):
        argv = [str(ctl), "--data-dir", str(profile), command]
        if payload is not None:
            argv.append(json.dumps(payload, separators=(",", ":")))
        result = subprocess.run(argv, capture_output=True, timeout=30, check=False)
        if result.returncode:
            raise RuntimeError(f"{command}: {result.stderr.decode(errors='replace').strip()}")
        return result.stdout if binary else json.loads(result.stdout)

    def ready():
        try:
            return core("api_startup_progress").get("stage") == "ready"
        except (RuntimeError, ValueError):
            return False
    wait_until("Ratspeak Core is not ready; use the previously initialized WS3 profile",
               ready, seconds=60)
    identity = core("api_identity")
    core_hash = bytes.fromhex(identity["lxmf_destination"])
    require(len(core_hash) == 16 and len(bytes.fromhex(identity["hash"])) == 16,
            "Core has no valid test identity")
    log(f"Ratspeak LXMF destination: {core_hash.hex()}")

    import RNS
    import LXMF

    node = run / "provider"
    node.mkdir(mode=0o700)
    # Choose a currently free port within this isolated namespace.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    (node / "config").write_text(f"""[reticulum]
  enable_transport = No
  share_instance = No

[logging]
  loglevel = 4

[interfaces]
  [[WS3 Live Weather Provider]]
    type = TCPServerInterface
    enabled = Yes
    listen_ip = 127.0.0.1
    listen_port = {port}
""")
    rns = RNS.Reticulum(configdir=str(node), loglevel=4)
    provider_identity = RNS.Identity()
    router = LXMF.LXMRouter(identity=provider_identity,
                           storagepath=str(node / "lxmf"), autopeer=False)
    source = router.register_delivery_identity(provider_identity,
                                               display_name="WS3 Live Weather Provider")
    messages = queue.Queue()
    router.register_delivery_callback(messages.put)
    log(f"Provider LXMF destination: {source.hash.hex()}")

    core("add_tcp_connection", {"args": {
        "name": f"WS3 Live Weather {port}", "host": "127.0.0.1", "port": port,
    }})
    log("Native TCP interface configured for the isolated Core profile")

    def both_discovered():
        router.announce(source.hash)
        if not RNS.Transport.has_path(core_hash):
            RNS.Transport.request_path(core_hash)
            core("trigger_announce")
        heard = core("api_announces")
        return (RNS.Transport.has_path(core_hash) and
                RNS.Identity.recall(core_hash) is not None and
                any(item.get("hash") == source.hash.hex() for item in heard))

    wait_until("Native bidirectional discovery did not complete", both_discovered,
               seconds=100, interval=5)
    log("NATIVE BIDIRECTIONAL DISCOVERY: PASS")

    earliest = datetime.now(timezone.utc)
    result = subprocess.run(["node", "-e", NODE_SEND, str(repo), str(ctl),
                             str(profile), identity["hash"], source.hash.hex()],
                            capture_output=True, timeout=45, check=False)
    require(result.returncode == 0,
            f"Native adapter send failed: {result.stderr.decode(errors='replace')}")
    accepted = json.loads(result.stdout)
    require(accepted["status"] == "queued", "Core did not accept the adapter request")
    log(f"CORE ADAPTER ACCEPTED: {accepted['messageId']}")
    request = messages.get(timeout=120)
    require(request.signature_validated is True, "Provider could not verify request signature")
    require(request.source_hash == core_hash and request.destination_hash == source.hash,
            "Request source or destination did not match")
    payload = json.loads(request.content_as_string())
    require(payload["type"] == "maritime.weather.request" and payload["version"] == 1
            and payload["request_id"] == accepted["requestId"],
            "Unexpected request envelope")
    require(payload["weather"] == EXPECTED_WEATHER, "Weather request content changed")
    log("PROVIDER REQUEST SIGNATURE, IDENTITY AND CONTENT: PASS")
    # Private test harness handoff, not a transport protocol. The Signal K
    # credentials and network access stay in the host-side acquisition worker.
    atomic_json(run / "request.json", payload)
    wait_until("Live acquisition did not complete", lambda: (run / "response.json").exists(),
               seconds=1100)
    manifest = json.loads((run / "response.json").read_text())
    require(manifest["filename"] == "forecast.grib2", "Unexpected local forecast filename")
    data = verify_forecast(service, run / "forecast.grib2", manifest, payload, earliest)
    digest = manifest["sha256"]
    log(f"LIVE SIGNAL K EXPORT VALIDATED: {len(data)} bytes; SHA256: {digest}")

    remote_identity = RNS.Identity.recall(core_hash)
    require(remote_identity is not None, "Sender public identity was not recalled")
    destination = RNS.Destination(remote_identity, RNS.Destination.OUT,
                                  RNS.Destination.SINGLE, "lxmf", "delivery")
    require(destination.hash == core_hash, "Recalled identity destination mismatch")
    response = LXMF.LXMessage(destination, source, content=json.dumps(manifest),
                              title="Maritime weather response",
                              fields={LXMF.FIELD_FILE_ATTACHMENTS: [[manifest["filename"], data]]},
                              desired_method=LXMF.LXMessage.DIRECT)
    finished = threading.Event()
    outcome = []
    def completion(success):
        outcome.append(success)
        finished.set()
    response.register_delivery_callback(lambda _message: completion(True))
    response.register_failed_callback(lambda _message: completion(False))
    router.handle_outbound(response)
    log("Native LXMF attachment response submitted")

    def find_response():
        rows = core("api_conversation", {"destHash": source.hash.hex()})
        for row in rows:
            if row.get("direction") != "inbound" or row.get("source") != source.hash.hex():
                continue
            try:
                body = json.loads(row.get("content", ""))
            except (TypeError, ValueError):
                continue
            if body == manifest and row.get("destination") == core_hash.hex():
                files = row.get("attachments") or []
                if len(files) == 1 and files[0].get("stored_name") and not files[0].get("unavailable"):
                    return row, files[0]
        if finished.is_set() and not outcome[0]:
            raise RuntimeError("Provider LXMF response delivery failed")
        return None

    row, attachment = wait_until("Core did not receive correlated attachment", find_response,
                                  seconds=150, interval=2)
    require(finished.wait(30) and outcome[0], "Provider did not obtain delivery confirmation")
    stored_name = attachment["stored_name"]
    metadata = core("api_file_metadata", {"storedName": stored_name})
    require(metadata["size"] == len(data), "Stored attachment size mismatch")
    chunk_size = int(metadata["chunk_bytes"])
    require(chunk_size > 0, "Invalid native chunk size")
    received = bytearray()
    for offset in range(0, len(data), chunk_size):
        length = min(chunk_size, len(data) - offset)
        chunk = core("api_file_read_chunk", {"storedName": stored_name,
                                            "offset": offset, "length": length}, binary=True)
        require(len(chunk) == length, "Native attachment chunk size mismatch")
        received.extend(chunk)
    require(hashlib.sha256(received).hexdigest() == digest and received == data,
            "Received GRIB2 bytes differ from source")
    output = run / "received-forecast.grib2"
    with output.open("xb") as file:
        file.write(received)
    verify_forecast(service, output, manifest, payload, earliest)
    log("RECEIVED STANDALONE GRIB2 VALIDATION: PASS")

    report = {
        "core_destination": core_hash.hex(), "provider_destination": source.hash.hex(),
        "request_id": accepted["requestId"], "core_message_id": accepted["messageId"],
        "response_message_id": row["id"], "provider_request_signature_validated": True,
        "provider_response_delivery_confirmed": True, "grib2_byte_integrity": True, "decoded_weather_matches_request": True,
        "core_response_signature_evidence": "not exposed by API; not verified by this test",
        "forecast": manifest, "file_bytes": len(data), "sha256": digest,
        "received_file": str(output), "result": "PASS (isolated live request and file transport)",
    }
    (run / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    log(json.dumps(report, indent=2))
    log(f"Report: {run / 'report.json'}")
    log("WS3 LIVE WEATHER END-TO-END: PASS")

def core_process(args, run):
    # The profile is dedicated to WS3 and has already completed first-run setup.
    require({name for _, name in socket.if_nameindex()} == {"lo"}, "Network isolation is absent")
    with (run / "core.log").open("wb") as stream:
        process = subprocess.Popen([str(args.ctl.with_name("ratspeakd")), "--data-dir", str(args.profile)],
                                   stdout=stream, stderr=subprocess.STDOUT)
        try:
            isolated(args, run)
        finally:
            if process.poll() is None:
                try:
                    subprocess.run([str(args.ctl), "--data-dir", str(args.profile), "stop"],
                                   timeout=30, check=False, capture_output=True)
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def host(args):
    require(args.profile.name.startswith("ws3-core-") and args.profile.is_dir(),
            "Use the previously initialized dedicated WS3 Core profile")
    require(args.token_file and args.token_file.is_file(), "Missing local Signal K token")
    require(args.ctl.is_file() and args.ctl.with_name("ratspeakd").is_file(), "Missing Core binaries")
    # Do not stop or interfere with an existing application, even a test profile.
    status = subprocess.run([str(args.ctl), "--data-dir", str(args.profile), "host_info"],
                            capture_output=True, timeout=10)
    require(status.returncode != 0, "Dedicated Core test profile is already running; stop it first")
    sys.path.insert(0, str(args.repo))
    from services.maritime import weather_signalk as service
    catalogue = service.Catalogue("http://127.0.0.1:3000", args.token_file.read_text().strip())
    run = args.profile / f"weather-live-{time.time_ns()}"
    run.mkdir(mode=0o700)
    log(f"Test directory: {run}")
    # No Signal K token path crosses into the isolated worker.
    child = subprocess.Popen(["unshare", "--map-root-user", "--net", "--",
        "sh", "-c", 'ip link set lo up && exec "$@"', "ws3",
        sys.executable, str(Path(__file__).resolve()), "--profile", str(args.profile),
        "--ctl", str(args.ctl), "--repo", str(args.repo), "--isolated-run", str(run)],
        start_new_session=True)
    try:
        def request_ready():
            if child.poll() is not None:
                raise RuntimeError(f"Isolated test exited before weather request: {child.returncode}")
            return (run / "request.json").exists()
        wait_until("No authenticated weather request", request_ready, seconds=260)
        payload = json.loads((run / "request.json").read_text())
        require(payload.get("weather") == EXPECTED_WEATHER, "Unexpected test weather request")
        manifest = service.fulfil_auto(catalogue, payload, run / "forecast.grib2")
        atomic_json(run / "response.json", manifest)
        require(child.wait(timeout=240) == 0, "Isolated weather acceptance test failed")
    finally:
        if child.poll() is None:
            os.killpg(child.pid, signal.SIGTERM)
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(child.pid, signal.SIGKILL)
                child.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True, type=Path)
    parser.add_argument("--ctl", required=True, type=Path)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--token-file", type=Path)
    parser.add_argument("--isolated-run", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    args.profile, args.ctl, args.repo = (p.resolve() for p in (args.profile, args.ctl, args.repo))
    if args.isolated_run:
        core_process(args, args.isolated_run.resolve())
    else:
        host(args)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Isolated Ratspeak -> native LXMF -> Ratspeak attachment interoperability.
The GRIB2 fixture is for byte transport only, not a forecast matching the query.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import queue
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
    providers: [{destination:provider,name:'WS3 Fixture Provider'}],
    newRequestId: () => crypto.randomBytes(16).toString('hex'),
    deliveryMethod: 'direct',
});
const request = {
    bounds: {south:30,north:40,west:-15,east:-5},
    parameters:['wind','pressure'],forecastHours:72,stepHours:6,
    resolutionDegrees:0.5,maxBytes:131072,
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

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True, type=Path)
    parser.add_argument("--ctl", required=True, type=Path)
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--fixture", required=True, type=Path)
    args = parser.parse_args()
    require({name for _, name in socket.if_nameindex()} == {"lo"},
            "Refusing to run outside the isolated loopback-only network namespace")
    profile, ctl, repo, fixture = (p.resolve() for p in
                                    (args.profile, args.ctl, args.repo, args.fixture))
    require(profile.name.startswith("ws3-core-") and profile.is_dir(),
            "Use the dedicated WS3 Core test profile")
    require(fixture.is_file(), "Missing existing GRIB2 fixture")
    data = fixture.read_bytes()
    require(len(data) <= 131072 and data[:4] == b"GRIB" and data[7] == 2
            and data[-4:] == b"7777", "Expected a bounded GRIB2 fixture")
    digest = hashlib.sha256(data).hexdigest()
    log(f"Fixture: {len(data)} bytes; SHA256: {digest}")

    def core(command, payload=None, binary=False):
        argv = [str(ctl), "--data-dir", str(profile), command]
        if payload is not None:
            argv.append(json.dumps(payload, separators=(",", ":")))
        result = subprocess.run(argv, capture_output=True, timeout=30, check=False)
        if result.returncode:
            raise RuntimeError(f"{command}: {result.stderr.decode(errors='replace').strip()}")
        return result.stdout if binary else json.loads(result.stdout)

    state = core("api_startup_progress")
    require(state.get("stage") == "ready", "Ratspeak Core is not ready")
    identity = core("api_identity")
    core_hash = bytes.fromhex(identity["lxmf_destination"])
    require(len(core_hash) == 16 and len(bytes.fromhex(identity["hash"])) == 16,
            "Core has no valid test identity")
    log(f"Ratspeak LXMF destination: {core_hash.hex()}")

    import RNS
    import LXMF

    run = profile / f"interop-{time.time_ns()}"
    run.mkdir(mode=0o700)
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
  [[WS3 Fixture Provider]]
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
                                               display_name="WS3 Fixture Provider")
    messages = queue.Queue()
    router.register_delivery_callback(messages.put)
    log(f"Provider LXMF destination: {source.hash.hex()}")

    core("add_tcp_connection", {"args": {
        "name": f"WS3 Fixture {port}", "host": "127.0.0.1", "port": port,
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
    expected_weather = {
        "bounds": {"south": 30, "north": 40, "west": -15, "east": -5},
        "parameters": ["wind", "pressure"], "forecastHours": 72, "stepHours": 6,
        "resolutionDegrees": 0.5, "maxBytes": 131072, "format": "grib2",
    }
    require(payload["weather"] == expected_weather, "Weather request content changed")
    require(len(data) <= payload["weather"]["maxBytes"], "Fixture exceeds request budget")
    log("PROVIDER REQUEST SIGNATURE, IDENTITY AND CONTENT: PASS")

    remote_identity = RNS.Identity.recall(core_hash)
    require(remote_identity is not None, "Sender public identity was not recalled")
    destination = RNS.Destination(remote_identity, RNS.Destination.OUT,
                                  RNS.Destination.SINGLE, "lxmf", "delivery")
    require(destination.hash == core_hash, "Recalled identity destination mismatch")
    manifest = {
        "type": "maritime.weather.response", "version": 1,
        "request_id": accepted["requestId"], "fixture_only": True,
        "filename": "ws3-fixture.grib2", "size": len(data), "sha256": digest,
    }
    response = LXMF.LXMessage(destination, source, content=json.dumps(manifest),
                              title="WS3 fixture response (not a forecast)",
                              fields={LXMF.FIELD_FILE_ATTACHMENTS: [["ws3-fixture.grib2", data]]},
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
    output = run / "received-fixture.grib2"
    output.write_bytes(received)

    report = {
        "core_destination": core_hash.hex(), "provider_destination": source.hash.hex(),
        "request_id": accepted["requestId"], "core_message_id": accepted["messageId"],
        "response_message_id": row["id"], "provider_request_signature_validated": True,
        "provider_response_delivery_confirmed": True, "fixture_byte_integrity": True,
        "core_response_signature_evidence": "not exposed by API; not verified by this test",
        "fixture_only": True, "file_bytes": len(data), "sha256": digest,
        "received_file": str(output), "result": "PASS (transport only)",
    }
    (run / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    log(json.dumps(report, indent=2))
    log(f"Report: {run / 'report.json'}")
    log("WS3 LIVE WEATHER FIXTURE TRANSPORT: PASS")

if __name__ == "__main__":
    main()

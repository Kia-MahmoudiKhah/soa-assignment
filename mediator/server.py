import datetime
import json
import os
import sys
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST = os.environ.get("MEDIATOR_HOST", "127.0.0.1")
PORT = int(os.environ.get("MEDIATOR_PORT", "8088"))
LOG_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "logs",
    "mediator.log",
)

# Defaults match the local service ports; environment variables allow overrides.
ROUTES = {
    "/mediate/catalog": {
        "name": "catalog",
        "url": os.environ.get("CATALOG_URL", "http://127.0.0.1:8091"),
        "tool": "lookup_item",
        "required": ("item",),
    },
    "/mediate/policy": {
        "name": "policy",
        "url": os.environ.get("POLICY_URL", "http://127.0.0.1:8092"),
        "tool": "check_policy",
        "required": ("action", "risk"),
    },
}


def write_log(entry: dict) -> None:
    os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
    with open(LOG_PATH, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def forward_json(target_url: str, payload: dict, correlation_id: str) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        target_url,
        data=data,
        headers={
            "Content-Type": "application/json",
            "X-Correlation-Id": correlation_id,
        },
        method="POST",
    )
    try:
        response = urllib.request.urlopen(req, timeout=5)
    except urllib.error.HTTPError as exc:
        response = exc
    with response:
        body = response.read().decode("utf-8")
        try:
            parsed = json.loads(body) if body else {}
        except json.JSONDecodeError:
            parsed = {"error": "INVALID_DOWNSTREAM_JSON", "body": body}
        return response.status, parsed


def _normalize_payload(route_name: str, payload: dict) -> dict:
    normalized = dict(payload)
    if route_name == "catalog" and normalized.get("item") in (None, ""):
        if normalized.get("item_id") not in (None, ""):
            normalized["item"] = normalized["item_id"]
    return normalized


def _build_downstream_arguments(route_name: str, required: tuple[str, ...], payload: dict) -> dict:
    args = {key: payload[key] for key in required}
    if route_name == "catalog":
        args["item_id"] = payload["item"]
    elif route_name == "policy" and payload.get("item") not in (None, ""):
        args["item"] = payload["item"]
    return args


class SynapseLiteHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send_json(self, status_code: int, payload: dict, correlation_id: str) -> None:
        raw = json.dumps(payload, indent=2).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("X-Correlation-Id", correlation_id)
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        cid = self.headers.get("X-Correlation-Id") or str(uuid.uuid4())
        if self.path == "/health":
            self._send_json(200, {"status": "ok", "service": "synapse-lite-mediator"}, cid)
            return
        self._send_json(404, {"fault": "NOT_FOUND", "path": self.path}, cid)

    def do_POST(self) -> None:
        cid = self.headers.get("X-Correlation-Id") or str(uuid.uuid4())
        ts = datetime.datetime.now(datetime.timezone.utc).isoformat()
        route = ROUTES.get(self.path)
        if route is None:
            fault = {"fault": "UNKNOWN_ROUTE", "path": self.path, "correlation_id": cid}
            write_log({"ts": ts, "cid": cid, "path": self.path, "status": 404, "fault": fault})
            self._send_json(404, fault, cid)
            return

        length = int(self.headers.get("Content-Length", "0"))
        raw_body = self.rfile.read(length) if length > 0 else b"{}"
        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            fault = {"fault": "INVALID_JSON", "detail": str(exc), "correlation_id": cid}
            write_log({"ts": ts, "cid": cid, "route": route["name"], "status": 400, "fault": fault})
            self._send_json(400, fault, cid)
            return

        if not isinstance(payload, dict):
            payload = {}
        payload = _normalize_payload(route["name"], payload)

        missing = [key for key in route["required"] if payload.get(key) in (None, "")]
        if missing:
            fault = {
                "fault": "SCHEMA_VALIDATION_FAILED",
                "detail": "Missing required field(s): " + ", ".join(missing),
                "correlation_id": cid,
            }
            write_log({"ts": ts, "cid": cid, "route": route["name"], "status": 400, "fault": fault})
            self._send_json(400, fault, cid)
            return

        enriched = {
            "correlation_id": cid,
            "route": route["name"],
            "mediated_at": ts,
            "payload": payload,
        }
        downstream_request = {
            "tool": route["tool"],
            "arguments": _build_downstream_arguments(route["name"], route["required"], payload),
        }

        try:
            upstream_status, upstream_data = forward_json(
                route["url"] + "/tools/call", downstream_request, cid
            )
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            fault = {
                "fault": "DOWNSTREAM_UNAVAILABLE",
                "route": route["name"],
                "target_url": route["url"],
                "detail": str(exc),
                "correlation_id": cid,
            }
            write_log({"ts": ts, "cid": cid, "route": route["name"], "status": 502, "fault": fault})
            self._send_json(502, fault, cid)
            return

        result = {
            "status": "mediated",
            "upstream_status": upstream_status,
            "response": upstream_data,
            "envelope": enriched,
        }
        write_log({
            "ts": ts,
            "cid": cid,
            "route": route["name"],
            "status": upstream_status,
            "mode": "forwarded",
            "upstream": route["url"],
        })
        self._send_json(upstream_status, result, cid)

    def log_message(self, format: str, *args) -> None:
        sys.stdout.write(f"[mediator] {self.address_string()} - " + format % args + "\n")
        sys.stdout.flush()


def main() -> None:
    server = ThreadingHTTPServer((HOST, PORT), SynapseLiteHandler)
    print(f"Synapse-lite mediator listening on http://{HOST}:{PORT}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down mediator.", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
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

ROUTES = {
    "/mediate/catalog": ("catalog", os.environ.get("CATALOG_URL")),
    "/mediate/policy": ("policy", os.environ.get("POLICY_URL")),
}


def write_log(entry: dict) -> None:
    os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
    line = json.dumps(entry, ensure_ascii=False)
    with open(LOG_PATH, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")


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
    with urllib.request.urlopen(req, timeout=5) as resp:
        body = resp.read().decode("utf-8")
        return resp.status, json.loads(body) if body else {}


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

        if self.path not in ROUTES:
            fault = {"fault": "UNKNOWN_ROUTE", "path": self.path, "correlation_id": cid}
            write_log({"ts": ts, "cid": cid, "path": self.path, "status": 404, "fault": fault})
            self._send_json(404, fault, cid)
            return

        route_name, target_url = ROUTES[self.path]
        content_length = int(self.headers.get("Content-Length", "0"))
        raw_body = self.rfile.read(content_length) if content_length > 0 else b""

        try:
            payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            fault = {"fault": "INVALID_JSON", "detail": str(exc), "correlation_id": cid}
            write_log({"ts": ts, "cid": cid, "route": route_name, "status": 400, "fault": fault})
            self._send_json(400, fault, cid)
            return

        if not isinstance(payload, dict) or not payload.get("action"):
            fault = {
                "fault": "SCHEMA_VALIDATION_FAILED",
                "detail": "Payload must be a JSON object with a non-empty 'action' field.",
                "correlation_id": cid,
            }
            write_log({"ts": ts, "cid": cid, "route": route_name, "status": 400, "fault": fault})
            self._send_json(400, fault, cid)
            return

        enriched = {
            "correlation_id": cid,
            "route": route_name,
            "mediated_at": ts,
            "payload": payload,
        }

        if target_url:
            try:
                upstream_status, upstream_data = forward_json(target_url, enriched, cid)
                result = {"status": "mediated", "upstream_status": upstream_status, "response": upstream_data}
                write_log({"ts": ts, "cid": cid, "route": route_name, "status": 200, "upstream": target_url})
                self._send_json(200, result, cid)
                return
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                fault = {
                    "fault": "DOWNSTREAM_UNAVAILABLE",
                    "route": route_name,
                    "target_url": target_url,
                    "detail": str(exc),
                    "correlation_id": cid,
                }
                write_log({"ts": ts, "cid": cid, "route": route_name, "status": 502, "fault": fault})
                self._send_json(502, fault, cid)
                return

        write_log({"ts": ts, "cid": cid, "route": route_name, "status": 200, "mode": "local-enrich"})
        self._send_json(200, {"status": "mediated", "envelope": enriched}, cid)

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
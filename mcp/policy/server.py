import datetime
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST = os.environ.get("POLICY_HOST", "127.0.0.1")
PORT = int(os.environ.get("POLICY_PORT", "8092"))
LOG_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "logs",
    "mcp-policy.log",
)

AUDIT_EVENTS = []

TOOLS = [
    {"name": "check_policy", "description": "Evaluate risk/compliance for an action and item."},
    {"name": "audit_summary", "description": "Return count and recent policy decisions."},
]


def write_log(entry: dict) -> None:
    os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
    with open(LOG_PATH, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


class PolicyMCPHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send_json(self, status_code: int, payload: dict) -> None:
        raw = json.dumps(payload, indent=2).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        if self.path == "/health":
            self._send_json(200, {"status": "ok", "server": "mcp-policy", "tools": len(TOOLS)})
            return
        self._send_json(404, {"error": "NOT_FOUND", "path": self.path})

    def do_POST(self) -> None:
        ts = datetime.datetime.now(datetime.timezone.utc).isoformat()
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            self._send_json(400, {"error": "INVALID_JSON", "detail": str(exc)})
            return

        if self.path == "/tools/list":
            self._send_json(200, {"server": "mcp-policy", "tools": TOOLS})
            return

        if self.path == "/tools/call":
            tool = body.get("tool") or body.get("name")
            args = body.get("arguments") or {}
            if tool == "audit_summary":
                self._send_json(200, {"tool": tool, "result": {"total": len(AUDIT_EVENTS), "recent": AUDIT_EVENTS[-5:]}})
                return
            if tool == "check_policy":
                action = str(args.get("action", "")).lower()
                risk = str(args.get("risk", "low")).lower()
                allowed = risk in ("low", "medium") and action not in ("delete", "drop", "purge")
                decision = {
                    "ts": ts,
                    "action": action,
                    "risk": risk,
                    "allowed": allowed,
                    "reason": "approved_by_policy" if allowed else "blocked_by_risk_or_action_policy",
                }
                AUDIT_EVENTS.append(decision)
                write_log(decision)
                self._send_json(200, {"tool": tool, "result": decision})
                return
            self._send_json(400, {"error": "UNKNOWN_TOOL", "tool": tool})
            return

        self._send_json(404, {"error": "NOT_FOUND", "path": self.path})

    def log_message(self, format: str, *args) -> None:
        sys.stdout.write(f"[mcp-policy] {self.address_string()} - " + format % args + "\n")
        sys.stdout.flush()


def main() -> None:
    server = ThreadingHTTPServer((HOST, PORT), PolicyMCPHandler)
    print(f"MCP Policy server listening on http://{HOST}:{PORT}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down MCP Policy server.", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
import datetime
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

HOST = os.environ.get("POLICY_HOST", "127.0.0.1")
PORT = int(os.environ.get("POLICY_PORT", "8092"))
SERVER_NAME = "mcp-policy"
SERVER_VERSION = "1.0.0"
PROTOCOL_VERSION = "2025-11-25"
ALLOWED_RISKS = {"low", "medium", "high"}
BLOCKED_ACTIONS = {"delete", "drop", "purge"}
ALLOWED_ORIGINS = {
    "",
    "http://127.0.0.1",
    "https://127.0.0.1",
    "http://localhost",
    "https://localhost",
}
LOG_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "logs",
    "mcp-policy.log",
)

AUDIT_EVENTS = []

TOOLS = [
    {
        "name": "check_policy",
        "description": "Evaluate risk/compliance for an action and risk level (optional item ID recorded for audit).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "description": "Proposed operation (e.g., lookup, delete)."},
                "risk": {"type": "string", "description": "Risk level: low, medium, or high."},
                "item": {"type": "string", "description": "Optional catalog item ID for audit context."},
            },
            "required": ["action", "risk"],
        },
    },
    {
        "name": "audit_summary",
        "description": "Return count and recent policy decisions.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def write_log(entry: dict) -> None:
    os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def _origin_allowed(origin: str | None) -> bool:
    if not origin:
        return True
    parsed = urlparse(origin)
    base = f"{parsed.scheme}://{parsed.hostname}" if parsed.scheme and parsed.hostname else origin
    return (
        origin in ALLOWED_ORIGINS
        or base in ALLOWED_ORIGINS
        or parsed.hostname in {"127.0.0.1", "localhost"}
    )


def execute_tool(tool: str | None, args: dict, ts: str) -> tuple[int, dict]:
    if not isinstance(args, dict):
        args = {}
    if tool == "check_policy":
        raw_action = args.get("action")
        raw_risk = args.get("risk")
        action = raw_action.strip().lower() if isinstance(raw_action, str) else ""
        risk = raw_risk.strip().lower() if isinstance(raw_risk, str) else ""
        item = args.get("item")

        if not action or risk not in ALLOWED_RISKS:
            event = {
                "ts": ts,
                "action": action or None,
                "risk": risk or None,
                "item": item,
                "allowed": False,
                "reason": "invalid_or_missing_policy_inputs",
            }
            AUDIT_EVENTS.append(event)
            write_log(event)
            return 400, {"error": "invalid_or_missing_policy_inputs", "decision": event}

        allowed = risk in ("low", "medium") and action not in BLOCKED_ACTIONS
        event = {
            "ts": ts,
            "action": action,
            "risk": risk,
            "item": item,
            "allowed": allowed,
            "reason": "approved_by_policy" if allowed else "blocked_by_risk_or_action_policy",
        }
        AUDIT_EVENTS.append(event)
        write_log(event)
        return 200, event

    if tool == "audit_summary":
        return 200, {"count": len(AUDIT_EVENTS), "recent": AUDIT_EVENTS[-10:]}

    return 404, {"error": f"Unknown tool: {tool}"}


def handle_jsonrpc(body: dict, ts: str) -> tuple[int, dict | None]:
    req_id = body.get("id")
    method = body.get("method")
    params = body.get("params") or {}

    if method == "initialize":
        return 200, {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        }
    if method == "notifications/initialized":
        return 202, None
    if method == "tools/list":
        return 200, {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        status, payload = execute_tool(name, args, ts)
        return 200, {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": json.dumps(payload)}],
                "structuredContent": payload,
                "isError": status >= 400,
            },
        }
    return 200, {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


class PolicyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send_json(
        self,
        status_code: int,
        payload: dict | None,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        raw = b"" if payload is None else json.dumps(payload).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("MCP-Protocol-Version", PROTOCOL_VERSION)
        self.send_header("Content-Length", str(len(raw)))
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        if raw:
            self.wfile.write(raw)

    def do_GET(self) -> None:
        if self.path == "/mcp":
            if not _origin_allowed(self.headers.get("Origin")):
                self._send_json(403, {"error": "forbidden_origin"})
                return
            self._send_json(405, {"error": "method_not_allowed"}, {"Allow": "POST"})
            return
        if self.path == "/health":
            self._send_json(200, {"status": "ok", "service": SERVER_NAME})
            return
        if self.path == "/tools/list":
            self._send_json(200, {"tools": TOOLS})
            return
        self._send_json(404, {"error": "not_found"})

    def do_POST(self) -> None:
        if self.path == "/mcp" and not _origin_allowed(self.headers.get("Origin")):
            self._send_json(403, {"error": "forbidden_origin"})
            return

        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            self._send_json(400, {"error": "invalid_json"})
            return

        ts = datetime.datetime.now(datetime.timezone.utc).isoformat()
        if self.path == "/mcp":
            status, resp = handle_jsonrpc(body, ts)
            self._send_json(status, resp)
            return
        if self.path == "/tools/call":
            status, payload = execute_tool(body.get("tool"), body.get("arguments") or {}, ts)
            self._send_json(status, payload)
            return
        self._send_json(404, {"error": "not_found"})

    def log_message(self, format: str, *args) -> None:
        return


def main() -> None:
    server = ThreadingHTTPServer((HOST, PORT), PolicyHandler)
    print(f"[{SERVER_NAME}] listening on http://{HOST}:{PORT}", file=sys.stderr, flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
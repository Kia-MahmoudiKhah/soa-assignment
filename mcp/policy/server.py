import datetime
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST = os.environ.get("POLICY_HOST", "127.0.0.1")
PORT = int(os.environ.get("POLICY_PORT", "8092"))
SERVER_NAME = "mcp-policy"
SERVER_VERSION = "1.0.0"
PROTOCOL_VERSION = "2025-11-25"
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
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
]


def write_log(entry: dict) -> None:
    os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
    with open(LOG_PATH, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def execute_tool(tool: str | None, args: dict, ts: str) -> tuple[int, dict]:
    if tool == "audit_summary":
        return 200, {"tool": tool, "result": {"total": len(AUDIT_EVENTS), "recent": AUDIT_EVENTS[-5:]}}
    if tool == "check_policy":
        action = str(args.get("action", "")).lower()
        risk = str(args.get("risk", "low")).lower()
        item = str(args.get("item", "")).upper() or None
        allowed = risk in ("low", "medium") and action not in ("delete", "drop", "purge")
        decision = {
            "ts": ts,
            "action": action,
            "risk": risk,
            "item": item,
            "allowed": allowed,
            "reason": "approved_by_policy" if allowed else "blocked_by_risk_or_action_policy",
        }
        AUDIT_EVENTS.append(decision)
        write_log(decision)
        return 200, {"tool": tool, "result": decision}
    return 400, {"error": "UNKNOWN_TOOL", "tool": tool}


def handle_jsonrpc(body: dict, ts: str) -> tuple[int, dict | None]:
    req_id = body.get("id")
    if body.get("jsonrpc") != "2.0" or not isinstance(body.get("method"), str):
        return 400, {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32600, "message": "Invalid Request"}}

    method = body["method"]
    params = body.get("params") or {}

    if method == "notifications/initialized":
        return 202, None

    if method == "initialize":
        return 200, {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        }

    if method == "tools/list":
        return 200, {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}

    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            return 400, {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "Invalid params"}}
        status, payload = execute_tool(name, args, ts)
        if status == 400 and payload.get("error") == "UNKNOWN_TOOL":
            return 200, {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": f"Unknown tool: {name}"}}
        return 200, {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": json.dumps(payload)}],
                "isError": status >= 400,
            },
        }

    return 200, {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}


class PolicyMCPHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send_json(self, status_code: int, payload: dict | None) -> None:
        if payload is None:
            self.send_response(status_code)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        raw = json.dumps(payload, indent=2).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        if self.path == "/health":
            self._send_json(
                200,
                {"status": "ok", "server": SERVER_NAME, "tools": len(TOOLS), "mcp_endpoint": "/mcp"},
            )
            return
        self._send_json(404, {"error": "NOT_FOUND", "path": self.path})

    def do_POST(self) -> None:
        ts = datetime.datetime.now(datetime.timezone.utc).isoformat()
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            if self.path == "/mcp":
                self._send_json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}})
                return
            self._send_json(400, {"error": "INVALID_JSON", "detail": str(exc)})
            return

        if self.path == "/mcp":
            status, resp = handle_jsonrpc(body, ts)
            self._send_json(status, resp)
            return

        if self.path == "/tools/list":
            self._send_json(200, {"server": SERVER_NAME, "tools": TOOLS})
            return

        if self.path == "/tools/call":
            tool = body.get("tool") or body.get("name")
            args = body.get("arguments") or {}
            status, payload = execute_tool(tool, args, ts)
            self._send_json(status, payload)
            return

        self._send_json(404, {"error": "NOT_FOUND", "path": self.path})

    def log_message(self, format: str, *args) -> None:
        sys.stdout.write(f"[mcp-policy] {self.address_string()} - " + format % args + "\n")
        sys.stdout.flush()


def main() -> None:
    server = ThreadingHTTPServer((HOST, PORT), PolicyMCPHandler)
    print(f"MCP Policy server listening on http://{HOST}:{PORT} (JSON-RPC at /mcp)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down MCP Policy server.", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
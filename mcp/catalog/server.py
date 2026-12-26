import datetime
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST = os.environ.get("CATALOG_HOST", "127.0.0.1")
PORT = int(os.environ.get("CATALOG_PORT", "8091"))
SERVER_NAME = "mcp-catalog"
SERVER_VERSION = "1.0.0"
PROTOCOL_VERSION = "2025-11-25"
LOG_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "logs",
    "mcp-catalog.log",
)

CATALOG = {
    "ESB-01": {"name": "Apache Synapse ESB Reference", "tier": "standard", "available": True},
    "MI-470": {"name": "WSO2 Micro Integrator CLI 4.7.0", "tier": "standard", "available": True},
    "SYN-LITE": {"name": "Custom Synapse-Lite Mediator", "tier": "internal", "available": True},
}

TOOLS = [
    {
        "name": "list_items",
        "description": "List available SOA/IT catalog entries.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "lookup_item",
        "description": "Look up a catalog item by 'item' ID.",
        "inputSchema": {
            "type": "object",
            "properties": {"item": {"type": "string", "description": "Catalog item ID (e.g., MI-470, ESB-01)."}},
            "required": ["item"],
        },
    },
]


def write_log(entry: dict) -> None:
    os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
    with open(LOG_PATH, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def execute_tool(tool: str | None, args: dict, ts: str) -> tuple[int, dict]:
    if tool == "list_items":
        write_log({"ts": ts, "tool": tool, "status": "ok"})
        return 200, {"tool": tool, "result": {"items": CATALOG}}
    if tool == "lookup_item":
        item_id = str(args.get("item", "")).upper()
        if item_id in CATALOG:
            result = {"item_id": item_id, "record": CATALOG[item_id]}
            write_log({"ts": ts, "tool": tool, "item_id": item_id, "status": "ok"})
            return 200, {"tool": tool, "result": result}
        write_log({"ts": ts, "tool": tool, "item_id": item_id, "status": "not_found"})
        return 404, {"error": "ITEM_NOT_FOUND", "item_id": item_id}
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


class CatalogMCPHandler(BaseHTTPRequestHandler):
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

        # Legacy REST endpoints kept for backwards compatibility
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
        sys.stdout.write(f"[mcp-catalog] {self.address_string()} - " + format % args + "\n")
        sys.stdout.flush()


def main() -> None:
    server = ThreadingHTTPServer((HOST, PORT), CatalogMCPHandler)
    print(f"MCP Catalog server listening on http://{HOST}:{PORT} (JSON-RPC at /mcp)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down MCP Catalog server.", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
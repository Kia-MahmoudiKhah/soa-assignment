import datetime
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST = os.environ.get("CATALOG_HOST", "127.0.0.1")
PORT = int(os.environ.get("CATALOG_PORT", "8091"))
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
    {"name": "list_items", "description": "List available SOA/IT catalog entries."},
    {"name": "lookup_item", "description": "Look up a catalog item by 'item' ID."},
]


def write_log(entry: dict) -> None:
    os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
    with open(LOG_PATH, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


class CatalogMCPHandler(BaseHTTPRequestHandler):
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
            self._send_json(200, {"status": "ok", "server": "mcp-catalog", "tools": len(TOOLS)})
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
            self._send_json(200, {"server": "mcp-catalog", "tools": TOOLS})
            return

        if self.path == "/tools/call":
            tool = body.get("tool") or body.get("name")
            args = body.get("arguments") or {}
            if tool == "list_items":
                write_log({"ts": ts, "tool": tool, "status": "ok"})
                self._send_json(200, {"tool": tool, "result": {"items": CATALOG}})
                return
            if tool == "lookup_item":
                item_id = str(args.get("item", "")).upper()
                if item_id in CATALOG:
                    result = {"item_id": item_id, "record": CATALOG[item_id]}
                    write_log({"ts": ts, "tool": tool, "item_id": item_id, "status": "ok"})
                    self._send_json(200, {"tool": tool, "result": result})
                    return
                write_log({"ts": ts, "tool": tool, "item_id": item_id, "status": "not_found"})
                self._send_json(404, {"error": "ITEM_NOT_FOUND", "item_id": item_id})
                return
            self._send_json(400, {"error": "UNKNOWN_TOOL", "tool": tool})
            return

        self._send_json(404, {"error": "NOT_FOUND", "path": self.path})

    def log_message(self, format: str, *args) -> None:
        sys.stdout.write(f"[mcp-catalog] {self.address_string()} - " + format % args + "\n")
        sys.stdout.flush()


def main() -> None:
    server = ThreadingHTTPServer((HOST, PORT), CatalogMCPHandler)
    print(f"MCP Catalog server listening on http://{HOST}:{PORT}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down MCP Catalog server.", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
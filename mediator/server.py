from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

HOST = os.environ.get("MEDIATOR_HOST", "127.0.0.1")
PORT = int(os.environ.get("MEDIATOR_PORT", "8088"))
CATALOG_BASE_URL = os.environ.get("CATALOG_URL", "http://127.0.0.1:8091")
POLICY_BASE_URL = os.environ.get("POLICY_URL", "http://127.0.0.1:8092")
MCP_PROTOCOL_VERSION = "2025-11-25"

ALLOWED_CATALOG_TOOLS = {"lookup_item", "list_items"}

ROUTES: dict[str, dict[str, str]] = {
    "/mediate/catalog": {
        "url": CATALOG_BASE_URL,
        "default_tool": "lookup_item",
        "service": "catalog",
    },
    "/mediate/policy": {
        "url": POLICY_BASE_URL,
        "default_tool": "check_policy",
        "service": "policy",
    },
}

LOG_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs")
LOG_FILE = os.path.join(LOG_DIR, "mediator.log")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def append_log(record: dict[str, Any]) -> None:
    os.makedirs(LOG_DIR, exist_ok=True)
    with open(LOG_FILE, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def _extract_mcp_tool_payload(rpc_body: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    if "error" in rpc_body and rpc_body["error"] is not None:
        return False, {"mcp_error": rpc_body["error"]}

    result = rpc_body.get("result")
    if not isinstance(result, dict):
        return False, {"fault": "INVALID_MCP_RESULT", "raw": rpc_body}

    is_error = bool(result.get("isError", False))

    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        return not is_error, structured

    content = result.get("content")
    if isinstance(content, list):
        for entry in content:
            if isinstance(entry, dict) and entry.get("type") == "text":
                text = entry.get("text", "")
                if isinstance(text, str):
                    try:
                        parsed = json.loads(text)
                        if isinstance(parsed, dict):
                            return not is_error, parsed
                        return not is_error, {"data": parsed}
                    except json.JSONDecodeError:
                        return not is_error, {"text": text}

    return not is_error, result


def forward_mcp_tool_call(
    base_url: str,
    tool_name: str,
    arguments: dict[str, Any],
    correlation_id: str,
    timeout: float = 15.0,
) -> tuple[int, dict[str, Any]]:
    mcp_url = base_url.rstrip("/") + "/mcp"
    rpc_request = {
        "jsonrpc": "2.0",
        "id": correlation_id,
        "method": "tools/call",
        "params": {
            "name": tool_name,
            "arguments": arguments,
        },
    }
    raw_body = json.dumps(rpc_request).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": MCP_PROTOCOL_VERSION,
        "X-Correlation-Id": correlation_id,
    }

    req = Request(mcp_url, data=raw_body, headers=headers, method="POST")
    try:
        with urlopen(req, timeout=timeout) as resp:
            status_code = resp.getcode()
            raw_text = resp.read().decode("utf-8", errors="replace")
    except HTTPError as exc:
        err_text = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        try:
            err_json = json.loads(err_text) if err_text else {"detail": exc.reason}
        except json.JSONDecodeError:
            err_json = {"detail": err_text or exc.reason}
        return exc.code, {
            "ok": False,
            "transport": "mcp-jsonrpc",
            "endpoint": mcp_url,
            "tool": tool_name,
            "error": err_json,
        }
    except URLError as exc:
        return 502, {
            "ok": False,
            "transport": "mcp-jsonrpc",
            "endpoint": mcp_url,
            "tool": tool_name,
            "fault": "UPSTREAM_UNREACHABLE",
            "detail": str(exc.reason),
        }

    # Support both plain JSON and SSE "data: {...}" frames from Streamable HTTP.
    data_lines = [
        line[5:].strip()
        for line in raw_text.splitlines()
        if line.startswith("data:")
    ]
    json_payload = data_lines[-1] if data_lines else raw_text

    try:
        rpc_response = json.loads(json_payload)
    except json.JSONDecodeError as exc:
        return 502, {
            "ok": False,
            "transport": "mcp-jsonrpc",
            "endpoint": mcp_url,
            "tool": tool_name,
            "fault": "INVALID_UPSTREAM_JSON",
            "detail": str(exc),
            "raw": raw_text[:500],
        }

    ok, unwrapped = _extract_mcp_tool_payload(rpc_response)
    if not ok and status_code == 200:
        status_code = 502

    return status_code, {
        "ok": ok,
        "transport": "mcp-jsonrpc",
        "protocol_version": MCP_PROTOCOL_VERSION,
        "endpoint": mcp_url,
        "tool": tool_name,
        "result": unwrapped,
        "jsonrpc_id": rpc_response.get("id"),
    }


def _normalize_catalog_payload(payload: dict[str, Any], default_tool: str) -> tuple[str, dict[str, Any]]:
    raw_tool = payload.get("tool") or payload.get("tool_name") or default_tool
    tool_name = str(raw_tool).strip()

    args = payload.get("arguments")
    if not isinstance(args, dict):
        args = {k: v for k, v in payload.items() if k not in {"tool", "tool_name", "arguments"}}

    if tool_name == "lookup_item":
        item_id = args.get("item_id") or args.get("item")
        if item_id is not None:
            args = {**args, "item_id": str(item_id)}
    return tool_name, args


def _normalize_policy_payload(payload: dict[str, Any], default_tool: str) -> tuple[str, dict[str, Any]]:
    raw_tool = payload.get("tool") or payload.get("tool_name") or default_tool
    tool_name = str(raw_tool).strip()

    args = payload.get("arguments")
    if not isinstance(args, dict):
        args = {k: v for k, v in payload.items() if k not in {"tool", "tool_name", "arguments"}}

    if "item_id" not in args and "item" in args:
        args = {**args, "item_id": args["item"]}
    return tool_name, args


class MediatorHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, status_code: int, payload: dict[str, Any], correlation_id: str) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Correlation-Id", correlation_id)
        self.send_header("MCP-Protocol-Version", MCP_PROTOCOL_VERSION)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        cid = self.headers.get("X-Correlation-Id") or str(uuid.uuid4())
        if self.path == "/health":
            self._send_json(
                200,
                {
                    "status": "ok",
                    "service": "mediator",
                    "transport": "mcp-jsonrpc",
                    "protocol_version": MCP_PROTOCOL_VERSION,
                    "routes": sorted(ROUTES.keys()),
                },
                cid,
            )
            return
        self._send_json(
            404,
            {"fault": "UNKNOWN_ROUTE", "path": self.path, "correlation_id": cid},
            cid,
        )

    def do_POST(self) -> None:
        cid = self.headers.get("X-Correlation-Id") or str(uuid.uuid4())
        route = ROUTES.get(self.path)
        if route is None:
            fault = {"fault": "UNKNOWN_ROUTE", "path": self.path, "correlation_id": cid}
            append_log({"ts": utc_now_iso(), "correlation_id": cid, "path": self.path, "status": 404, **fault})
            self._send_json(404, fault, cid)
            return

        content_length = int(self.headers.get("Content-Length", "0"))
        raw_body = self.rfile.read(content_length) if content_length > 0 else b"{}"
        try:
            payload = json.loads(raw_body.decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("Request body must be a JSON object.")
        except Exception as exc:
            fault = {"fault": "INVALID_JSON", "detail": str(exc), "correlation_id": cid}
            append_log({"ts": utc_now_iso(), "correlation_id": cid, "path": self.path, "status": 400, **fault})
            self._send_json(400, fault, cid)
            return

        if route["service"] == "catalog":
            tool_name, args = _normalize_catalog_payload(payload, route["default_tool"])
            if tool_name not in ALLOWED_CATALOG_TOOLS:
                fault = {
                    "fault": "UNSUPPORTED_CATALOG_TOOL",
                    "tool": tool_name,
                    "allowed": sorted(ALLOWED_CATALOG_TOOLS),
                    "correlation_id": cid,
                }
                append_log({"ts": utc_now_iso(), "correlation_id": cid, "path": self.path, "status": 400, **fault})
                self._send_json(400, fault, cid)
                return
            if tool_name == "lookup_item" and not args.get("item_id"):
                fault = {"fault": "MISSING_ITEM_ID", "correlation_id": cid}
                append_log({"ts": utc_now_iso(), "correlation_id": cid, "path": self.path, "status": 400, **fault})
                self._send_json(400, fault, cid)
                return
        else:
            tool_name, args = _normalize_policy_payload(payload, route["default_tool"])

        upstream_status, upstream_data = forward_mcp_tool_call(
            base_url=route["url"],
            tool_name=tool_name,
            arguments=args,
            correlation_id=cid,
        )

        response_envelope = {
            "correlation_id": cid,
            "route": self.path,
            "transport": "mcp-jsonrpc",
            "protocol_version": MCP_PROTOCOL_VERSION,
            "tool": tool_name,
            "upstream_status": upstream_status,
            "response": upstream_data,
        }

        append_log(
            {
                "ts": utc_now_iso(),
                "correlation_id": cid,
                "path": self.path,
                "service": route["service"],
                "tool": tool_name,
                "upstream_status": upstream_status,
                "ok": bool(upstream_data.get("ok", False)),
            }
        )
        self._send_json(upstream_status, response_envelope, cid)


def main() -> None:
    server = ThreadingHTTPServer((HOST, PORT), MediatorHandler)
    print(f"Mediator listening on http://{HOST}:{PORT} (MCP {MCP_PROTOCOL_VERSION} /mcp forwarding)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
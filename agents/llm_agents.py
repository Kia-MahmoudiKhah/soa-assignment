import argparse
import datetime
import json
import os
import urllib.error
import urllib.request
import uuid

PROTOCOL_VERSION = "2025-11-25"
MEDIATOR_BASE = os.environ.get("MEDIATOR_URL", "http://127.0.0.1:8088")
CATALOG_MCP = os.environ.get("CATALOG_MCP_URL", "http://127.0.0.1:8091/mcp")
POLICY_MCP = os.environ.get("POLICY_MCP_URL", "http://127.0.0.1:8092/mcp")

LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "http://127.0.0.1:11434/v1").rstrip("/")
LLM_API_KEY = os.environ.get("LLM_API_KEY", "")
LLM_MODEL = os.environ.get("LLM_MODEL", "qwen2.5:7b")

ALLOWED_CATALOG_TOOLS = {"list_items", "lookup_item"}
LOG_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "logs",
    "agent-llm-scenario.jsonl",
)


class LiveLLMError(RuntimeError):
    """Raised when a live LLM call fails in non-mock mode."""


def post_json(
    url: str,
    payload: dict | None,
    headers: dict[str, str] | None = None,
    timeout: int = 30,
) -> tuple[int, dict]:
    req_headers = {"Content-Type": "application/json"}
    if headers:
        req_headers.update(headers)
    data = b"" if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=req_headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            body = json.loads(raw) if raw.strip() else {}
        except Exception:
            body = {"raw": raw}
        return exc.code, body


def mcp_initialize_session(endpoint: str, origin: str = "http://127.0.0.1") -> str:
    headers = {
        "Accept": "application/json, text/event-stream",
        "Origin": origin,
    }
    init_payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"roots": {"listChanged": False}},
            "clientInfo": {"name": "soa-two-agent-orchestrator", "version": "1.1.0"},
        },
    }
    status, init_resp = post_json(endpoint, init_payload, headers=headers)
    if status != 200 or "result" not in init_resp:
        raise RuntimeError(f"MCP initialize failed at {endpoint}: HTTP {status} {init_resp}")

    negotiated = str(init_resp["result"].get("protocolVersion", PROTOCOL_VERSION))
    notif_headers = {
        "Accept": "application/json, text/event-stream",
        "Origin": origin,
        "MCP-Protocol-Version": negotiated,
    }
    post_json(
        endpoint,
        {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
        headers=notif_headers,
    )
    return negotiated


def mcp_call(
    endpoint: str,
    method: str,
    params: dict | None = None,
    req_id: int = 2,
    protocol_version: str = PROTOCOL_VERSION,
    origin: str = "http://127.0.0.1",
) -> dict:
    headers = {
        "Accept": "application/json, text/event-stream",
        "Origin": origin,
        "MCP-Protocol-Version": protocol_version,
    }
    payload = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}}
    status, body = post_json(endpoint, payload, headers=headers)
    if status >= 400:
        return {"error": {"code": status, "message": f"HTTP {status}", "data": body}}
    return body


def call_llm(
    system_prompt: str,
    user_prompt: str,
    mock_response: dict,
    use_mock: bool,
    strict_live: bool = True,
) -> dict:
    if use_mock:
        return {"mode": "mock-llm", "content": mock_response}

    url = f"{LLM_BASE_URL}/chat/completions"
    headers = {"Content-Type": "application/json"}
    if LLM_API_KEY:
        headers["Authorization"] = f"Bearer {LLM_API_KEY}"

    payload = {
        "model": LLM_MODEL,
        "temperature": 0.1,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    try:
        status, body = post_json(url, payload, headers=headers, timeout=60)
        if status >= 400:
            raise LiveLLMError(f"LLM HTTP {status}: {body}")
        text = body["choices"][0]["message"]["content"].strip()
        if text.startswith("```"):
            lines = [ln for ln in text.splitlines() if not ln.strip().startswith("```")]
            text = "\n".join(lines).strip()
        parsed = json.loads(text)
        return {"mode": f"live-llm:{LLM_MODEL}", "content": parsed}
    except Exception as exc:
        if strict_live:
            raise LiveLLMError(f"Live LLM verification failed: {exc}") from exc
        return {
            "mode": "llm-error-fallback",
            "error": str(exc),
            "content": mock_response,
        }


def append_trace(record: dict) -> None:
    os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")


def _extract_mediated_result(body: dict) -> tuple[int, dict]:
    if not isinstance(body, dict):
        return 500, {}
    upstream_status = body.get("upstream_status")
    response = body.get("response")
    if isinstance(response, dict):
        inner = response.get("result", response)
        if isinstance(inner, dict):
            return int(upstream_status or 200), inner
    result = body.get("result", body)
    return int(upstream_status or 200), result if isinstance(result, dict) else {}


def run_multi_agent_task(task: dict, use_mock: bool, strict_live: bool = True) -> dict:
    cid = str(uuid.uuid4())
    ts = datetime.datetime.now(datetime.timezone.utc).isoformat()
    headers = {"X-Correlation-Id": cid}

    # Initialize MCP sessions once per task for both servers.
    cat_version = mcp_initialize_session(CATALOG_MCP)
    pol_version = mcp_initialize_session(POLICY_MCP)

    # Agent A (Catalog Agent): plan tool usage, then execute via mediator (single path).
    agent_a_plan = call_llm(
        system_prompt=(
            "You are Agent A (Catalog Agent). Choose a catalog tool from "
            "['list_items', 'lookup_item'] and return strict JSON: "
            '{"tool":"lookup_item","arguments":{"item_id":"..."},"note":"..."}'
        ),
        user_prompt=json.dumps(task),
        mock_response={
            "tool": "lookup_item",
            "arguments": {"item_id": task["item"]},
            "note": "Look up item before policy handoff.",
        },
        use_mock=use_mock,
        strict_live=strict_live,
    )

    planned_tool = str(agent_a_plan["content"].get("tool", "lookup_item"))
    tool_name = planned_tool if planned_tool in ALLOWED_CATALOG_TOOLS else "lookup_item"
    planned_args = agent_a_plan["content"].get("arguments") or {}
    item_id = str(planned_args.get("item_id") or planned_args.get("item") or task["item"])

    med_cat_status, med_cat_body = post_json(
        f"{MEDIATOR_BASE}/mediate/catalog",
        {
            "item": item_id,
            "item_id": item_id,
            "tool": tool_name,
            "arguments": {"item_id": item_id, "item": item_id},
        },
        headers=headers,
    )
    cat_upstream_status, catalog_payload = _extract_mediated_result(med_cat_body)
    catalog_ok = (
        med_cat_status == 200
        and cat_upstream_status == 200
        and "error" not in catalog_payload
        and "fault" not in catalog_payload
        and ("record" in catalog_payload or "item_id" in catalog_payload or "items" in catalog_payload)
    )

    # Explicit A2A handoff from Agent A to Agent B.
    a2a_message = {
        "from": "agent-a-catalog",
        "to": "agent-b-policy",
        "correlation_id": cid,
        "task_id": task["id"],
        "item": item_id,
        "catalog_record": med_cat_body,
        "proposed_action": task["action"],
        "risk": task["risk"],
    }

    # Agent B (Policy Agent): evaluate via mediator (single path), then explain verdict.
    med_pol_status, med_pol_body = post_json(
        f"{MEDIATOR_BASE}/mediate/policy",
        {
            "action": task["action"],
            "risk": task["risk"],
            "item": item_id,
            "tool": "check_policy",
            "arguments": {
                "action": task["action"],
                "risk": task["risk"],
                "item": item_id,
            },
        },
        headers=headers,
    )
    pol_upstream_status, policy_result = _extract_mediated_result(med_pol_body)
    policy_allowed = (
        med_pol_status == 200
        and pol_upstream_status == 200
        and "error" not in policy_result
        and "fault" not in policy_result
        and bool(policy_result.get("allowed") is True)
    )
    expected_decision = "APPROVED" if (catalog_ok and policy_allowed) else "REJECTED"

    agent_b_verdict = call_llm(
        system_prompt=(
            "You are Agent B (Policy Agent). Explain the deterministic policy result "
            'without overriding it. Return strict JSON: {"decision":"APPROVED|REJECTED","rationale":"..."}'
        ),
        user_prompt=json.dumps({"a2a_message": a2a_message, "policy_result": policy_result}),
        mock_response={
            "decision": expected_decision,
            "rationale": (
                f"Catalog OK={catalog_ok}, policy allowed={policy_allowed} "
                f"for action={task['action']}, risk={task['risk']}."
            ),
        },
        use_mock=use_mock,
        strict_live=strict_live,
    )

    agent_b_decision = str(agent_b_verdict["content"].get("decision", "")).upper()
    # Deterministic fail-closed gate: LLM cannot override failed catalog or denied policy.
    final_decision = (
        "APPROVED"
        if (catalog_ok and policy_allowed and agent_b_decision == "APPROVED")
        else "REJECTED"
    )

    record = {
        "ts": ts,
        "correlation_id": cid,
        "task": task,
        "orchestration_model": "sequential-logical-agents-single-process",
        "invocation_path": "mediator-only",
        "mcp_protocol_versions": {"catalog": cat_version, "policy": pol_version},
        "mediator_statuses": {
            "catalog": med_cat_status,
            "catalog_upstream": cat_upstream_status,
            "policy": med_pol_status,
            "policy_upstream": pol_upstream_status,
        },
        "agent_a_plan": agent_a_plan,
        "a2a_message": a2a_message,
        "policy_result": med_pol_body,
        "agent_b_verdict": agent_b_verdict,
        "final_decision": final_decision,
        "execution_performed": False,
    }
    append_trace(record)
    return record


def main() -> None:
    parser = argparse.ArgumentParser(description="Two-agent LLM + MCP SOA runner.")
    parser.add_argument("--mock-llm", action="store_true", help="Use deterministic mock LLM responses.")
    parser.add_argument(
        "--allow-fallback",
        action="store_true",
        help="Allow fallback to mock response if a live LLM call fails (not recommended for verification).",
    )
    args = parser.parse_args()

    strict_live = not args.allow_fallback
    tasks = [
        {"id": "T-01", "action": "lookup", "item": "MI-470", "risk": "low"},
        {"id": "T-02", "action": "delete", "item": "ESB-01", "risk": "high"},
    ]
    results = [run_multi_agent_task(t, use_mock=args.mock_llm, strict_live=strict_live) for t in tasks]
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
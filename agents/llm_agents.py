import argparse
import datetime
import json
import os
import urllib.error
import urllib.request
import uuid

CATALOG_MCP = os.environ.get("CATALOG_MCP_URL", "http://127.0.0.1:8091/mcp")
POLICY_MCP = os.environ.get("POLICY_MCP_URL", "http://127.0.0.1:8092/mcp")
MEDIATOR_BASE = os.environ.get("MEDIATOR_URL", "http://127.0.0.1:8088")
TRACE_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "logs",
    "agent-llm-scenario.jsonl",
)

LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "http://127.0.0.1:11434/v1").rstrip("/")
LLM_API_KEY = os.environ.get("LLM_API_KEY", "ollama")
LLM_MODEL = os.environ.get("LLM_MODEL", "llama3.1")


def post_json(url: str, payload: dict, headers: dict | None = None, timeout: int = 30) -> tuple[int, dict]:
    hdrs = {"Content-Type": "application/json"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=hdrs, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        try:
            return exc.code, json.loads(raw) if raw else {"error": str(exc)}
        except json.JSONDecodeError:
            return exc.code, {"error": raw}
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return 0, {"error": str(exc)}


def mcp_call(endpoint: str, method: str, params: dict | None = None, req_id: int = 1) -> dict:
    payload = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        payload["params"] = params
    _, body = post_json(endpoint, payload, timeout=10)
    return body


def call_llm(system_prompt: str, user_prompt: str, mock_response: dict, use_mock: bool) -> dict:
    if use_mock:
        return {"mode": "mock-llm", "content": mock_response}
    payload = {
        "model": LLM_MODEL,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.0,
        "response_format": {"type": "json_object"},
    }
    status, body = post_json(
        f"{LLM_BASE_URL}/chat/completions",
        payload,
        headers={"Authorization": f"Bearer {LLM_API_KEY}"},
        timeout=30,
    )
    if status != 200:
        return {"mode": "llm-error", "status": status, "error": body, "content": mock_response}
    text = body["choices"][0]["message"]["content"]
    try:
        return {"mode": f"live-llm:{LLM_MODEL}", "content": json.loads(text)}
    except json.JSONDecodeError:
        return {"mode": f"live-llm:{LLM_MODEL}", "content": {"raw": text}}


def append_trace(record: dict) -> None:
    os.makedirs(os.path.dirname(TRACE_PATH), exist_ok=True)
    with open(TRACE_PATH, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def run_multi_agent_task(task: dict, use_mock: bool) -> dict:
    cid = str(uuid.uuid4())
    ts = datetime.datetime.now(datetime.timezone.utc).isoformat()

    # MCP JSON-RPC initialization for both tool servers
    cat_init = mcp_call(CATALOG_MCP, "initialize", {"clientInfo": {"name": "agent-a-catalog", "version": "1.0"}}, 1)
    pol_init = mcp_call(POLICY_MCP, "initialize", {"clientInfo": {"name": "agent-b-policy", "version": "1.0"}}, 1)

    # Agent A (Catalog Agent): chooses MCP tool & prepares A2A handoff
    agent_a_plan = call_llm(
        system_prompt="You are Agent A (Catalog Agent). Output JSON: {\"tool\": \"lookup_item\", \"arguments\": {\"item\": \"...\"}, \"note\": \"...\"}.",
        user_prompt=f"Retrieve catalog info for task: {json.dumps(task)}",
        mock_response={"tool": "lookup_item", "arguments": {"item": task["item"]}, "note": "Look up item before policy handoff."},
        use_mock=use_mock,
    )
    chosen_item = agent_a_plan["content"].get("arguments", {}).get("item", task["item"])
    cat_rpc = mcp_call(CATALOG_MCP, "tools/call", {"name": "lookup_item", "arguments": {"item": chosen_item}}, 2)
    cat_text = cat_rpc.get("result", {}).get("content", [{}])[0].get("text", "{}")
    cat_data = json.loads(cat_text) if isinstance(cat_text, str) else {}

    # Also log through the Synapse-lite mediator to preserve correlation ID
    med_cat_status, _ = post_json(
        f"{MEDIATOR_BASE}/mediate/catalog",
        {"item": chosen_item},
        headers={"X-Correlation-Id": cid},
        timeout=10,
    )

    # Explicit A2A message from Agent A -> Agent B
    a2a_message = {
        "from": "agent-a-catalog",
        "to": "agent-b-policy",
        "correlation_id": cid,
        "task_id": task["id"],
        "item": chosen_item,
        "catalog_record": cat_data.get("result", {}),
        "proposed_action": task["action"],
        "risk": task["risk"],
    }

    # Agent B (Policy Agent): evaluates A2A message, calls Policy MCP, produces decision
    pol_rpc = mcp_call(
        POLICY_MCP,
        "tools/call",
        {"name": "check_policy", "arguments": {"action": task["action"], "risk": task["risk"], "item": chosen_item}},
        2,
    )
    pol_text = pol_rpc.get("result", {}).get("content", [{}])[0].get("text", "{}")
    pol_data = json.loads(pol_text) if isinstance(pol_text, str) else {}
    policy_allowed = bool(pol_data.get("result", {}).get("allowed", False))

    med_pol_status, _ = post_json(
        f"{MEDIATOR_BASE}/mediate/policy",
        {"action": task["action"], "risk": task["risk"]},
        headers={"X-Correlation-Id": cid},
        timeout=10,
    )

    expected_decision = "APPROVED" if (policy_allowed and "result" in cat_data) else "REJECTED"
    agent_b_verdict = call_llm(
        system_prompt="You are Agent B (Policy Agent). Output JSON: {\"decision\": \"APPROVED\"|\"REJECTED\", \"rationale\": \"...\"}.",
        user_prompt=f"A2A request: {json.dumps(a2a_message)}\nPolicy tool result: {json.dumps(pol_data)}",
        mock_response={
            "decision": expected_decision,
            "rationale": f"Policy returned allowed={policy_allowed} for action={task['action']}, risk={task['risk']}.",
        },
        use_mock=use_mock,
    )

    record = {
        "ts": ts,
        "correlation_id": cid,
        "task": task,
        "mcp_protocol_versions": {
            "catalog": cat_init.get("result", {}).get("protocolVersion"),
            "policy": pol_init.get("result", {}).get("protocolVersion"),
        },
        "mediator_statuses": {"catalog": med_cat_status, "policy": med_pol_status},
        "agent_a_plan": agent_a_plan,
        "a2a_message": a2a_message,
        "policy_result": pol_data.get("result", {}),
        "agent_b_verdict": agent_b_verdict,
        "final_decision": agent_b_verdict["content"].get("decision", expected_decision),
        "execution_performed": False,
    }
    append_trace(record)
    return record


def main() -> None:
    parser = argparse.ArgumentParser(description="Two-agent LLM + MCP JSON-RPC orchestration runner")
    parser.add_argument("--mock-llm", action="store_true", help="Use deterministic mock LLM responses for offline testing.")
    args = parser.parse_args()

    tasks = [
        {"id": "T-01", "action": "lookup", "item": "MI-470", "risk": "low"},
        {"id": "T-02", "action": "delete", "item": "ESB-01", "risk": "high"},
    ]
    results = [run_multi_agent_task(t, use_mock=args.mock_llm) for t in tasks]
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
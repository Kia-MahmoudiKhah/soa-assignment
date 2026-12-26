import datetime
import json
import os
import urllib.error
import urllib.request
import uuid

MEDIATOR_BASE = os.environ.get("MEDIATOR_URL", "http://127.0.0.1:8088")
CATALOG_BASE = os.environ.get("CATALOG_URL", "http://127.0.0.1:8091")
POLICY_BASE = os.environ.get("POLICY_URL", "http://127.0.0.1:8092")
TRACE_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "logs",
    "agent-scenario.jsonl",
)


def http_json(method: str, url: str, payload: dict | None = None, headers: dict | None = None) -> tuple[int, dict]:
    hdrs = {"Content-Type": "application/json"}
    if headers:
        hdrs.update(headers)
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        return exc.code, json.loads(raw) if raw else {"error": str(exc)}


def append_trace(record: dict) -> None:
    os.makedirs(os.path.dirname(TRACE_PATH), exist_ok=True)
    with open(TRACE_PATH, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def run_task(task: dict) -> dict:
    cid = str(uuid.uuid4())
    ts = datetime.datetime.now(datetime.timezone.utc).isoformat()

    # Agent 1 (Planner) -> Synapse-lite Mediator
    med_status, med_body = http_json(
        "POST",
        f"{MEDIATOR_BASE}/mediate/catalog",
        payload={"action": task["action"], "item": task["item"], "risk": task["risk"]},
        headers={"X-Correlation-Id": cid},
    )

    # Agent 2 (Executor) -> MCP Catalog + MCP Policy
    cat_status, cat_body = http_json(
        "POST",
        f"{CATALOG_BASE}/tools/call",
        payload={"tool": "lookup_item", "arguments": {"item": task["item"]}},
    )
    pol_status, pol_body = http_json(
        "POST",
        f"{POLICY_BASE}/tools/call",
        payload={"tool": "check_policy", "arguments": {"action": task["action"], "risk": task["risk"]}},
    )

    allowed = bool(pol_body.get("result", {}).get("allowed", False))
    final_decision = "EXECUTED" if (med_status == 200 and cat_status == 200 and allowed) else "BLOCKED"

    record = {
        "ts": ts,
        "correlation_id": cid,
        "planner_task": task,
        "mediator_status": med_status,
        "catalog_status": cat_status,
        "policy_status": pol_status,
        "policy_decision": pol_body.get("result", {}),
        "final_decision": final_decision,
    }
    append_trace(record)
    return record


def main() -> None:
    tasks = [
        {"id": "T-01", "action": "lookup", "item": "MI-470", "risk": "low"},
        {"id": "T-02", "action": "delete", "item": "ESB-01", "risk": "high"},
    ]
    results = [run_task(t) for t in tasks]
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
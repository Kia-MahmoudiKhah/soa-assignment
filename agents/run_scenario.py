import datetime
import json
import os
import urllib.error
import urllib.request
import uuid

MEDIATOR_BASE = os.environ.get("MEDIATOR_URL", "http://127.0.0.1:8088")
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
        try:
            return exc.code, json.loads(raw) if raw else {"error": str(exc)}
        except json.JSONDecodeError:
            return exc.code, {"error": raw}
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return 0, {"error": str(exc)}


def append_trace(record: dict) -> None:
    os.makedirs(os.path.dirname(TRACE_PATH), exist_ok=True)
    with open(TRACE_PATH, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def downstream_body(mediator_body: dict) -> dict:
    response = mediator_body.get("response", {})
    return response if isinstance(response, dict) else {}


def run_task(task: dict) -> dict:
    cid = str(uuid.uuid4())
    ts = datetime.datetime.now(datetime.timezone.utc).isoformat()
    headers = {"X-Correlation-Id": cid}

    # All service requests go through the mediator so the correlation ID is preserved.
    cat_status, cat_mediator_body = http_json(
        "POST",
        f"{MEDIATOR_BASE}/mediate/catalog",
        payload={"item": task["item"]},
        headers=headers,
    )
    pol_status, pol_mediator_body = http_json(
        "POST",
        f"{MEDIATOR_BASE}/mediate/policy",
        payload={"action": task["action"], "risk": task["risk"], "item": task["item"]},
        headers=headers,
    )

    cat_body = downstream_body(cat_mediator_body)
    pol_body = downstream_body(pol_mediator_body)

    catalog_result = cat_body.get("result", cat_body) if isinstance(cat_body, dict) else {}
    if not isinstance(catalog_result, dict):
        catalog_result = {}

    raw_policy = pol_body.get("result", pol_body) if isinstance(pol_body, dict) else {}
    policy_decision = raw_policy if isinstance(raw_policy, dict) else {}

    catalog_ok = (
        cat_status == 200
        and "error" not in catalog_result
        and "fault" not in catalog_result
        and ("record" in catalog_result or "item_id" in catalog_result or "items" in catalog_result)
    )
    policy_allowed = bool(policy_decision.get("allowed", False))

    if cat_status == 0 or pol_status == 0 or cat_status >= 500 or pol_status >= 500:
        final_decision = "ERROR"
    elif catalog_ok and pol_status == 200 and policy_allowed:
        # This demo evaluates and approves a request; it does not perform mutations.
        final_decision = "APPROVED"
    else:
        final_decision = "REJECTED"

    record = {
        "ts": ts,
        "correlation_id": cid,
        "planner_task": task,
        "catalog_status": cat_status,
        "catalog_result": catalog_result,
        "policy_status": pol_status,
        "policy_decision": policy_decision,
        "final_decision": final_decision,
        "execution_performed": False,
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
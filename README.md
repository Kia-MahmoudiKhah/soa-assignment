# SOA / IT Fundamentals Assignment — Synapse-Lite Mediator & Tool-Server Demo

University of Tehran — SOA/ESB assignment demonstrating a lightweight HTTP mediator, catalog and policy tool services, correlation IDs, and a deterministic two-scenario orchestration client.

## Architecture & Ports

| Component | Source file | Address | Responsibility |
| :--- | :--- | :--- | :--- |
| Synapse-lite Mediator | `mediator/server.py` | `127.0.0.1:8088` | Validates routes, adds/preserves correlation IDs, forwards requests, and logs JSONL traces |
| Catalog tool service | `mcp/catalog/server.py` | `127.0.0.1:8091` | Provides `list_items` and `lookup_item` tools |
| Policy tool service | `mcp/policy/server.py` | `127.0.0.1:8092` | Provides `check_policy` and `audit_summary` tools |
| Scenario runner | `agents/run_scenario.py` | HTTP client | Sends both catalog and policy requests through the mediator and records decisions |

The catalog and policy services expose a lightweight, MCP-inspired HTTP tools interface (`/tools/list` and `/tools/call`). They are custom HTTP services, not implementations of the standard MCP JSON-RPC protocol.

## Requirements

- Python 3.10 or later (the scenario runner uses modern type annotations).
- No third-party Python packages are required.

## Run on Windows (Command Prompt)

Open **three separate Command Prompt windows**. In each window, change to the repository directory and start one service.

**Terminal 1 — mediator**

```cmd
cd /d "D:\University\Information Technology\soa-assignment"
python mediator\server.py
```

**Terminal 2 — catalog**

```cmd
cd /d "D:\University\Information Technology\soa-assignment"
python mcp\catalog\server.py
```

**Terminal 3 — policy**

```cmd
cd /d "D:\University\Information Technology\soa-assignment"
python mcp\policy\server.py
```

Keep all three windows open. In a **fourth** Command Prompt window, run the scenario client:

```cmd
cd /d "D:\University\Information Technology\soa-assignment"
python agents\run_scenario.py
```

## Expected Scenario Results

| Scenario | Request | Expected result |
| :--- | :--- | :--- |
| T-01 | Lookup MI-470, low risk | `APPROVED` |
| T-02 | Delete ESB-01, high risk | `REJECTED` |

The runner writes each result to `logs/agent-scenario.jsonl`. Each record includes a correlation ID and the catalog/policy responses.

**Important:** This is a policy-evaluation demonstration. It does not execute delete operations or otherwise mutate catalog resources; `execution_performed` is therefore `false`.

## Health Checks

With the services running, open these URLs in a browser or use `curl`:

- Mediator: `http://127.0.0.1:8088/health`
- Catalog: `http://127.0.0.1:8091/health`
- Policy: `http://127.0.0.1:8092/health`

The catalog and policy tool endpoints accept POST requests at `/tools/list` and `/tools/call`.

# SOA / IT Fundamentals Assignment — Synapse-Lite Mediator & Tool-Server Demo

University of Tehran — SOA/ESB assignment demonstrating a lightweight HTTP mediator, catalog and policy tool services, correlation IDs, and a deterministic two-scenario orchestration client.

## Architecture & Ports

| Component | Source file | Address | Responsibility |
| :--- | :--- | :--- | :--- |
| Synapse-lite Mediator | `mediator/server.py` | `127.0.0.1:8088` | Validates routes, adds/preserves correlation IDs, forwards requests, and logs JSONL traces |
| Catalog tool service | `mcp/catalog/server.py` | `127.0.0.1:8091` | Provides `list_items` and `lookup_item` tools |
| Policy tool service | `mcp/policy/server.py` | `127.0.0.1:8092` | Provides `check_policy` and `audit_summary` tools |
| Scenario runner | `agents/run_scenario.py` | HTTP client | Sends both catalog and policy requests through the mediator and records decisions |
| Two-agent orchestrator | `agents/llm_agents.py` | HTTP/LLM client | Runs sequential Agent A (catalog) -> Agent B (policy) flow with deterministic gate (`--mock-llm` or live OpenAI-compatible endpoint) |

The catalog and policy services expose an MCP `2025-11-25` Streamable HTTP endpoint (`/mcp` with JSON-RPC 2.0 `initialize`, `notifications/initialized`, and `Origin` validation) alongside `/tools/list` and `/tools/call`; mediator forwards tool invocations as MCP `2025-11-25` JSON-RPC 2.0 `tools/call` requests to `/mcp` while preserving correlation IDs and catalog tool selection.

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

## MCP JSON-RPC 2.0 & Two-Agent LLM Runner

- Catalog and Policy MCP servers expose standard JSON-RPC 2.0 at `POST /mcp` (`initialize`, `notifications/initialized`, `tools/list`, `tools/call`, protocol version `2025-11-25`) in addition to legacy `/tools/list` and `/tools/call`.
- Run the two-agent orchestrator (`Agent A: Catalog` -> A2A handoff -> `Agent B: Policy`) with:

```cmd
python agents\llm_agents.py --mock-llm
```

- For a live OpenAI-compatible endpoint or Ollama, set `LLM_BASE_URL`, `LLM_API_KEY`, and `LLM_MODEL` and omit `--mock-llm`.
- **WSO2 MI note:** CLI `4.7.0` verification reflects the installed CLI/catalog entry; if the management API at `localhost:9164` refuses connections, the runtime daemon was not active during that check.

## Updated Architecture & Verification (MCP 2025-11-25)

- **Services:** mediator/server.py (127.0.0.1:8088), mcp/catalog/server.py (127.0.0.1:8091), mcp/policy/server.py (127.0.0.1:8092).
- **Transport:** MCP 2025-11-25 Streamable HTTP on /mcp (JSON-RPC 2.0 initialize, notifications/initialized, Origin validation, 405 on GET /mcp) alongside /tools/call mediation.
- **Normalization & Validation:** Payload mapping for item/item_id and action/risk/item across mediator and catalog; strict missing-field validation without silent default-to-low risk.
- **Orchestration:** agents/run_scenario.py unwraps mediator response envelopes; agents/llm_agents.py runs sequential single-process orchestration with execution_performed=false.
- **Verified Traces (--mock-llm):** run_scenario.py T-01 (d8559def-9d58-48f0-bd8f-ed68f0e65fda) APPROVED, T-02 (d4bed247-8083-4663-a436-3cfa4271bca2) REJECTED; llm_agents.py --mock-llm T-01 (ac09bb4a-3f4c-4239-a60a-7ea70c414755) APPROVED, T-02 (3e8e7323-7885-4e1f-8c38-27570bb3ebc6) REJECTED.
- **Note on Live LLM:** Ollama (http://127.0.0.1:11434/v1, qwen2.5:7b) was not running during final capture, so --mock-llm is the verified execution evidence.

# SOA / IT Fundamentals Assignment — Synapse-Lite, MCP Servers & Two-Agent Demo

University of Tehran — IT Fundamentals (SOA/ESB) assignment covering ESB comparison, WSO2 Micro Integrator (MI) CLI checks, a zero-dependency Synapse-lite mediator, two lightweight MCP tool servers, and a two-agent orchestration scenario.

## Architecture & Ports

| Component | Path | Port / Transport | Role |
| :--- | :--- | :--- | :--- |
| Synapse-lite Mediator | `mediator/server.py` | `127.0.0.1:8088` | Correlation-ID injection, schema/route validation (`400`/`502`), JSONL logging |
| MCP Catalog Server | `mcp/catalog/server.py` | `127.0.0.1:8091` | `/tools/list` & `/tools/call` (`list_items`, `lookup_item`) |
| MCP Policy Server | `mcp/policy/server.py` | `127.0.0.1:8092` | `/tools/list` & `/tools/call` (`check_policy`, `audit_summary`) |
| Two-Agent Scenario | `agents/run_scenario.py` | Client (HTTP) | Runs `T-01` (approved) and `T-02` (blocked) tasks, writes trace log |

## Repository Layout

- `docs/` — Reference PDFs and static documentation
- `logs/` — Consolidated CLI, Git, smoke-test, runtime, and scenario logs
- `mediator/` — Synapse-lite HTTP mediator
- `mcp/catalog/` & `mcp/policy/` — Lightweight MCP servers
- `agents/` — Two-agent scenario runner

## Run Instructions (PowerShell, Python 3)

Start each service in its own terminal from the repository root:

```powershell
Set-Location "D:\\University\\Information Technology\\soa-assignment"
python .\\mediator\\server.py
```

```powershell
Set-Location "D:\\University\\Information Technology\\soa-assignment"
python .\\mcp\\catalog\\server.py
```

```powershell
Set-Location "D:\\University\\Information Technology\\soa-assignment"
python .\\mcp\\policy\\server.py
```

Run the two-agent scenario:

```powershell
Set-Location "D:\\University\\Information Technology\\soa-assignment"
python .\\agents\\run_scenario.py
```

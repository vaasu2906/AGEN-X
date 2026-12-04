# AGEN-X — Autonomous Agentic Coding & Workflow Platform

**AGEN-X** is an autonomous agentic coding, software contribution, and workflow automation platform modeled on the Antigravity experience. It combines a multi-turn `plan → execute → observe → revise` autonomous core, full runnable project scaffolding, a real GitHub SWE contribution pipeline, per-user email automation, pluggable LLM providers (including Hermes, Ollama, vLLM, OpenAI-compatible endpoints, and Anthropic), sandboxed tools, and tamper-evident audit logging.

---

## Core Capabilities

1. **Autonomous Agent Chat & Project Generator (`/agent`)**
   - Multi-turn conversational workspace with persisted session history (`data/agent_sessions.json`), live SSE streaming, visible **Agent Task List**, expandable **Tool Call** cards, and **Generated Project File Explorer**.
   - Iterative `plan → execute → observe → revise` loop (`src/agents/autonomous.py`).
   - Single-prompt full project scaffolding (`src/agents/project_scaffolder.py`): e.g. *"build a todo app with auth and tests"* produces a working FastAPI + SQLite + PBKDF2/HMAC auth + UI + `pytest` project inside an isolated sandbox (`data/sandboxes/<session_id>/`) and verifies tests via `shell` execution.

2. **Autonomous GitHub SWE-Agent (`/swe`)**
   - Parses GitHub issue URLs (`https://github.com/owner/repo/issues/<n>`).
   - Fetches repository metadata, issue details, assignees, and contribution rules (`CONTRIBUTING.md`, CLA detection) via the GitHub REST API (`src/agents/specialized/swe_agent.py`).
   - Respects repository rules (skips closed/assigned issues, never pushes directly to protected upstream branches).
   - Forks the target repo to the contributor's account, clones into an isolated workspace, creates a feature branch (`fix/issue-<n>-...`), synthesizes code edits iteratively against detected test suites (`pytest` / `npm test`) and linters (`ruff`), pushes to the fork, and opens a linked Pull Request (`Closes #<n>`), with optional Human-in-the-Loop review before pushing.

3. **Per-User Email Automation (`/`, `/api/email/send`)**
   - Supports any user-provided recipient email (from prompt prose, dedicated recipient input, or authenticated user session) with zero hardcoded owner addresses.
   - Validates email syntax strictly (`src/tools/connectors/mail_connector.py`), blocks CRLF injection, supports **SMTP** (STARTTLS/SSL), **SendGrid**, **Resend**, or local outbox fallback, and surfaces explicit delivery/bounce errors to the user.

4. **Pluggable LLM Provider Layer (`/settings`)**
   - Unified provider abstraction (`src/llm/gateway.py`, `src/llm/providers.py`) supporting:
     - **Hermes 3** (`hermes` — local via Ollama or hosted `HERMES_BASE_URL`)
     - **Ollama** (`ollama` — `hermes3:70b`, `hermes3:8b`, `qwen2.5-coder:32b`, `deepseek-coder-v2:lite`)
     - **vLLM** (`vllm`)
     - **OpenAI-Compatible Endpoints** (`openai_compatible`)
     - **Anthropic** (`anthropic`)
   - Runtime provider & model switching via `/settings` or `.env` without changing agent code.

5. **Sandboxed Tool Layer, Safety Gates & Hash-Chained Audit Log (`/tools`)**
   - Registered tools (`config/tools_config.json`): `filesystem`, `shell`, `web_search`, `github`, `email`, `database`, `crm`, `spreadsheet`, `coder`, `extractor`, `rag`, `mcp`, `railway`.
   - Path-traversal & destructive-command guards (`src/governance/approval_gate.py`, `SandboxViolationError`) + interactive approval gate for `delete_file`, `delete_data`, `force_push`, `send_email`, `spend_money`, and `shell_destructive`.
   - Tamper-evident SHA-256 hash-chained audit trail (`src/observability/audit_logger.py`, `data/audit_log.jsonl`) verifiable via `/api/audit`.

6. **Multimodal & Multi-Model RAG Studio (`/rag`, `/api/rag/*`)**
   - Ingests `.pdf`, `.docx`, `.pptx`, `.xlsx`, `.csv`, source code, markdown/text, audio metadata/transcripts, and images (`.png`, `.jpg`, `.webp`, `.gif`, `.bmp`) in `src/rag/extractors.py` and `src/rag/pipeline.py`.
   - Hybrid retrieval combining dense multi-model vector similarity (`local`, `ollama`, `vllm`, `hermes`, `openai_compatible`), BM25 lexical relevance, Vision-Language image captioning/OCR (`llava`, `gpt-4o-mini`, `claude-sonnet-4-6`), image-plus-text multimodal queries, and optional cross-model LLM judge reranking with inline citations.

7. **Model Context Protocol (MCP) Client & Server (`/mcp`, `/mcp/server`, `python -m src.mcp.server`)**
   - **MCP Client (`src/mcp/client.py`, `src/tools/connectors/mcp_connector.py`)**: Connect external MCP servers over `stdio` or Streamable `http`/SSE, discover tools & resources, and invoke tools safely through `ApprovalGate` & `AuditLogger` (`mcp:<server_id>:<tool>`).
   - **MCP Server (`src/mcp/server.py`)**: Expose AGEN-X's tools, `agenx://tools`, `agenx://rag/documents`, `agenx://audit/recent` resources, and prompts over standard stdio (`python -m src.mcp.server`) or HTTP JSON-RPC 2.0 (`POST /mcp` and `POST /api/mcp/server`) for Cursor, Antigravity IDE, or Claude Desktop.

8. **DOTS Railway Booking Agent (`/railway`, `/api/railway/*`)**
   - Planner–Executor–Critic Tatkal booking workflow (`src/agents/specialized/dots_railway.py`, `src/tools/connectors/railway_connector.py`) supporting **Assisted Live IRCTC Checkout** (opens `https://www.irctc.co.in/nget/train-search` with copy-to-clipboard passenger manifests and real 10-digit PNR recording, with no bot/CAPTCHA bypass) as well as a **Sandbox Simulator** for offline testing.
   - Resolves city names to IRCTC station codes (`SRE`, `GZB`, `NDLS`, etc.), relative dates (`tomorrow`), `10 AM` (AC `09:59:45 AM IST`) vs `11 AM` (Sleeper `10:59:45 AM IST`) windows, fallback train switching on `REGRET` / `TQWL > 10`, strict human-only `CAPTCHA_HANDOFF` pause, and Mode A (90s HITL UPI approval) / Mode B (`max_budget_limit` surge-guarded wallet auto-debit).

---

## Setup

### 1. Python Backend
```bash
python -m venv .venv
# Linux/macOS:
source .venv/bin/activate
# Windows PowerShell:
.venv\Scripts\Activate.ps1

pip install -r requirements.txt
```

### 2. Frontend Build (Optional — pre-built assets are included in `src/api/static/`)
```bash
cd frontend
npm install
npm run build
cd ..
```

### 3. Environment Configuration
Copy `.env.example` to `.env` and configure only the integrations you want to enable:

```bash
cp .env.example .env
```

| Category | Variable(s) | Description |
|---|---|---|
| **LLM Provider** | `LLM_PROVIDER`, `LLM_MODEL` | Active provider (`auto`, `hermes`, `ollama`, `vllm`, `openai_compatible`, `anthropic`) |
| **Local Models** | `OLLAMA_BASE_URL`, `VLLM_BASE_URL` | Local OpenAI-compatible inference servers |
| **Hermes** | `HERMES_BASE_URL`, `HERMES_API_KEY`, `HERMES_MODEL` | Hosted Hermes endpoint (blank `HERMES_BASE_URL` uses Ollama) |
| **OpenAI-Compat** | `OPENAI_BASE_URL`, `OPENAI_API_KEY`, `OPENAI_MODEL` | Any OpenAI-compatible API endpoint |
| **Anthropic** | `ANTHROPIC_API_KEY`, `AGENTIC_ALLOW_CLOUD_FALLBACK` | Anthropic API key (`AGENTIC_ALLOW_CLOUD_FALLBACK=1` enables fallback) |
| **Email** | `EMAIL_PROVIDER`, `EMAIL_FROM` | `auto`, `smtp`, `sendgrid`, `resend`, or `local` |
| **SMTP** | `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`, `SMTP_USE_TLS`, `SMTP_USE_SSL` | SMTP server credentials |
| **SendGrid / Resend** | `SENDGRID_API_KEY`, `RESEND_API_KEY` | Transactional API keys |
| **GitHub SWE** | `GITHUB_TOKEN`, `GITHUB_FORK_OWNER` | Scoped GitHub PAT (`public_repo`/`repo`, `read:user`) |
| **Multimodal RAG** | `RAG_EMBEDDING_PROVIDER`, `RAG_EMBEDDING_MODEL`, `RAG_VISION_PROVIDER`, `RAG_VISION_MODEL`, `RAG_RERANK_ENABLED`, `RAG_RERANK_MODEL` | Embedding, Vision-Language captioning/OCR, and reranking models |
| **MCP** | `MCP_AUTO_APPROVE_CATEGORIES` | Optional auto-approved risk categories for local MCP server calls |
| **Security & Sandbox** | `AGENTIC_AUTH_SECRET`, `AGENTIC_SANDBOX_ROOT` | Cookie HMAC signing secret and sandbox workspace root |

---

## Running the Platform

Start the FastAPI backend & React SPA:

```bash
uvicorn src.api.main:app --host 127.0.0.1 --port 8000 --reload
```

Open **[http://127.0.0.1:8000/](http://127.0.0.1:8000/)** in your browser:
1. **Sign up / Sign in** (`/signup` or `/login`) with your own email address.
2. **Agent Chat (`/agent`)**: Enter a high-level goal like `"build a todo app with auth and tests"`, inspect the live task checklist, tool calls, generated source files, and test output.
3. **Workflows (`/`)**: Run single-goal DAG workflows and send emails to any recipient email entered in the prompt or recipient field.
4. **SWE Agent (`/swe`)**: Paste any open GitHub issue URL (e.g. `https://github.com/<owner>/<repo>/issues/<number>`) with `GITHUB_TOKEN` configured to clone, fix, test, push to a fork, and open a PR.
5. **LLM Settings (`/settings`)**: Switch providers/models (`hermes`, `ollama`, `openai_compatible`, `anthropic`) plus Multimodal RAG embedding, vision, and reranking models, and probe connectivity.
6. **RAG Studio (`/rag`)**: Upload documents, spreadsheets, code, and images to query grounded multimodal answers with inline citations.
7. **MCP Hub (`/mcp`)**: Register/discover external `stdio` or `http` MCP servers, run discovered tools, or copy the AGEN-X MCP Server config (`python -m src.mcp.server` or `POST /mcp`).
8. **Tools & Audit (`/tools`)**: Inspect registered connectors and verify the SHA-256 hash-chained audit log.
9. **DOTS Railway (`/railway`)**: Manage Passenger & Wallet Vault, parse Tatkal commands, step through pre-warm, human CAPTCHA handoff, and governed UPI/wallet payment authorization.

### CLI Demos
```bash
python -m examples.demo_run
python -m examples.demo_langgraph_run
```

---

## Running Tests

```bash
pytest tests/unit/ -v
```

Unit tests isolate external email delivery (`EMAIL_PROVIDER=local` in `tests/conftest.py`) and verify Bug 1 (per-user email, validation, SMTP/Resend/SendGrid, bounce handling), Bug 2 (real git bare repo + fork + test loop + PR creation), pluggable LLM providers (including Hermes), sandbox security, hash-chained audit logging, and autonomous project generation.

<div align="center">

<img src="./docs/website/assets/readme/logo.png" width="96" alt="PrismClaw" />

# PrismClaw

**Enterprise-grade · Private deployment · Multi-user · Multi-agent**

Put the AI agent back on your own infrastructure

[![License](https://img.shields.io/badge/license-MIT-2C59BC.svg?style=flat-square)](./LICENSE)
[![Python](https://img.shields.io/badge/python-3.12%2B-3776ab.svg?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![React](https://img.shields.io/badge/react-19-61dafb.svg?style=flat-square&logo=react&logoColor=white)](https://react.dev/)
[![Deploy](https://img.shields.io/badge/deploy-private%20%C2%B7%20Docker-2496ed.svg?style=flat-square&logo=docker&logoColor=white)](./deploy/DEPLOY.md)

[**English**](./README.md) · [简体中文](./README.zh-CN.md)

<img src="./docs/website/assets/readme/demo.gif" alt="PrismClaw demo: switch between medical, legal, office and research scenarios, open a task, and download the generated artifact on the right" width="100%">

<p align="center"><sub>Real run · switch scenarios → run a task → execution trace on the left, download-ready artifact on the right</sub></p>

</div>

> **Status:** beta. Two domain bundles are installed: **medical** (智能病历 / 医学翻译) and **legal** (文书起草 / 合同审查 / 常用工具 / 法律知识库). Both are frontend-collection + core-session flows; their backend packages carry only the assembly layer. Office and research run as general agent tasks.

---

## Why we built this

Most AI tools assume three things: the network is open, users will configure things, and a chat reply is the finish line. Inside an enterprise, none of the three holds.

- **Data cannot leave.** Medical records, contracts and internal documents cannot be uploaded to a public cloud. That is a hard constraint, not a compliance preference.
- **Users do not configure.** Doctors, lawyers and admin staff will not read plugin docs, fill in model endpoints or manage API keys just to do their job.
- **Delivery is not a chat.** They need a file that can be signed, sent and archived, not an answer that still has to be reorganized by hand.

So PrismClaw inverts all three: the whole stack runs on your own machines, staff open a browser and start working, and the task ends with a file. It is not a chat box — it is a delivery system that puts an agent inside a real business process.

---

## Scenarios and delivery

The PC workbench exposes four task entries — **medical, legal, office, research**. They share one agent runtime, but they are not at the same maturity level; a visible entry does not mean a finished dedicated workbench.

| Scenario | Current state | Tasks and outputs |
| --- | --- | --- |
| **Medical** | Dedicated workbench shipped (medical translation / smart record) | Translation: Chinese–English translation, bilingual alignment, terminology unification and proofreading for papers, guidelines, labels, abstracts, patient materials and table/figure captions; numbers, structure and uncertainty preserved. Record: turns discharge notes, lab sheets, imaging and pathology reports into a single panoramic record HTML page; facts traceable, conflicts kept side by side, gaps marked unconfirmed |
| **Legal** | Dedicated workbench shipped (drafting / contract review / tools / knowledge base) | Drafting and contract review run as page-collection + core-session flows; tools are pure frontend computation; the knowledge base searches 1.23M legal corpus files |
| **Office** | General agent tasks | Document processing and format conversion, meeting notes and action items, workflow automation; outputs as HTML / Markdown reports, spreadsheets or files |
| **Research** | General agent tasks | Literature review, material organization, draft writing and data analysis; results depend on the models, tools and data sources you connect |

---

## How a task runs

1. **Describe the goal.** Write it in natural language, pick a workspace, optionally @ a file or knowledge base.
2. **The agent plans.** It plans, retrieves, calls skills and tools, reads files, writes code and generates documents — each step visible on the left.
3. **Preview on the right.** Not satisfied? Ask a follow-up; it edits the same artifact instead of starting over.
4. **Take it away.** Download the file. For sensitive actions (sending externally, writing to a system, bulk changes) it stops and waits for approval.

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="./docs/website/assets/readme/pc-index2.png" alt="PrismClaw conversation view: task trace on the left, live HTML artifact preview on the right" width="100%">
      <p align="center"><sub>Conversation · task trace on the left, artifact preview on the right</sub></p>
    </td>
    <td width="50%" valign="top">
      <img src="./docs/website/assets/readme/pc-knowledge.png" alt="PrismClaw medical knowledge base: literature, guideline and drug search; the captured environment has no literature data" width="100%">
      <p align="center"><sub>Medical knowledge base · search entry; no literature data in the captured environment</sub></p>
    </td>
  </tr>
</table>

---

## What we deliberately don't do

### No user-installed extensions

Opening skills, plugins and MCP to every user sounds free, but in a real company it means version mismatches, dependency conflicts and leaked keys. Extensibility belongs to IT during acceptance, not to frontline users. Built-in capabilities are individually adapted and regression-tested; new domains ship as vetted domain packs.

### No desktop client

A native client is faster and closer to the OS, at the cost of installing, upgrading and troubleshooting every machine. One department with twenty PCs means twenty maintenance points. PrismClaw is browser/server: deploy once, upgrade on the server, zero install for users.

### No unnecessary knobs

Every toggle asks the user to make one more judgment. Model selection, context assembly and skill routing stay in the backend. Users do two things: say what they want, and take what they asked for.

---

## Capabilities

| Capability | What it means |
| --- | --- |
| **Private deployment** | The whole stack runs on your machines; data never reaches a third party. Models can point at an intranet OpenAI-compatible endpoint. |
| **Multi-user isolation** | Accounts, sessions, memory and artifacts are isolated per user; one platform serves the whole organization. |
| **Works out of the box** | One command starts the stack; browser login, PC and mobile H5, zero install. |
| **Five-layer architecture** | `schema → engine → runtime → assembly → app` with strict one-way dependencies. |
| **Horizontal scale** | Stateless workers, scale out on demand; a failed node is taken over automatically without dropping sessions. |
| **Four-layer memory + Dreaming** | L1 working / L2 session / L3 semantic / L4 archive; idle-time consolidation makes the system learn your business. |
| **Security governance** | Multiple gates, kernel-level sandbox, DLP; sensitive actions require task-level confirmation and are auditable. |
| **Domain onboarding** | Domains are onboarded as vetted packages by IT; users configure nothing. Medical is the reference implementation. |

---

## Deploy

> Nothing to install on the client. Prepare the server and staff log in from a browser.

> **Requirements:** Docker 24+ (recommended), or from source: Python 3.12+, [uv](https://docs.astral.sh/uv/), Node.js 18+, Redis 7, PostgreSQL 17 (VectorChord Suite: `vchord` / `pg_tokenizer` / `vchord_bm25` / `vector`).

### Option 1: Docker (recommended, single host)

```bash
# 1. Generate container configs (existing files are never overwritten)
bash deploy/scripts/init-configs.sh
# Edit deploy/configs/models.yaml with your endpoint and API key (an intranet OpenAI-compatible service works)
# Extra MCP connectors live in deploy/configs/mcp.json (generated by `make mcp-scan`)

# 2. Set deployment secrets and the admin password (SMTP password and PRISMCLAW_DOMAINS go here too)
cd deploy && cp .env.example .env && ${EDITOR:-vim} .env

# 3. Start (the first run builds the web, app and runtime images)
docker compose up -d
```

- Put host nginx in front (config: `deploy/nginx/nginx.conf`) — it is the default public entry: TLS, rate limiting, `/` and `/m/` reverse-proxied to the web container at `127.0.0.1:8080`, `/api` straight to the workers. The web image serves both PC (`/`) and H5 (`/m/`) static pages; the app no longer serves a SPA. The shipped upstream targets multi-worker ports 8001/8002/8003; switch it to 8000 for the single-node compose (see `deploy/DEPLOY.md` §1.6). That nginx file is a full main config — replace `/etc/nginx/nginx.conf` or merge its `http` block; do not drop it into `sites-available/`. Without host nginx, the entry is the web container on `:8080` (no TLS or rate limiting).
- Open `https://<your-domain>` and log in with the admin account from `.env` (created on first boot).
- Stop with `docker compose down`; logs with `docker compose logs -f prismclaw`.

### Option 2: Local development from source

```bash
cd backend && uv sync && cd ..
cd backend/configs && for f in *.example.yaml; do cp "$f" "${f%.example.yaml}.yaml"; done && cd ../..
# Edit models.yaml, server.yaml (jwt_secret), infra.yaml (Redis / PostgreSQL)

./scripts/build-frontend.sh       # PC → frontend/dist
./scripts/build-frontend-app.sh   # mobile H5 → frontend-app/dist/h5

export PRISMCLAW_WEB_USER_BOOTSTRAP_ADMIN_ID=admin
export PRISMCLAW_WEB_USER_BOOTSTRAP_ADMIN_PASSWORD='<set-a-strong-password>'
./scripts/dev/start-local.sh      # backend + local static hosting (stands in for nginx)
open http://localhost:5173
```

| Entry | URL |
| --- | --- |
| PC | `http://localhost:5173` |
| Mobile H5 | `http://localhost:10086` |
| API | `http://localhost:8000` |

- Stop with `./scripts/dev/stop-local.sh`.
- Registration and password reset depend on SMTP; without it those endpoints return 503, login is unaffected.
- Frontend hot reload: `cd frontend && npm run dev` (point `/api` at the backend).

---

## Boundaries and FAQ

**What it does not do:**

- It does not replace HIS / EMR — it reads, organizes and drafts, but does not take over core hospital systems.
- It does not give diagnoses — it returns cited evidence and options; the decision stays with the physician.
- It does not send data out — models can run entirely on intranet inference.
- It does not silently perform sensitive actions — sending, writing and bulk changes always wait for confirmation.

| Question | Answer |
| --- | --- |
| Does it need internet access? | No. Models can use an intranet OpenAI-compatible service; retrieval and inference stay inside. |
| What do users install? | Nothing. Open a browser and log in. |
| Where is data stored? | Your own Redis / PostgreSQL; backup and audit remain under your control. |
| How long is onboarding? | The first sentence after login is enough; there are no configuration options to learn. |

---

## Who is behind it

PrismClaw is maintained by [JsonShare](https://github.com/JsonShare). The goal is an agent platform that a company can actually deploy and keep running, not another demo. The medical domain is fully open-sourced as the reference implementation; new domains reuse the same layering and onboarding path.

- Found a problem or have an idea: open an [Issue](https://github.com/JsonShare/PrismClaw/issues)
- Want to contribute: read [CONTRIBUTING.md](./CONTRIBUTING.md) first
- Security issues: please do not disclose publicly, see [SECURITY.md](./SECURITY.md)

---

# Appendix

## Architecture

<a href="./docs/architecture/diagrams/system-architecture.html">
  <img src="./docs/website/assets/readme/architecture.png" alt="PrismClaw five-layer one-way architecture and data flow" width="100%">
</a>

Dependencies flow strictly one way; the engine layer is stateless and storage is independent, so workers scale out on demand. Click the image for the interactive diagram.

<details>
<summary>Layer dependencies (Mermaid)</summary>

```mermaid
graph TB
    subgraph L4["app — communication layer"]
        A1[WebSocket] ~~~ A2[Auth] ~~~ A3[Gateway] ~~~ A4[HTTP Routes]
    end
    subgraph L3["assembly — orchestration layer"]
        B1[Bundle assembly<br/>Infrastructure → Runtime → Lifecycle]
    end
    subgraph L2["runtime — runtime layer"]
        C1[engine facade] ~~~ C2[memory orchestration] ~~~ C3[capability refresh] ~~~ C4[ChatService]
    end
    subgraph L1["engine — engine layer (all business logic, stateless)"]
        D1[execution] ~ D2[sandbox] ~ D3[skills] ~ D4[plugins]
        D5[memory] ~ D6[Dreaming] ~ D7[compaction] ~ D8[MCP]
        D9[subagents] ~ D10[toolkit] ~ D11[LLM service] ~ D12[review]
    end
    subgraph L0["schema — contract layer (zero deps)"]
        E1[Protocol + types + config]
    end
    subgraph Store["Stateful storage (independent of workers)"]
        F1[("Redis<br/>sessions / locks / queues / L1")] ~ F2[("PostgreSQL<br/>L2-L4 / VectorChord / users / audit")]
    end

    L4 --> L3 --> L2 --> L1 --> L0
    L1 --> Store
```

</details>

## Configuration

Eight YAML files under `backend/configs/`, covering service, storage, models, agent and security policy:

| File | Contents |
| --- | --- |
| `server` | Listen address, runtime / workspace roots, web channel, JWT, SMTP |
| `infra` | Redis, PostgreSQL |
| `models` | Providers, default model, embedding / vision / speech |
| `agent` | Iteration limits, context budget and compaction, timeouts and retries |
| `mcp` | MCP server definitions |
| `capabilities` | Skill / subagent / plugin paths and quotas |
| `memory` | Four-layer memory and Dreaming curation |
| `security` | Sandbox, filesystem, network, environment variable allowlist |

## Deployment options

| Form | Entry | Fit |
| --- | --- | --- |
| Single-host Docker (recommended) | [`deploy/compose.yaml`](./deploy/compose.yaml) | One org, one server, includes PG + Redis + Runtime-Agent |
| Multi-worker cluster | [`deploy/compose.multi.yaml`](./deploy/compose.multi.yaml) | Nginx + 3 workers, active-active |
| Source production | `./scripts/start.sh` (stop with `./scripts/stop.sh`) | Backend API only; static pages come from the web image, not the app |
| Local development | `cd frontend && npm run dev` | Frontend hot reload (pnpm) |

The full deployment guide (ports, certificates, backups, environment variables) is in [deploy/DEPLOY.md](./deploy/DEPLOY.md).

## Tech stack

| Dimension | Technology |
| --- | --- |
| Architecture | Five-layer one-way dependencies + stateless workers + stateful storage, active-active scaling |
| Backend | Python 3.12+, FastAPI, Pydantic 2, SQLAlchemy 2 (async), litellm |
| Storage | Redis 7, PostgreSQL 17 (VectorChord Suite) |
| Frontend | React 19, TypeScript 5.8, Vite 6, Tailwind CSS 4, Zustand |
| Mobile | Taro 4.3, React 18, SCSS |
| Security | bwrap sandbox, JWT, DLP, BreakGlass, HSM |
| Observability | OpenTelemetry, Prometheus, structured JSON logs |
| Protocols | WebSocket, OpenAI-compatible SSE, MCP (stdio / streamable-http) |

## Project layout

```
backend/src/prismclaw/
├── schema/       L0 contracts: Protocol + types + config (zero deps)
├── engine/       L1 engine: execution · security · tools · memory · Dreaming · compaction · MCP · subagents · plugins
├── runtime/      L2 runtime: engine facade + memory orchestration / capability refresh / ChatService
├── assembly/     L3 assembly: bundle composition + plugin orchestration
├── app/          L4 communication: WebSocket · Chat · OpenAI SSE · gateway · auth
├── persistence/  Storage: PG memory / Redis sessions / users / audit
└── infra/        Infrastructure: settings · redis · db · startup checks

backend/src/subpackages/   Domain packages (medical · legal)
frontend/                  PC SPA (Vite + React)
frontend-app/              Mobile H5 (Taro)
deploy/                    Container orchestration · web image · nginx · config templates · deployment docs
scripts/                   Build / local dev / production lifecycle
docs/architecture/         Architecture docs and interactive diagrams
```

## Docs

- [Architecture overview](./docs/architecture/architecture-prismclaw.md)
- [Interactive system diagram](./docs/architecture/diagrams/system-architecture.html)

Module deep dives:

| Area | Modules |
| --- | --- |
| Execution and orchestration | [Execution engine](./docs/architecture/modules/01-execution-engine.md) · [Runtime](./docs/architecture/modules/13-runtime-management.md) · [Scheduler](./docs/architecture/modules/16-scheduler.md) · [Subagents](./docs/architecture/modules/09-subagent.md) |
| Capabilities and integration | [Skills](./docs/architecture/modules/02-skill-system.md) · [Plugins](./docs/architecture/modules/03-expert-system.md) · [MCP](./docs/architecture/modules/08-mcp-integration.md) · [Toolkit](./docs/architecture/modules/10-toolkit.md) |
| Memory and knowledge | [Memory](./docs/architecture/modules/05-memory-system.md) · [Dreaming](./docs/architecture/modules/06-dream-engine.md) · [Compaction](./docs/architecture/modules/07-context-compression.md) · [Curator](./docs/architecture/modules/15-curator.md) |
| Security and communication | [Sandbox security](./docs/architecture/modules/04-sandbox-security.md) · [Web layer](./docs/architecture/modules/12-web-layer.md) · [Review](./docs/architecture/modules/14-review-system.md) · [LLM service](./docs/architecture/modules/11-llm-service.md) |

## Contributing and security

Issues and PRs are welcome; see [CONTRIBUTING.md](./CONTRIBUTING.md) for the workflow. Please report security issues privately, see [SECURITY.md](./SECURITY.md).

## License

[MIT](./LICENSE)

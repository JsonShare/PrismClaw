<div align="center">

<img src="./docs/website/assets/readme/logo.png" width="88" alt="PrismClaw" />

# PrismClaw

**PrismClaw is an open-source, self-hosted, multi-user AI Agent workbench with built-in medical and legal AI experts. Tasks run on your organization's own servers and end as ready-to-use Word, PDF, and Excel files — with data never leaving your domain.**

[Quick Start](#quick-start) · [Features](#features) · [Workbenches](#domain-workbenches) · [Roadmap & Limits](#roadmap-and-known-limits) · [Architecture & Docs](#architecture-and-documentation) · [Community & Security](#community-and-security) · [License](#license)

[![CI](https://github.com/JsonShare/PrismClaw/actions/workflows/tests.yml/badge.svg)](https://github.com/JsonShare/PrismClaw/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/github/license/JsonShare/PrismClaw?style=flat-square)](./LICENSE)

**English** · [简体中文](./README.zh-CN.md)

</div>

![New task home: describe what you need and the matching expert takes over; scenario shortcuts sit below the input box](./docs/website/assets/screenshots/核心系统-新任务-首页.png)

---

## Quick Start

A single-node deployment requires Docker Engine ≥ 25 and Docker Compose ≥ 2.26. See the [Deployment Guide](./deploy/DEPLOY.md#11-通用前置条件) for the full prerequisites.

```bash
git clone https://github.com/JsonShare/PrismClaw.git
cd PrismClaw
cp deploy/.env.example deploy/.env      # fill in the bootstrap admin password and other required values (§2.2)
bash deploy/scripts/init-configs.sh     # generate container-view config overrides
vim backend/configs/models.yaml        # configure model providers and API keys
make docker-build && make docker-run   # build and start all services
curl http://localhost:8000/api/health  # "healthy" means startup is complete
```

The first administrator account is created on first startup from `PRISMCLAW_WEB_USER_BOOTSTRAP_ADMIN_ID` (default `admin`) and `PRISMCLAW_WEB_USER_BOOTSTRAP_ADMIN_PASSWORD` in `deploy/.env`. The bootstrap password stops working after the first startup — change it right after logging in. If the host Nginx is not configured, open <http://localhost:8080> in a browser to reach the web UI.

Multi-worker high-availability deployment, TLS, backups, and troubleshooting are covered in the [Deployment Guide](./deploy/DEPLOY.md).

## Features

Every conversation is owned end-to-end by one expert or one expert team. Complex tasks are decomposed automatically; sub-agents can work in parallel when needed, and very long tasks are compacted on the fly without losing key context.

| Capability | Details |
| --- | --- |
| Expert system | 39 built-in expert packs: 33 experts + 6 teams (counted from directories under `backend/.prismclaw/experts` that contain `.plugin/plugin.json`). 18 are medical (16 experts, 2 teams) and 21 are legal (17 experts, 4 teams) |
| File-production skills | Built-in skills for Word reports, Excel workbooks, PPT decks, PDF, data dashboards, academic papers, and Word forms; expert packs ship additional domain skills such as contract review and medical-record structuring |
| Memory | Four layers: the live conversation, confirmed facts, established procedures, and archived history. Memory is tidied during idle time, with write review and pre-update verification |
| Scheduled tasks | Run recurring work on a schedule — for example, a weekly summary of the previous week's contract reviews every Monday morning |
| External tools | Connect MCP tool services owned by the organization; a legal-search service and a web-search service ship out of the box. Allowed addresses are centrally controlled by administrators |
| Multi-user | One deployment serves many users, each with an isolated file area, conversations, and memory |
| Integration | Web conversations survive disconnects, refreshes, and device switches; the backend exposes an OpenAI-compatible API for existing systems |

![Experts & Skills page: browse experts, teams, and skills in tabs, with use-case notes on each card](./docs/website/assets/screenshots/核心系统-专家技能.png)

![Task delivery: execution steps and delivered files on the left, generated Word document preview on the right](./docs/website/assets/screenshots/核心系统-新任务-交付结果.png)

### Security and Isolation

- **Isolated execution environment**: the AI task sandbox is separated from the main system; networking can be set anywhere from controlled access to fully disconnected, and file access is restricted to designated directories
- **Sensitive-information interception**: outbound content is checked automatically; patient privacy and similar content is blocked by rule, and personal sensitive data requires the individual's explicit consent
- **Per-user data isolation**: each user can access only their own file area, conversations, and memory; cross-user access is denied outright
- **Tool allowlist**: connected external tools can reach only the addresses permitted in configuration; anything beyond the allowlist is refused
- **Traceability and rate limiting**: files are snapshotted before modification and can be rolled back in one click; unified login with automatic rate limiting on high-frequency requests. When safety conditions are not met, the system refuses to proceed instead of running in a degraded state

## Domain Workbenches

Two domain workbenches are built in today — Medical and Legal — switched from the corresponding business groups in the sidebar.

### Medical Workbench

- **Medical translation**: Chinese–English translation of medical records, study protocols, and follow-up materials, with automatic source-language detection including mixed Chinese–English text. Accepts pasted text and uploads of images, PDF, Word, and Excel files (up to 50 MB per file) with drag-and-drop. Four one-click scenario templates are included: heart-failure follow-up summaries, research-protocol translation (must/may distinguished), follow-up curve captions, and clinic-visit reminders. The fixed deliverable is segmented bilingual parallel text (original and translation kept together), followed by the complete full text of the translation
- **Smart records**: consolidates discharge summaries, lab reports, imaging, and pathology reports. Uploaded materials produce a panoramic HTML record with a disease timeline, metric trends, medications, conflicts, and missing items; pasted text returns a checkable structured transcript. Missing facts are marked unconfirmed and conflicting statements are preserved side by side
- **Experts and enablement scope**: 16 built-in medical experts plus two teams for medical-record quality control and clinical research. Only the medical-translation and smart-records flows are enabled by default; the remaining expert packs are activated one by one after real-sample acceptance

> The Medical Workbench does not replace hospital information systems, does not output diagnostic conclusions, and does not silently execute sensitive operations. All output must be reviewed by qualified professionals before use.

![Panoramic record deliverable: a single-page view of timeline, metric trends, and medication, with every fact traceable to the source material](./docs/website/assets/screenshots/医疗工作台-智能病历-全景病历成品.png)

### Legal Workbench

- **Document drafting**: 25 preset document templates covering first-instance, second-instance, retrial, enforcement, client, and preservation documents (civil complaints, statements of defense, representation opinions, appeals, lawyer letters, and more). Also supports element-based drafting by choosing a "cause of action × document type" combination, and free drafting with no template at all — just describe the case. Missing form fields are listed item by item, and the deliverable is a Word document plus a supporting evidence checklist
- **Contract review**: upload Word/PDF (≤ 50 MB) or paste the full contract text (up to 200,000 Chinese characters). Configure your side (Party A / Party B / neutral), review strictness (lenient / standard / strict), contract type, and reviewer signature. For Word contracts the deliverable is a review opinion plus a revised Word file; for PDF, an opinion plus an annotated PDF; for plain text, an opinion. The last 20 reviews are kept locally, and clicking a record reopens that exact review session
- **Legal knowledge base**: over 1.2 million measured files across 17 catalog categories — statutes, administrative regulations, judicial interpretations, local regulations, judicial cases, and more — including over 1 million entries in the local-regulations category. The search service and roughly 8.7 GB corpus ship with the deployment; see the [Deployment Guide](./deploy/DEPLOY.md) for mount requirements
  - Three search scopes (statutes & regulations / judicial cases / legislative materials) with catalog filters, paging, and keyword-highlighted excerpts; the reader offers one-click citation copy, version information (current status, effective date, official source), and continuation reading for very long documents
- **Common tools**: 8 calculators that run entirely on the local machine, with no network access or uploads, so case numbers never leave the computer — court fees (including half-fee and winning-party allocation), delayed-performance interest, severance pay (N / N+1 / 2N with cap determination), contingency-fee ceilings (with warnings for case types where contingency fees are prohibited), payment appropriation with installment-by-installment offset details, breach-liability estimation (deposit forfeiture and liquidated-damages adjustment thresholds), agreed-rate interest, and amount-in-words conversion. Every result includes step-by-step calculations for human review; items whose rules may shift with policy (such as floating rates) are deliberately omitted
- **Experts and knowledge service**: 17 built-in legal experts and 4 teams covering contracts, corporate equity, M&A, employment, data and AI compliance, intellectual property, commercial litigation, and family/civil disputes. The knowledge base is served by a search service bundled with the system

![Contract review deliverable: item-by-item findings with risk grading on the left, annotated PDF preview on the right](./docs/website/assets/screenshots/法律工作台-合同审查-交付结果.png)

![Legal knowledge-base search results: keyword-highlighted excerpts, result grouping, and elapsed search time](./docs/website/assets/screenshots/法律工作台-法律知识库-检索结果.png)

## Roadmap and Known Limits

### Custom Workbenches (planned, not yet available)

**Boundless Horizons · Custom Workbenches** targets scenarios beyond medical and legal (nursing quality control, research follow-ups, procurement compliance, customer-service tickets, and more). The goal is letting an organization assemble its own workbench without writing code: define the collection form, choose the responsible experts and skills, specify the deliverable, and publish to the sidebar in one click. At publish time you configure usage and management permissions; the new workbench's file area, conversations, and memory are isolated by default, and form/process changes are versioned and rollback-able. This capability is still under construction and will ship gradually across releases; it is not available in the current version.

### Known Limits

- The project is currently in **beta**
- Working-environment isolation currently depends on Linux; macOS is recommended for development and debugging only
- Registration and password recovery are unavailable until an email service is configured; the first administrator is created through the environment-variable bootstrap described above
- Office and research scenarios are currently provided as general AI-assistant capabilities, with no dedicated workbenches yet
- The built-in knowledge base currently covers the Legal Knowledge Base and platform documentation search; a fuller knowledge-base capability remains on the roadmap

## Architecture and Documentation

The system is organized into five layers — interface → orchestration → runtime → engine → data definition — with each layer depending only on the one below. Business domains such as Medical and Legal are packaged independently and can be trimmed per organization. The service core is stateless and supports active-active multi-replica deployment with failover. The task sandbox has two implementations: a containerized Runtime-Agent for single-node all-in-one deployment, and process-level bubblewrap for the multi-worker production form.

Tech stack: backend Python 3.12 + FastAPI + SQLAlchemy + Redis + LiteLLM + MCP; frontend React + TypeScript + Vite; storage PostgreSQL (VectorChord) + Redis; deployment Docker Compose + Nginx. JSON logs, Prometheus metrics, and OpenTelemetry tracing can plug into the organization's existing monitoring stack.

[![PrismClaw five-layer architecture and single-run lifecycle](./docs/website/assets/readme/architecture.png)](./docs/architecture/diagrams/system-architecture.html)

<p align="center"><sub>Click the diagram to open the <a href="./docs/architecture/diagrams/system-architecture.html">interactive architecture diagram</a></sub></p>

| Document | Contents |
| --- | --- |
| [Architecture Guide](./docs/architecture/architecture-prismclaw.md) | Full technical details and technology choices |
| [Interactive Architecture Diagram](./docs/architecture/diagrams/system-architecture.html) | Five-layer architecture, data flow, and single-run lifecycle |
| [Module Designs](./docs/architecture/modules/) | Deep designs for the execution engine, expert system, skill system, memory, sandbox security, and more |
| [Deployment Guide](./deploy/DEPLOY.md) | Deployment commands, configuration, ports, backups, trimming, and troubleshooting |

## Community and Security

- Found a bug or have an idea? Open an [Issue](https://github.com/JsonShare/PrismClaw/issues)
- Want to contribute? Start with [CONTRIBUTING.md](./CONTRIBUTING.md)
- Security vulnerabilities: do not disclose them in public Issues; report them privately as described in [SECURITY.md](./SECURITY.md)
- Maintained by [JsonShare](https://github.com/JsonShare)

## License

[MIT](./LICENSE)

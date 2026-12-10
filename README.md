<div align="center">

<img src="./docs/website/assets/readme/logo.png" width="96" alt="PrismClaw" />

# PrismClaw — Enterprise Private-Deployment AI Agent Platform

**B/S architecture · Data never leaves your domain · Tasks end in files**

[![License](https://img.shields.io/badge/license-MIT-2C59BC.svg?style=flat-square)](./LICENSE)
[![Status](https://img.shields.io/badge/status-beta-f59e0b.svg?style=flat-square)](#6-deployment-and-daily-use)

**English** · [简体中文](./README.zh-CN.md)

</div>

PrismClaw is an **AI Agent platform for private, in-house deployment**, built on a B/S architecture: the whole system runs on servers inside your organization, and employees simply open a browser — no client installation required.

> ### Conversation is the process. The deliverable is the point.
> When a task is done, what you receive is a file that can be signed, stamped, and archived — not a chat transcript. Your data never leaves the organization's walls.

It is built for every organization where "data cannot leave the premises, yet AI must do real work" — hospitals, law firms, and internal enterprise teams. Two domain workbenches are in deep development today: the **Medical Workbench** and the **Legal Workbench**. With **Boundless Horizons (星辰大海) · Custom Workbenches**, organizations can also assemble their own workbenches around their own business scenarios. A full general-purpose AI assistant is included as well.

> This document sticks to business language. Technical details live in the [Architecture Guide](./docs/architecture/architecture-prismclaw.md) and the [Deployment Guide](./deploy/DEPLOY.md). **All screenshots below come from a real running system**, and all deliverables are real task outputs.

---

## 1. Core System

| ![New task home](./docs/website/assets/screenshots/核心系统-新任务-首页.png) |
| --- |
| <p align="center"><sub>New task home · State what you need, and the AI picks up the job</sub></p> |

| ![Running](./docs/website/assets/screenshots/核心系统-新任务-执行中.png) | ![Delivered](./docs/website/assets/screenshots/核心系统-新任务-交付结果.png) |
| --- | --- |
| <p align="center"><sub>Running · Every step of the work is visible</sub></p> | <p align="center"><sub>Delivered · Preview and download the document on the right</sub></p> |

### 1.1 Three Design Bottom Lines

**Data never leaves your domain**
The system can run entirely inside the organization's intranet without connecting to any external AI service. While executing tasks, the AI can work in a "disconnected mode," and everything it produces passes a sensitive-information check before it leaves — patient-privacy content is blocked automatically.

**Works in the browser, nothing to install**
No client to install; computers and phones share the same accounts. What features the organization enables is decided centrally by administrators — employees never see, and never touch, any settings.

**Delivers files, not answers**
The AI's work ends in files: reports, legal documents, spreadsheets, presentations — ready to sign, stamp, and archive. Every file change leaves a record that can be audited and reverted with one click.

### 1.2 Capability Overview

| Capability | What it means |
| --- | --- |
| Task execution | The AI works through a complete "take the job — do the job — hand over the job" flow. Complex tasks are decomposed automatically, multiple AI assistants can work in parallel when needed, and very long tasks are summarized on the fly so no context is lost |
| Expert system | 39 built-in "AI expert packs": 18 medical (16 experts + 2 teams) and 21 legal (17 experts + 4 teams). Every session is owned end-to-end by one expert or one expert team |
| Skills | 12 built-in skills, all centered on file production: Word reports, Excel workbooks, presentations, financial models, academic papers, data dashboards, PDF, and more |
| External tool access | Connect the organization's own external tool services; a legal-search and a web-search service ship out of the box. Access is controlled centrally by administrators |
| Memory | Four memory layers: the ongoing conversation, confirmed facts, established procedures, and archived history. The system tidies memory automatically during idle time, so it never gets messier with use |
| Scheduled tasks | Supports arrangements like "send me last week's contract-review summary every Monday morning" |
| How it's used | Web-based conversation; content survives disconnects and page refreshes. Existing in-house systems can integrate with the platform directly |
| Multi-user | One deployment serves many employees, each with their own file area, sessions, and memory — fully isolated from one another |

| ![Experts & skills](./docs/website/assets/screenshots/核心系统-专家技能.png) | ![Scheduled tasks](./docs/website/assets/screenshots/核心系统-定时任务.png) |
| --- | --- |
| <p align="center"><sub>Experts & skills · Expert packs and built-in skills at a glance</sub></p> | <p align="center"><sub>Scheduled tasks · Hand routine, recurring work to the system</sub></p> |

| ![My files](./docs/website/assets/screenshots/核心系统-我的文件.png) |
| --- |
| <p align="center"><sub>My files · A private file area per employee, deliverables archived in one place</sub></p> |

### 1.3 Safety Guarantees

- **The working AI is isolated from the outside**: it can be set to "fully disconnected," and restricted to designated file areas only
- **Sensitive information cannot escape**: content is checked automatically before it leaves; patient-privacy content is intercepted by rule, and anything involving personal sensitive data requires the person's explicit consent
- **Files are invisible across users**: each employee can access only their own file area; unauthorized access is denied outright
- **External tools are controlled**: connected tools may reach only approved addresses — anything beyond that is refused
- **Better to refuse than to fail**: when safety conditions are not met, the system stops instead of limping along; emergencies have a one-click kill switch
- **File changes are traceable**: every file is snapshotted before modification, and mistakes can always be rolled back
- **Login and access protection**: unified sign-in with automatic rate limiting against abuse

---

## 2. Medical Workbench

Switch to the Medical Workbench in the sidebar ("Clinical Business" group); it currently offers two dedicated pages.

### 2.1 Medical Translation

For Chinese–English translation of medical records, study protocols, and follow-up materials.

- **Chinese ↔ English**: choose English or Chinese as the target; the source language is detected automatically, including mixed-language text
- **Multi-format input**: pasted text + file upload (images, PDF, Word, Excel, text; single file up to 50MB), drag-and-drop supported
- **Scenario templates**: four one-click cards — "heart-failure follow-up summary into structured English," "research protocol English-to-Chinese (must/may distinguished)," "follow-up curve captions," "clinic visit reminder into patient-friendly English"
- **Deliverables**: inline translation for pasted text by default; uploaded files or an explicit format request produce the requested bilingual file. A glossary is added only when useful or requested

| ![Medical translation](./docs/website/assets/screenshots/医疗工作台-医学翻译.png) |
| --- |
| <p align="center"><sub>Medical translation · Language direction + multi-format upload + one-click scenario templates</sub></p> |

| ![Translation delivered](./docs/website/assets/screenshots/医疗工作台-医学翻译-交付结果.png) | ![PDF output](./docs/website/assets/screenshots/医疗工作台-医学翻译-PDF成品.png) |
| --- | --- |
| <p align="center"><sub>Delivered · Bilingual PDF archived in the session</sub></p> | <p align="center"><sub>PDF output · Visit reminder, paragraph-by-paragraph bilingual</sub></p> |

### 2.2 Smart Records

For consolidating discharge summaries, lab reports, imaging, and pathology reports.

- **Input**: upload medical documents, or paste report text directly
- **Deliverables**: with uploaded materials, the requested panoramic HTML record, timeline, MDT view, or medication block; pasted text defaults to a structured inline result. Missing facts stay unconfirmed and conflicts are preserved

| ![Smart records](./docs/website/assets/screenshots/医疗工作台-智能病历.png) |
| --- |
| <p align="center"><sub>Smart records · Upload documents or paste report text to begin</sub></p> |

| ![Records delivered](./docs/website/assets/screenshots/医疗工作台-智能病历-交付结果.png) | ![Panoramic record](./docs/website/assets/screenshots/医疗工作台-智能病历-全景病历成品.png) |
| --- | --- |
| <p align="center"><sub>Delivered · Consolidated record summary, item by item</sub></p> | <p align="center"><sub>Panoramic record · One-page web view, every fact traceable</sub></p> |

### 2.3 Medical Experts & Quality Assurance

16 built-in medical experts — record consolidation, medical translation, case analysis, medication safety, patient education, medical evidence, clinical research, and more — plus two expert teams for medical-record quality and clinical research. Only the two shipped product pages (smart records and medical translation) are enabled by default; the remaining packs stay disabled until their real-sample acceptance is complete.

### 2.4 Boundary Statement

> The PrismClaw Medical Workbench **does not replace hospital information systems, does not output diagnostic conclusions, and does not silently execute sensitive operations**. It is an AI assistant for clinical documentation and information; all output must be reviewed by qualified professionals before use.

---

## 3. Legal Workbench

Switch to the Legal Workbench in the sidebar ("Legal Business" group); it offers four dedicated pages.

### 3.1 Document Drafting

- **Two modes**: traditional documents (25 preset templates) and element-based (organized by case type)
- **Traditional documents**: covers first-instance / second-instance / retrial / enforcement / client / preservation documents — civil complaints, statements of defense, representation opinions, counterclaims, administrative complaints, private criminal prosecutions, jurisdiction objections, appeals, retrial applications, enforcement applications, attorney letters, legal opinions, and more — 25 types in total. After picking one, the main area becomes "natural language + fill-in-the-blanks": every blank must be filled before submission, and the system tells you exactly how many key details are still missing
- **Element-based**: pick a "cause of action × document type" combination (civil/commercial / enforcement / criminal), then simply describe the case
- **Free drafting**: no template at all — just describe the case. This is a first-class usage, not a fallback
- **Deliverables**: Word document + supporting evidence checklist

| ![Document drafting](./docs/website/assets/screenshots/法律工作台-文书起草.png) |
| --- |
| <p align="center"><sub>Document drafting · Traditional / element-based modes, 25 document cards</sub></p> |

| ![Drafting delivered](./docs/website/assets/screenshots/法律工作台-文书起草-交付结果.png) |
| --- |
| <p align="center"><sub>Delivered · A civil complaint finalized in the document editor (versioned, exportable to Word)</sub></p> |

### 3.2 Contract Review

- **Three input channels**: upload Word / PDF (≤50MB), or paste the full contract text (up to 200,000 characters)
- **Four review parameters**: your side (Party A / Party B / neutral), review strictness (lenient / standard / strict), contract type (sales, services, lease, equity transfer, non-disclosure agreements, technical services, subscription, construction, franchising, procurement, and more), and the reviewer's signature
- **Deliverables depend on the input**: Word contract → review opinion + revised Word; PDF contract → review opinion + annotated PDF; plain text → review opinion
- **Submission history**: the last 20 reviews are kept locally; clicking a record reopens the exact session of that review

| ![Contract review](./docs/website/assets/screenshots/法律工作台-合同审查.png) |
| --- |
| <p align="center"><sub>Contract review · Side, strictness, and contract type in three steps</sub></p> |

| ![Review delivered](./docs/website/assets/screenshots/法律工作台-合同审查-交付结果.png) |
| --- |
| <p align="center"><sub>Delivered · Findings and revision suggestions, item by item and risk-graded</sub></p> |

### 3.3 Legal Knowledge Base

Measured at **1,231,353 files**, spanning 17 catalog categories — statutes, administrative regulations, judicial interpretations, local regulations, judicial cases, and more (the "local regulations" category alone holds over 1.04 million entries).

- **Three search scopes**: statutes & regulations / judicial cases / legislative materials, with catalog filtering and paging
- **Search experience**: live progress while searching; results come with keyword-highlighted excerpts; opening a hit shows the standard citation (one-click copy), version information (current status, effective date, official source), and continuation reading for very long documents
- **Search speed**: common searches return in seconds — far faster than hunting through raw files

| ![Legal knowledge base](./docs/website/assets/screenshots/法律工作台-法律知识库.png) |
| --- |
| <p align="center"><sub>Legal knowledge base · Three search scopes: statutes, cases, legislative materials</sub></p> |

| ![Search results](./docs/website/assets/screenshots/法律工作台-法律知识库-检索结果.png) |
| --- |
| <p align="center"><sub>Search results · Keyword-highlighted excerpts; common searches return in seconds</sub></p> |

| ![Original text reader](./docs/website/assets/screenshots/法律工作台-法律知识库-原文阅读器.png) |
| --- |
| <p align="center"><sub>Original text reader · Provision text, standard citations, and version information</sub></p> |

### 3.4 Common Tools

8 calculators that **run entirely on your machine** — no network, no upload; case numbers never leave the computer:

Court-fee calculation (incl. half-fee and winning-party allocation), deferred-performance interest, severance pay (N / N+1 / 2N, incl. cap determination), contingency-fee ceiling (incl. warnings for case types where contingency fees are prohibited), payment allocation (payment-by-payment offset details across installments), breach-liability estimation (deposit forfeiture / liquidated-damages adjustment thresholds), agreed-rate interest, and amount-in-words conversion.

Every result comes with a **step-by-step calculation** for human verification. Items whose rules may shift with policy (such as floating rates) are deliberately not provided — better to omit than to err.

| ![Common tools](./docs/website/assets/screenshots/法律工作台-常用工具.png) |
| --- |
| <p align="center"><sub>Common tools · 8 on-machine calculators; better to omit than to err</sub></p> |

| ![Severance calculator](./docs/website/assets/screenshots/法律工作台-常用工具-补偿金计算.png) |
| --- |
| <p align="center"><sub>Calculation result · N+1 severance with a step-by-step breakdown for review</sub></p> |

### 3.5 Legal Experts & Knowledge Service

17 built-in legal experts — covering contracts, corporate equity, M&A, employment, data and AI compliance, intellectual property, commercial disputes, family and civil disputes, legal research, reasoning and drafting — plus four self-contained legal teams for corporate operations, personal disputes, commercial litigation and M&A diligence. The legal knowledge base is served by a search service bundled with the system (corpus ≈ 8.7GB, in place with the deployment).

---

## 4. Boundless Horizons (星辰大海) — Custom Workbenches

The Medical and Legal Workbenches are carefully polished showcases. But real organizations have far more scenarios — nursing quality control, research follow-ups, procurement compliance, customer-service tickets… **Boundless Horizons** lets an organization assemble these scenarios into its own workbenches, without writing code.

### 4.1 Build a Workbench in Four Steps

1. **Define the form**: design the entry page like a questionnaire — what materials to collect, which fields to fill, which files to upload
2. **Pick the expert**: choose which AI expert owns the workbench, which skills it uses, and how it works
3. **Define the deliverable**: spell out what must be handed over — a report, a ledger, a checklist, or a document package
4. **Publish the menu**: administrators publish with one click, and the new workbench appears in employees' sidebars — ready to use, just like Medical and Legal

### 4.2 What the Platform Manages for You

- **Permissions**: who can use it and who can manage it, set at publish time
- **Isolation**: the new workbench's file area, sessions, and memory are independent by default, never interfering with existing business
- **Versions**: form and process changes are all recorded; a bad release can be rolled back anytime
- **Trimming**: unneeded workbenches can be taken offline at any time — the menu is clean again instantly

### 4.3 In One Sentence

> Medical and Legal are model apartments we built for you; Boundless Horizons hands you the blueprints to the whole building.

> Note: Boundless Horizons is a platform expansion direction and will roll out gradually across releases.

---

## 5. Architecture

> This chapter covers the ideas only. Full technical details: [Architecture Guide](./docs/architecture/architecture-prismclaw.md); 16 in-depth module designs: [docs/architecture/modules/](./docs/architecture/modules/); interactive architecture diagram: [system-architecture.html](./docs/architecture/diagrams/system-architecture.html).

### 5.1 Clear Layers, Clear Responsibilities

Internally the system is layered as "interface → orchestration → runtime → engine → data definition." Each layer does only its own job and only calls downward, so changing any one layer never drags the others along. Business modules such as Medical and Legal are packaged independently, so an organization can receive just the businesses it needs.

### 5.2 Key Design Ideas

| Idea | What it means |
| --- | --- |
| Conversations are reproducible | Every step is fully recorded; after a disconnect, a refresh, or a device change, the scene is restored exactly |
| Services scale out | The service core keeps no state, so multiple copies can run as mutual hot backups with seamless failover |
| Isolated working environments | The AI's task-execution environment is isolated from the main system, configurable from "controlled networking" down to "fully disconnected" |
| Memory is governed | Memory is not a dump: writes are reviewed, stale entries are tidied, and updates are verified first — so memory never rots with use |
| Trim per organization | Business modules can be trimmed at packaging time; only what the organization needs is delivered |
| Unified document styling | Documents produced by the system follow one unified styling standard — one standard, shared by the whole system |

### 5.3 Technology Foundation

- Server, web, and mobile all use mature mainstream technology stacks, fully open-source components, no closed-source black boxes
- Supports popular observability practices: logs, metrics, and traces can plug into the organization's existing monitoring
- Full technology choices and versions are in the Architecture Guide

### 5.4 Engineering Quality

- Extensive automated test coverage (including real-environment integration tests) plus automated web acceptance
- Continuous regression checks on expert output in continuous integration: identity consistency, prompt conventions, output standards
- 16 in-depth module design documents maintained in the repository; every architecture decision is traceable

---

## 6. Deployment and Daily Use

### 6.1 Deployment

- **Single-node deployment**: one deployment flow brings up every service — web, server, database, cache, AI execution environment, and external tool services
- **Multi-node / multi-service deployment**: run multiple service copies as mutual backups, with no-downtime upgrades
- **Trim on demand**: keep only the business modules the organization needs at packaging time

For deployment commands, configuration, and checklists, see the **[Deployment Guide](./deploy/DEPLOY.md)**.

### 6.2 Daily Operations

- Backups are built in: the database is backed up on a schedule, the last 7 days are retained, and uploads to the organization's own storage are optional
- One-scan health checks for external tool services
- The full operations manual is in the [Deployment Guide](./deploy/DEPLOY.md)

### 6.3 Current Limitations — An Honest Statement

- The project is in **beta**
- Isolation of working environments currently depends on Linux; macOS is recommended for development and debugging only
- Registration and password reset are unavailable until an email service is configured
- Office and research scenarios run as general AI assistant capabilities with no dedicated workbench yet — "an entry point is not a finished workbench" is an honesty standard this project sets for itself
- A fuller built-in knowledge base is planned; today's knowledge retrieval covers the Legal Knowledge Base and document search

---

## Documentation Map

| Document | Contents |
| --- | --- |
| [Architecture Guide](./docs/architecture/architecture-prismclaw.md) | Full technical details and technology choices |
| [Interactive Architecture Diagram](./docs/architecture/diagrams/system-architecture.html) | Five-layer architecture and data-flow diagram |
| [Module Designs (16)](./docs/architecture/modules/) | Deep design of execution engine, memory, safety, and more |
| [Deployment Guide](./deploy/DEPLOY.md) | Deployment commands, configuration, ports, and operations |

## Who Is Behind It

PrismClaw is maintained by [JsonShare](https://github.com/JsonShare), with the goal of giving enterprises Agent infrastructure that can truly land in production and run for the long haul — not another demo. The Medical domain is fully open-sourced as the reference implementation; new domains follow the same layering and integration approach.

- Found an issue or have an idea: open an [Issue](https://github.com/JsonShare/PrismClaw/issues)
- Want to contribute: start with [CONTRIBUTING.md](./CONTRIBUTING.md)
- Security vulnerabilities: please do not disclose publicly; see [SECURITY.md](./SECURITY.md) for how to report

## License

[MIT](./LICENSE)

# ReqBot documentation

New here? Start with [Getting started](GETTING_STARTED.md): it takes you from
nothing to your first search. These guides describe the implementation in this
repository; use the documentation from your deployed Git revision when versions
differ.

## User and integration guides

| Guide | Contents |
|---|---|
| [Getting started](GETTING_STARTED.md) | Step-by-step first run: Ollama, install, first PDF, first search. |
| [Deployment](DEPLOYMENT.md) | Every install variant: Docker, source, extras, networking, and offline preparation. |
| [Architecture](ARCHITECTURE.md) | Document-to-requirement flow, retrieval, validation, and component ownership. |
| [Logic diagrams](diagrams/README.md) | What the pipeline and the checklist do today, one diagram per stage, with the real rejection labels and thresholds. |
| [Pipeline redesign plan](PIPELINE_REDESIGN_PLAN.md) | Where the pipeline is going: root, anchor and explained layers, steps named by job. Partly built; its status table says which steps. |
| [Web UI parity plan](WEB_UI_PARITY_PLAN.md) | Who sees what (reader and admin), a network MCP service, and running ingest, draft questions and rebuild from the browser: roles, the job service, admin uploads, a runner on another machine. A plan; none of it is built. |
| [Hostile PDF intake plan](HOSTILE_PDF_INTAKE_PLAN.md) | Defending against PDFs from outside: the design, decisions and build order. Built except customer separation; the finished behavior is in Architecture, Deployment and Operations. |
| [Public checklist plan](PUBLIC_CHECKLIST_PLAN.md) | A PDF in, an Excel checklist out, nothing kept: the design and build order. Built except the gateway page; the finished behavior is in API, Architecture, Deployment and Operations. |
| [Configuration](CONFIGURATION.md) | Defaults, precedence, environment variables, and model changes. |
| [Connecting AI tools](AI_TOOLS.md) | MCP setup, subprocess configuration, tools, and troubleshooting. |
| [Connecting an AI tool through your sign-in](CONNECTING_AI_TOOLS.md) | Let ChatGPT, Claude, Gemini or your own platform search the library, read-only, behind your company sign-in (optional bundle). |
| [CLI reference](CLI.md) | Every public subcommand and its options. |
| [API reference](API.md) | HTTP endpoints, request fields, response envelopes, exports, and errors. |
| [Operations](OPERATIONS.md) | Health checks, resume, backup/restore, reindex, and troubleshooting. |
| [Profiles](PROFILES.md) | Domain profile schema and current limitations. |
| [Document styles](DOCUMENT_STYLES.md) | Per-document-type numbering rules: what each style does, how one is chosen automatically, how it is recorded, how to apply it. |
| [Measured quality](QUALITY.md) | Recall, precision, and citation figures with their sources and limits, and what has not been measured. |

## Development and planning

- [Developer architecture reference](../ARCHITECTURE.md): package map and import
  boundaries for code contributors.
- [Contributing](../CONTRIBUTING.md): contribution process, licensing, and code
  standards.
- [Product requirements](PRODUCT_PRD.md): product direction.
- [Future improvements](TODO_future_improvements.txt): engineering backlog.
- `PHASE*_REQUIREMENTS.md` files: work-package plans and measured outcomes for the current phase.
- [Archive](../archive/): earlier phases' plans and measured outcomes (Phases 10 to 45), and retired approaches.

Planning documents can describe proposed behavior. The user guides describe
available behavior; a future work package is not an installation instruction.

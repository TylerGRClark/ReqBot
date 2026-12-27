# ReqBot documentation

New here? Start with [Getting started](GETTING_STARTED.md): it takes you from
nothing to your first search. These guides describe the implementation in this
repository; use the documentation from your deployed Git revision when versions
differ.

## User and integration guides

| Guide | Contents |
|---|---|
| [Getting started](GETTING_STARTED.md) | Step-by-step first run: Ollama, install, first PDF, first search. |
| [Deployment](DEPLOYMENT.md) | Every install variant: Podman containers, source, extras, networking, and offline preparation. |
| [Architecture](ARCHITECTURE.md) | Document-to-requirement flow, retrieval, validation, and component ownership. |
| [Logic diagrams](diagrams/README.md) | What the pipeline and the checklist do today, one diagram per stage, with the real rejection labels and thresholds. |
| [Configuration](CONFIGURATION.md) | Defaults, precedence, environment variables, and model changes. |
| [Connecting AI tools](AI_TOOLS.md) | MCP setup, subprocess configuration, tools, and troubleshooting. |
| [Connecting an AI tool through your sign-in](CONNECTING_AI_TOOLS.md) | Let ChatGPT, Claude, Gemini or your own platform search the library, read-only, behind your company sign-in (optional bundle). |
| [CLI reference](CLI.md) | Every public subcommand and its options. |
| [API reference](API.md) | HTTP endpoints, request fields, response envelopes, exports, and errors. |
| [Operations](OPERATIONS.md) | Health checks, resume, backup/restore, reindex, and troubleshooting. |
| [Profiles](PROFILES.md) | Domain profile schema and current limitations. |
| [Document styles](DOCUMENT_STYLES.md) | Per-document-type numbering rules: what each style does, how one is chosen automatically, how it is recorded, how to apply it. |
| [Measured quality](QUALITY.md) | Recall, precision, and citation figures with their sources and limits, and what has not been measured. |

## For contributors

- [Developer architecture reference](../ARCHITECTURE.md): package map and import
  boundaries for code contributors.
- [Contributing](../CONTRIBUTING.md): contribution process, licensing, and code
  standards.
- [Plans and engineering notes](plans/README.md): design plans, the backlog and
  the review process. They can describe things that are not built.
- [Archive](../archive/): finished phases and retired approaches.

The guides above describe available behavior. A plan is not an installation
instruction.

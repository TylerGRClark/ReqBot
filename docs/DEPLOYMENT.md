# Deployment guide

[Documentation index](README.md) · [Configuration](CONFIGURATION.md) · [Operations](OPERATIONS.md)

This guide is the reference for every install variant. If you are setting up
ReqBot for the first time, follow [Getting started](GETTING_STARTED.md) instead,
which walks one path end to end.

Choose containers for a packaged CLI/API/GUI, or a source install for development
and direct pipeline access. Both use the same Python package. The commands below
use a POSIX shell; replace example PDF paths and service URLs with your own.

## Prerequisites and models

ReqBot needs reachable Qdrant and Ollama services. The example Compose file
starts Qdrant; it points at an existing Ollama instance. A source install does
not start either service.

Install Ollama from <https://ollama.com/download> (or run it as a container).
On the Ollama host, pull the default embedding and extraction/enrichment/rewrite
models:

```bash
ollama pull nomic-embed-text
ollama pull llama3.1:8b-instruct-q4_K_M
ollama list
```

By default requirement finding uses the same model (`extraction_model` falls back to `default_model`). A larger model finds cleaner rows: see [Measured quality](QUALITY.md) and the `extraction_model` setting in [Configuration](CONFIGURATION.md).

For local generated answers, also pull `qwen2.5:14b`, or configure a synthesis
model that fits your hardware. You can begin with synthesis disabled.

The required RAM/VRAM and ingest speed depend on selected models, PDF complexity,
and hardware. Docling parsing can run on CPU; Ollama acceleration is configured
on the Ollama host. Installing Python dependencies does not install Ollama
models or populate every parsing/tokenizer/model cache.

## Container installation (Podman)

Podman is the supported way to run ReqBot in containers. Every change is tested
with Podman on Ubuntu, and it has been run on Red Hat Enterprise Linux 9.9 with
SELinux enforcing, FIPS mode on and the DISA STIG profile applied. Docker is
checked at each release (see [Using Docker instead](#using-docker-instead)).

Install Podman and the Docker Compose program, which `podman compose` runs for
you, then turn on the Podman socket:

```bash
# Red Hat: Compose is not in Red Hat's packages. Take the Linux program from
# https://github.com/docker/compose/releases and check its published checksum.
sudo dnf install podman
sudo install -D -m 755 docker-compose-linux-x86_64 /usr/libexec/docker/cli-plugins/docker-compose

# Ubuntu
sudo apt install podman docker-compose-v2

# Both
sudo systemctl enable --now podman.socket
sudo systemctl enable podman-restart.service   # start ReqBot again after a reboot
```

ReqBot coming back by itself after a reboot has been checked on Red Hat. Ubuntu's
older Podman may not do it; restart the server once and look.

The commands in this guide use `sudo`: ReqBot has been tested with Podman running
as root, not rootless.

**Space to build.** An update builds the new image while the old one is still
there, so keep that room free for updates too. Allow about 30 GB free under `/var`, and at least
15 GB free in `/var/tmp` while building. Hardened servers often give `/var/tmp`
its own small area (2 GB under the STIG layout), and the build then stops with
`no space left on device`. Enlarge it, or lend it room on `/var` for the build:

```bash
sudo mkdir -p /var/lib/containers/tmp
sudo chmod 1777 /var/lib/containers/tmp
sudo chcon -t tmp_t /var/lib/containers/tmp   # hosts with SELinux only
sudo mount --bind /var/lib/containers/tmp /var/tmp
# ... build ...
sudo umount /var/tmp
```

Then clone and prepare the example:

```bash
git clone https://github.com/TylerGRClark/ReqBot.git
cd ReqBot
cp docker-compose.example.yml docker-compose.yml
```

Before starting, edit `docker-compose.yml`:

- The included Qdrant service needs no setting. For a database on another machine, see [A database on another machine](CONFIGURATION.md#a-database-on-another-machine).
- Set `REQBOT_OLLAMA_URL` to an Ollama URL reachable **from the container**.
  The example uses `http://host.docker.internal:11434` and adds a host-gateway
  mapping. On Linux, a container reaches the host over the container network, and
  Ollama listens only on loopback by default, so the connection is refused.
  Either set `OLLAMA_HOST=0.0.0.0:11434` for the host's Ollama service (it has
  no authentication, so restrict the port with a firewall) or use the Compose
  `ollama` service below.
- For a first retrieval-only setup, add
  `REQBOT_SYNTHESIS_BACKEND: "none"` under the ReqBot service's environment.
  This avoids needing the synthesis model.

The example's commented Ollama service is an alternative; enabling it requires
setting the ReqBot Ollama URL to `http://ollama:11434` and preparing its models.
GPU passthrough depends on your host and container runtime.

```bash
sudo podman compose config
sudo podman compose up -d --build
sudo podman compose logs --tail=50 reqbot
sudo podman compose exec reqbot reqbot status
```

The image is built on Red Hat's free UBI 9 Python base. The build installs the
Python package, compiles an image library without its video and display parts
(so the first build takes noticeably longer), and builds the frontend inside a
Node build stage. The host does not need Python
or Node. CI builds this image and parses a test PDF inside it, though it does not
run a full ingest, because there is no Ollama in CI. The default GUI is at
`http://127.0.0.1:8000`; API documentation is at
`http://127.0.0.1:8000/api-docs`.

### Passwords made for your install

The first start makes a random database key and, for the optional front door, a
random connector code. They are different on every install and there is nothing
to type. The bundled database then answers only with its key, including on
`127.0.0.1:6333`. If you use that port yourself (the dashboard, a backup script,
a source install sharing the database), read the key with:

```bash
sudo podman compose exec reqbot cat /run/reqbot-db/key
```

and send it as the `api-key` header.

The bundled database also answers only over TLS, with a certificate made for
your install, so the address is `https://127.0.0.1:6333`. To check the
certificate from the host, copy it out and point your tool at it (for a source
install, set `REQBOT_QDRANT_CA` to that file and use `https://localhost:6333`):

```bash
sudo podman compose exec -T reqbot cat /run/reqbot-db-ca/cert.pem > reqbot-db.pem
```

**Updating an existing install:** rebuild as usual (`up -d --build`). The one
change to make is in anything of your own that calls port 6333: switch it from
`http` to `https`. To replace a secret, stop everything (`sudo podman compose --profile
connect down`), remove its volume (`sudo podman volume ls` shows the name ending
in `db-key`, `db-read-key` or `connect-code`; for the database certificate, remove
both `db-tls` and `db-ca`) and start again. The certificate renews itself at a
start within 90 days of running out. `db-read-key` is a
second database key that can only read; the AI-tool connector gets that one. The stored documents are not
affected. A database you run elsewhere keeps using `REQBOT_QDRANT_API_KEY`.

### Graphics cards

None is required. What a card can speed up depends on its maker:

- **Language models (Ollama):** Ollama runs outside ReqBot and supports NVIDIA,
  many AMD and, through Vulkan, Intel cards. See
  [Ollama's GPU page](https://docs.ollama.com/gpu) for models and drivers.
- **Reading PDFs (Docling) and the optional re-ranker:** speeding these up needs
  an NVIDIA card. Without one they run on the processor. Uploads read in the
  sealed container always use the processor.

The container image includes NVIDIA's libraries (about 4 GB) so that no separate
build is needed; they sit unused on other hardware. The project has not tested
AMD or Intel cards.

### Hardened Red Hat servers

ReqBot has been run on Red Hat Enterprise Linux 9.9 with SELinux enforcing,
FIPS mode on, the DISA STIG profile applied and application allow-listing
(fapolicyd, deny by default) on. That is a test machine, not an assessment of
yours, and two things need attention:

- **Allow-listing stops Podman from starting any container**, with or without
  ReqBot. Podman's runtime (`crun`) copies itself into memory before it starts a
  container, so that a container cannot overwrite it, and allow-listing refuses a
  program that has no file behind it. Red Hat's support article
  [7072618](https://access.redhat.com/solutions/7072618) (sign-in needed) gets
  past this by turning off fapolicyd's `ld_so` rule for the whole server. Both
  ways below keep that rule. Have your security officer approve the one you use.

  **Recommended: make the runtime's file read-only.** `crun` does not copy itself
  when its file cannot be written to, so it keeps that protection and needs no
  allow rules:

  ```bash
  echo '/usr/bin/crun /usr/bin/crun none bind,ro,nodev,nosuid 0 0' | sudo tee -a /etc/fstab
  sudo systemctl daemon-reload
  sudo mount /usr/bin/crun
  ```

  It stays in place after a restart. **Updating `crun` needs it unlocked first.**
  An update attempted while it is locked fails for that package and leaves the
  old one in place. Run this around any patching that may include it:

  ```bash
  sudo umount /usr/bin/crun
  sudo dnf upgrade
  sudo mount /usr/bin/crun
  ```

  **Otherwise: add allow rules.** Patching works as usual, but the rules are
  broader: they apply to any administrator program running from memory. Read what
  they allow (written at the top of the file), then:

  ```bash
  sudo install -m 644 deploy/rhel/25-podman.rules /etc/fapolicyd/rules.d/
  sudo fagenrules --load
  sudo systemctl restart fapolicyd
  ```

- **The first build needs room in `/var/tmp`** (see above).

FIPS mode: ReqBot runs with it on. The OpenSSL module in the images may be newer
than the one on Red Hat's current certificate, so do not describe the install as
FIPS validated without checking.

### Using Docker instead

The same files work with Docker Engine and Compose. Add
`REQBOT_ENGINE_SOCKET=/var/run/docker.sock` to a `.env` file next to the compose
file, and type `docker compose` wherever this guide says `sudo podman compose`
(and `docker` for `podman`). **An existing Docker install needs that `.env` line
before its next update.** Docker Desktop needs a paid subscription for government
users and for larger companies, and is not supported on Windows Server.

### Container storage and configuration

The example persists:

| Container path | Host storage | Purpose |
|---|---|---|
| `/root/documents/processed` | `./documents/processed` | Processed artifacts. |
| `/root/.config/reqbot` | Named volume `reqbot-config` | The settings file and service keys. |
| `/qdrant/storage` in Qdrant | Named volume `qdrant-storage` | Search indexes. |

Copy input PDFs into the container, or add an input-directory bind mount.
Keep the originals in your document archive.

Configuration normally comes from Compose environment variables. The example
keeps the settings folder (`/root/.config/reqbot`) in a named volume, so the file
made by `sudo podman compose exec -u reqbot reqbot reqbot init` or by the Settings page
(and any service keys made with `reqbot service-key add`) survives the container
being replaced. A brand-new install starts with that folder empty, so the app shows
"not set up yet" until someone runs setup once; nothing from any other install is
read. Model caches are not persisted. File-only remote-provider and
authority settings also need that config file. See
[Configuration](CONFIGURATION.md#settings-api-and-container-persistence).

### Container first document

```bash
# Replace the host path with a real PDF.
sudo podman compose cp /path/to/policy.pdf reqbot:/tmp/policy.pdf
sudo podman compose exec reqbot reqbot ingest /tmp/policy.pdf
sudo podman compose exec reqbot reqbot docs
sudo podman compose exec reqbot reqbot ask "What are the access control requirements?"
```

Proceed to [First document](#first-document) to inspect results and provenance.

## Source installation

Containers are the packaged way to run ReqBot, and CI exercises the image. A source
install is for development, direct pipeline access, or running the CLI directly
on a host. It needs Python 3.12 or newer and Git. Ubuntu 22.04 (Python 3.10) and
Debian 12 (Python 3.11) are too old, and `pip` stops with
`requires a different Python`; use containers there or install a newer Python first.

**System libraries.** On a minimal Debian or Ubuntu system (server images,
containers, WSL), install the libraries that Docling's OCR dependency (OpenCV)
loads when it first converts a PDF. The container image already includes them.

```bash
sudo apt install libgl1 libglib2.0-0
```

Without them, the first `reqbot ingest` fails at PDF reading (Step A) with
`libGL.so.1: cannot open shared object file` (or `libxcb.so.1`). Desktop
systems usually have these already.

Use a virtual environment so ReqBot does not modify your system Python (recent
Debian and Ubuntu refuse a plain `pip install` there):

```bash
git clone https://github.com/TylerGRClark/ReqBot.git
cd ReqBot
python3 -m venv ~/reqbot-venv
. ~/reqbot-venv/bin/activate
python --version
```

The `reqbot` command exists only while the environment is active. In a new
terminal, run `. ~/reqbot-venv/bin/activate` again, or call
`~/reqbot-venv/bin/reqbot` directly. A full install, including the dependencies
and the built web interface, used about 4 GB of disk in a clean-environment test.

If you want the GUI in the installed package, build it **before** installing:

```bash
# Requires Node 20.19+, 22.12+, or a newer supported even-numbered release, and npm.
bash build/build-frontend.sh
pip install .
```

For CLI/API-only use, omit the frontend build and run `pip install .`. A missing
frontend does not remove the HTTP API. Developers can install with
`pip install -e ".[dev]"`; the editable install reads Python source and generated
frontend files from the checkout. Contributors: the project's own development
workflow uses system Python instead of a virtual environment; see
[CONTRIBUTING.md](../CONTRIBUTING.md).

### Services for a local source install

Connect to existing services, or start a local Qdrant container:

```bash
sudo podman volume create reqbot-qdrant-storage
sudo podman run -d --name reqbot-qdrant \
  -p 127.0.0.1:6333:6333 \
  -v reqbot-qdrant-storage:/qdrant/storage \
  -e QDRANT__TELEMETRY_DISABLED=true \
  docker.io/qdrant/qdrant:v1.21.0
```

With Ollama running and models pulled, configure ReqBot:

```bash
reqbot init
reqbot status
```

Enter the reachable service URLs; choose **None** for synthesis initially.
The wizard writes `~/.config/reqbot/config.json` and tests service connections.
It does not install or start the services.

### Optional extras

Run these from the repository root, in the same activated environment:

| Install command | Adds |
|---|---|
| `pip install ".[remote]"` | Remote synthesis provider SDKs. |
| `pip install ".[mcp]"` | MCP server support: stdio for local AI clients and the HTTP door for other machines. The container image includes it. |
| `pip install ".[grounding-check]"` | MiniCheck, used only by the evaluation scripts `eval/entailment_spike.py` and `eval/threshold_sweep.py` (the pipeline's description check that used it was removed). |
| `pip install ".[rerank]"` | FlashRank reranker for programmatic/evaluation use. The supported reranker is the optional `reranker` Compose service below. |
| `pip install ".[dev]"` | Test and lint tools. |

Docling is a base dependency and the only current PDF parsing path. There is no
legacy parsing fallback or `--layout-mode` switch.

The `grounding-check` extra installs MiniCheck from the pinned Git source in
`pyproject.toml`; an unrelated PyPI package has the same name. Also prepare:

```bash
python3 -c "import nltk; nltk.download('punkt_tab')"
```

Model weights can require additional first-use downloads.

## First document

For a source install:

```bash
reqbot ingest /path/to/policy.pdf
reqbot docs
reqbot ask "What are the access control requirements?"
reqbot trace REQ-returned-id --context
```

Replace the trace ID with an actual search result. Successful ingestion writes
a run directory beneath `processed_dir` and indexes requirements plus source
chunks. Check ingestion logs, inspect the quote/page/section returned by trace,
and compare against the original PDF.

`reqbot docs` lists processed normalized artifacts; its presence alone does
not prove indexing succeeded. A search and trace exercise the Qdrant path.
Some PDFs yield no relevant results for a particular question; choose a query
whose obligation you can locate in your test PDF.

If the frontend was built, run:

```bash
reqbot serve
```

Open `http://127.0.0.1:8000`. Search, trace, comparison, evidence, library,
checklists, system status, and settings are available through the GUI.
Without a frontend build, use `/api-docs` and the CLI.

## First-run downloads and caches

Besides the Ollama models, ReqBot downloads some model files from Hugging Face
the first time it needs them, so a connected first run is the easiest way to
warm the caches:

| When | What is downloaded | Where it is cached |
|---|---|---|
| First `ingest` | Docling layout and table models (about 0.5 GB measured: `docling-project/docling-layout-heron` and `docling-project/docling-models`). | `~/.cache/huggingface` |
| First search or index | A small keyword-ranking model (`Qdrant/bm25`). | `<system temp dir>/fastembed_cache` unless `FASTEMBED_CACHE_PATH` is set. |
| First use of the `grounding-check` extra | MiniCheck weights (about 5.9 GB measured). | `~/.cache/huggingface` |

The keyword model's default location is a temporary directory, which a reboot
can clear; set `FASTEMBED_CACHE_PATH` to a persistent path if that matters. In a
container, none of these locations is mounted by the example Compose file, so
replacing the container discards them.

## Air-gapped deployment

An exported base image is only one part of an offline installation. Prepare
Ollama models, ReqBot's parsing/tokenizer/sparse-model caches, optional model
assets, configuration, and artifacts before disconnecting. The stock image
build does not exercise ingestion or retrieval to populate all those caches.

Even with warm caches, an ingest run contacts huggingface.co to check Docling's
model revision (a `GET https://huggingface.co/...` line appears in the log).
Once the caches are warm, set `HF_HUB_OFFLINE=1` in the environment of the
ReqBot process on the offline host so those lookups are not attempted. With
warm caches and that variable set, document parsing, chunking, one extraction
call, and a search all completed, and the ingest log contained no
huggingface.co requests. This was a same-machine check, not a
disconnected-network test, so keep the qualification step below.

The following is a **staging procedure**, not a claim of a tested offline
release bundle. Qualify the staged result with your PDF types and selected
extras before relying on it.

### Prepare a warmed image on a connected staging host

Use a fresh staging deployment with local services, synthesis disabled, and
non-sensitive representative PDFs. Complete the container setup above, then
exercise parsing, indexing, rewriting, keyword retrieval, and trace:

```bash
sudo podman compose cp /path/to/sample.pdf reqbot:/tmp/sample.pdf
sudo podman compose exec reqbot reqbot ingest /tmp/sample.pdf
sudo podman compose exec reqbot reqbot ask "Find requirements stated in this document"
# Substitute a requirement ID returned by the search.
sudo podman compose exec reqbot reqbot trace REQ-returned-id --context
```

Use additional samples to exercise required OCR/table paths. If deploying
optional extras, prepare their packages/resources/models and exercise them
as well; the stock Dockerfile installs base dependencies only.

Stop the ReqBot service and capture its warmed writable layer. The Compose example also starts the container wall's runner (`reqbot-wall-runner:latest`, built by `sudo podman compose up`), which the
offline host needs too:

```bash
REQBOT_STAGE_CONTAINER=$(sudo podman compose ps -q reqbot)
sudo podman compose stop reqbot
sudo podman commit "$REQBOT_STAGE_CONTAINER" reqbot:offline
sudo podman save reqbot:offline | gzip > reqbot-offline.tar.gz
sudo podman save reqbot-wall-runner:latest | gzip > wall-runner-image.tar.gz
sudo podman save reqbot-qdrant:v1.21.0 | gzip > qdrant-image.tar.gz
```

`sudo podman commit` includes the container's writable filesystem and configuration,
but **not mounted volumes**. Keep caches in the captured filesystem, or transfer
and remount them separately if staging used cache mounts. Artifacts, Qdrant data,
and Ollama model storage need separate transfer/restore when retaining a library.
Use your Ollama deployment's model-store transfer/import process and verify the
same model names exist at the destination with `ollama list`.

### Load and start on the offline host

Transfer the three image archives and the prepared Compose file. Set `REQBOT_IMAGE=reqbot:offline` (in the shell or a `.env` file next to the Compose file): that one setting points both the
ReqBot service and the wall runner's sealed containers at the transferred image. Set service URLs for the destination and retain the persistent storage mounts. Then:

```bash
gunzip -c reqbot-offline.tar.gz | sudo podman load
gunzip -c wall-runner-image.tar.gz | sudo podman load
gunzip -c qdrant-image.tar.gz | sudo podman load
sudo podman compose config
sudo podman compose up -d --no-build --pull never
sudo podman compose exec reqbot reqbot status
```

Explicitly disabling builds and pulls prevents Compose from trying to fetch
images or rebuild source. Confirm Ollama/Qdrant connectivity, then ingest a new
representative PDF, search, and trace **with external network access disabled**.
If a component requests a missing asset, prepare it on staging and repeat the
qualification. Test again after changing package versions, models, or enabled
extras; a warm cache for one configuration does not qualify every configuration.

## Reading PDFs from outside

Only needed if PDFs reach ReqBot from sources you do not control; what the layers do is in [Architecture](ARCHITECTURE.md#files-from-outside). Two switches, both off by default.

### The sealed reader (`REQBOT_SEALED_READ=1`)

1. **Models.** The sealed reader has no network, so Docling's models (about 1.3 GB) must already be on disk. You do nothing: **the container image includes them** (downloaded at build time, matched to the pinned Docling version), and on a source install ReqBot downloads them itself the first time it starts (`reqbot serve` or an ingest job), into `~/.cache/reqbot/docling-models-<version>`. Only an air-gapped host needs a step: run `docling-tools models download -o /path/to/models` on a connected host, carry the folder across, and set `DOCLING_ARTIFACTS_PATH=/path/to/models` (a read-only mount is fine).
2. Set `REQBOT_SEALED_READ=1` for the ingest process.
3. Give ingest at least 6 GB of memory (Docling used about 5 GB and four cores on a 3-page test). Do not set `REQBOT_SEALED_READ_MEMORY_MB` small.
4. Ingest one known PDF and compare with an in-process run; the document and chunks should be identical.

### The container wall (`REQBOT_SEALED_WALL_DIR`)

Adds one small always-on process, the runner (a few megabytes idle; the 5 GB reader exists only while a PDF is being read). It implies the sealed reader.

**With the Compose file it is already on.** `docker-compose.example.yml` starts a `wall-runner` service and a `docker-guard` service next to the app, and the app is pointed at the wall: `sudo podman compose up -d` is all there is. The container engine's socket (Podman's, by default) is root on the host, so neither the app nor the runner holds it. **Only `docker-guard` does** (`deploy/docker_guard.py`, the same small image as the runner, with no network, a read-only filesystem and no capabilities). It listens on a socket file of its own, and the runner talks to that. The guard forwards only what a sealed reader needs: it creates a container only if the request is *exactly* the sealed-reader shape (our image, no network, read-only root, all capabilities dropped, unprivileged user, no new privileges, one read-only input folder under the spool, the fixed environment and command, memory/CPU/process limits; any field it does not know must be empty), it starts, watches, stops and removes only containers carrying the wall's label (it asks Docker before every call), it never allows typing into a reader, it lists only the wall's containers, and it caps how many exist at once (4, counting readers created but not yet started; a leftover that was never started is cleared after two minutes). Everything else (images, volumes, networks, exec, privileged or host-mounted containers, other containers) is refused with HTTP 403 and a line in `sudo podman compose logs docker-guard`. Every request on a connection is checked, not just the first. So a bug in the runner, or someone who takes it over, can start more sealed readers and nothing else. The runner has a read-only filesystem, no new privileges and no capabilities: it runs as an ordinary user of its own (uid 10002). The app and the runner share one folder, `/var/lib/reqbot/wall` on the host unless you set `REQBOT_WALL_SPOOL` (in the shell or a `.env` file next to the compose file); it is
mounted at the same path in both containers and is created on first start. The sealed containers use the same image the app runs (`REQBOT_IMAGE`, default `reqbot:latest`), so rebuild once (`sudo podman compose build`) after updating and all of them
move together. Each reader container gets 4 CPUs and 8 GB of memory by default (`--cpus` and `--memory` on the runner; the CPU limit is lowered to the host's CPU count automatically, because Docker refuses more; the guard allows up to 16 GB and 16 CPUs, `--max-memory-gb` and `--max-cpus`). The runner announces itself the moment it starts, and a freshly started or restarted stack gives it up to 15 seconds to report before a read is refused, so the first seconds after `sudo podman compose up` are safe (a runner whose heartbeat stays missing or old past that is treated as down, and while a read is waiting a runner that goes quiet fails it at once). To run without the wall, comment out the `REQBOT_SEALED_WALL_DIR` line and the `wall-runner` service; the PDF is then read in a separate locked-down process instead (the example sets `REQBOT_SEALED_READ=1` for exactly this). Checked on a real host: a
PDF went through a `reqbot-wall-…` container that appeared while it ran and was gone afterward, with none left over.

The steps below are for installs without Compose (a source install, or a systemd service):

1. Do step 3 above. The runner's containers use the models inside the ReqBot image; only if you build an image without them, pass `--models <folder>` to the runner and it mounts that folder read-only.
2. Create the spool folder and a shared group; the runner's user and the app's user must both be in it (or run both as one user). Mode `2770`, group-owned. The runner sets its own subfolder modes explicitly.
3. Give **only the runner's user** access to Docker, never the app's: Docker access is root on the host, and keeping it away from the app is the reason the runner exists. For the strongest setup, also run `deploy/docker_guard.py` as the only holder of the real socket (`python3 deploy/docker_guard.py --listen /run/reqbot-guard/docker.sock --image reqbot:latest --spool /var/lib/reqbot/wall`, as its own user or service) and start the runner with `DOCKER_HOST=unix:///run/reqbot-guard/docker.sock`, so the runner needs no Docker rights of its own.
4. Start the runner on the host: `python3 deploy/wall_runner.py --spool /var/lib/reqbot/wall --image reqbot:latest`, or install `deploy/reqbot-wall-runner.service`. The image must hold the same ReqBot code as the app: rebuild both together.
5. Set `REQBOT_SEALED_WALL_DIR=/var/lib/reqbot/wall` for the app. In Compose, uncomment the two wall lines in `docker-compose.example.yml` so the app and the runner share the folder.
6. Ingest a known PDF. `sudo podman ps` should show a `reqbot-wall-<id>` container while it runs and none afterward.

At the edges: the upload's page count also runs inside the wall (about a second), so no PDF is opened by the app or by a child of the app. If an admin cancels an ingest or the app dies, the runner notices
within about 20 seconds and kills the container. Page counts have their own lane and never wait behind a conversion; reads run one at a time (a waiting read is not timed out for up to
`REQBOT_SEALED_WALL_QUEUE_SECONDS`, default 6 hours). On startup the runner removes wall containers left by a crash (it finds them by a label, `reqbot.wall-reader=1`, not by name). If the runner is down when a PDF arrives, the upload is refused with HTTP 503 `wall_down`.
To turn the wall off, unset `REQBOT_SEALED_WALL_DIR` and stop the runner.

Verified on a development host with real Docker: a hostile PDF read in about 20 seconds; from inside the container, network and DNS access, writes to the app, input, models and system folders, running
programs from temp space, reaching the Docker socket or the host's files, and raising privileges were all blocked. Only the output folder was writable.

### The app runs as an unprivileged user

The ReqBot container does not run as root. Its entrypoint starts as root for a moment, hands `/root/documents/processed` to an unprivileged user (`reqbot`, uid 10001; the home stays `/root` so existing Compose mounts keep working), drops every privilege (no capabilities, no new privileges) and starts ReqBot. **Nothing to do when updating:** on the first start of the new image the data folder is given to that user automatically (a folder on the host that was owned by root becomes owned by uid 10001, so a host user who edits those files directly needs `sudo` or group access afterward), and the runner (`--app-gid 10001` in the example) hands the shared wall folder to the same group. Rebuild both images together (`sudo podman compose up -d --build`). If you run the app image with your own bind mounts, they must be writable by uid 10001. `sudo podman compose exec reqbot ...` still opens as root unless you add `-u reqbot`; use `-u reqbot` for `reqbot service-key add` and similar, so files it creates belong to the app. The sealed reader containers were already unprivileged (user 65534) and are unchanged.

### The database and the PDF runner run as ordinary users too

With the Compose file, Qdrant runs as uid 10003 and the wall runner as uid 10002 (both in group 10001 where they need to read this install's keys or share the job folder). `docker-guard` is the one service that stays root: permission to use the engine's socket is root power in any case.

**Nothing to do when updating.** At start, `keys-init` gives the database volume and the job folder to their new users. Database data is handed over, not changed. Unfinished PDF reads in the job folder are thrown away, so update while nothing is being read. Because of this, `REQBOT_WALL_SPOOL` must be a folder used for nothing else. Going back to an earlier version needs no steps either. If you run Qdrant or the runner some other way (your own volume, bind mount or user), that user must own the folder it writes to.

### Serving the public checklist interface

The [public checklist interface](API.md#public-checklist-interface-service-key) turns an uploaded PDF into an Excel checklist and keeps nothing. Set it up as a back end behind a front end you control (or a customer's):

1. **Read PDFs safely first:** the container wall above, with the models in the image. A public service should always run with the wall on.
2. **Pick the scratch folder:** the default `<processed folder>/.checklist-scratch` is fine; set `REQBOT_CHECKLIST_SCRATCH_DIR` to put it on a bigger or faster disk (it holds one PDF and its working files per job, owner-only). It needs no backup.
3. **Run the job runner** (`reqbot serve`, or `reqbot jobs worker`) on a machine with enough memory for the reader (about 5 GB) and a reachable model machine with the extraction model. A fast host matters: a 3-page PDF takes about 20 seconds on a 16-core host and minutes on a slow one.
4. **Create a key for each calling server:** `reqbot service-key add NAME [--callback-host HOST ...]`, and put the key on that server only (never in a browser).
5. **Do not expose ReqBot to the internet.** The caller's server does the end-user sign-in (for example a login layer in front of it) and talks to ReqBot over a private link; use TLS between them if the link is not private.
6. **Check the limits** in [Configuration](CONFIGURATION.md) (`REQBOT_CHECKLIST_MAX_PAGES`, `_MAX_WAITING`, `_RESULT_SECONDS`) and what you own in [Operations](OPERATIONS.md#running-the-public-checklist-service).

## Network access

`reqbot serve` binds to `127.0.0.1:8000` by default. Compose starts the process
on all container interfaces but publishes its port only on host loopback.
The API currently has no application authentication. If exposing it beyond
loopback, provide access control, TLS, and network restrictions in your deployment.
`POST /api/config` additionally checks the direct client's loopback address;
browser access through a container bridge may fail that check.

### Serving the MCP door

`reqbot mcp --http` (see [Connecting AI tools](AI_TOOLS.md#serve-the-library-to-other-machines))
is a separate process from `reqbot serve`, on its own port (8765), with its own
access codes. It speaks plain HTTP, so put a proxy that terminates TLS in front of
it as soon as it leaves a trusted network, and let your gateway do any company
sign-in. Keep the door's own listener on loopback and publish only the proxy:

```bash
reqbot mcp-code add anna-assistant
reqbot mcp --http --host 127.0.0.1 --port 8765 --allow-host reqbot.example.org
```

```caddyfile
reqbot.example.org {
    reverse_proxy 127.0.0.1:8765 {
        header_up Host {host}
    }
}
```

`--allow-host` must name the host name callers type, because the proxy forwards it.
In a container, run the same command in a second container (or `docker exec`)
from the same image, set `REQBOT_MCP_CODES`, and publish its port only to the
proxy. Searches use the model machine, so a limit on simultaneous calls applies
(`REQBOT_MCP_MAX_CONCURRENT`). If the AI tool is a hosted product that calls in
from the internet, the address must be reachable from there, which is a decision
for your network team; ReqBot's codes are not a substitute for their gateway.

To let ChatGPT, Claude, Gemini or your own AI platform search the library through your company sign-in, with nothing published until you decide, use the optional connect bundle: [Connecting an AI tool](CONNECTING_AI_TOOLS.md).

For problems after installation, see the [operations runbook](OPERATIONS.md).

### Optional re-ranker service

The `reranker` service in `docker-compose.example.yml` runs a cross-encoder (`BAAI/bge-reranker-v2-m3`) that re-orders the top 200 search results. It runs from the ReqBot image, as its own service. Start it with `sudo podman compose --profile rerank up -d`, then set `REQBOT_RERANK_URL` (or `rerank_url` in `config.json`) to its address, `https://reranker:8732` for the bundled one. Leave it unset and search behaves exactly as before. If the service is down, search returns the normal order with a warning. It needs a GPU to be fast (a second or two per search on an RTX 3070; on a CPU it can exceed the 30-second limit, and search then returns the normal order with a warning); the model downloads on first start. It unloads itself from GPU memory after 15 minutes of no searches (`RERANK_IDLE_SECONDS`; set to `0` to keep it always loaded) and reloads in about 5 seconds on the next search. If the GPU runs out of memory because another program shares it (for example Ollama's search-rewrite model on an 8 GB card), the service moves itself to the CPU and keeps working, slower, until its next idle unload; it prints a line saying so. The link is encrypted: each install makes its own certificate for the bundled service (renewed at start when it nears its end), and ReqBot checks it. The service has no authentication, so keep it on a private network.

To run the re-ranker on another machine, give it a certificate for that machine's address, then tell ReqBot to trust it:

```bash
openssl req -x509 -newkey rsa:3072 -nodes -days 825 -subj /CN=reranker-host \
  -addext subjectAltName=IP:192.0.2.10 -keyout rerank-key.pem -out rerank-cert.pem
RERANK_TLS_CERT=rerank-cert.pem RERANK_TLS_KEY=rerank-key.pem python rerank_server/server.py
```

Copy `rerank-cert.pem` (not the key) to the ReqBot machine, point `REQBOT_RERANK_CA` at it, and set `rerank_url` to `https://192.0.2.10:8732`.

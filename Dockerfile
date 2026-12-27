# ReqBot — production image
#
# Multi-stage build:
#   1. frontend — pinned node:20 image builds frontend/dist/. Anyone building this
#      image never needs Node/npm on their own host, regardless of what a bare
#      source/dev checkout requires (see build/build-frontend.sh).
#   2. runtime  — installs the reqbot package (docling is a base dependency as of
#      WP-34.1, the only ingestion path) and copies the built frontend in as
#      package data.
#
# This image does not install, start, or manage Qdrant or Ollama — point it at
# existing instances via REQBOT_QDRANT_URL / REQBOT_OLLAMA_URL (see
# docker-compose.example.yml).

FROM docker.io/library/node:20-bookworm-slim@sha256:2cf067cfed83d5ea958367df9f966191a942351a2df77d6f0193e162b5febfc0 AS frontend
WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# Red Hat 9's free base image (UBI 9, no subscription needed), pinned. 9 and not 10: Red Hat's OpenSSL module has a FIPS 140-3 certificate on 9 and not yet on 10.
# OpenCV (used by Docling's text recognition) built without video support. The published wheel bundles FFmpeg, which ReqBot never uses and which carried most of the known flaws.
FROM registry.access.redhat.com/ubi9/python-312-minimal@sha256:cefb10a01046bcbe82749dac7ec0a3ec94e6795a046ef92b32d5348b804cd5c7 AS opencv
USER 0
RUN microdnf install -y gcc gcc-c++ make cmake ninja-build python3.12-devel && microdnf clean all
RUN ENABLE_HEADLESS=1 CMAKE_ARGS="-DWITH_FFMPEG=OFF -DWITH_GSTREAMER=OFF -DBUILD_TESTS=OFF -DBUILD_PERF_TESTS=OFF" \
    pip wheel --no-cache-dir --no-deps --no-binary opencv-python-headless opencv-python-headless==5.1.0.95 -w /wheels

FROM registry.access.redhat.com/ubi9/python-312-minimal@sha256:cefb10a01046bcbe82749dac7ec0a3ec94e6795a046ef92b32d5348b804cd5c7 AS runtime
USER 0
WORKDIR /app
ENV HOME=/root

# The published security fixes, and the two tool sets needed to create the app user and to drop to it. Weak dependencies off: they would pull in systemd and more.
RUN microdnf upgrade -y && microdnf install -y --setopt=install_weak_deps=0 util-linux shadow-utils && microdnf clean all

# The DISA STIG settings that apply inside a container (OpenSCAP, RHEL 9 STIG profile): private default permissions for new files in shells, `su` limited to the wheel group,
# and root's shell start files readable by root only. The remaining findings are about disks, mounts and name lookup, which belong to the server.
RUN echo 'umask 077' >> /etc/profile && sed -i -E 's/(\bumask) +022/\1 077/' /etc/bashrc && echo 'umask 077' >> /etc/bashrc \
    && sed -i 's/^#\(auth[[:space:]]*required[[:space:]]*pam_wheel.so use_uid\)/\1/' /etc/pam.d/su \
    && mkdir -p /etc/tmpfiles.d && for f in .bash_logout .bash_profile .bashrc .cshrc .tcshrc; do if [ -f "/root/$f" ]; then chmod 600 "/root/$f" || exit 1; echo "C /root/$f 600 root root - /usr/share/rootfiles/$f"; fi; done > /etc/tmpfiles.d/rootfiles.conf
COPY pyproject.toml MANIFEST.in README.md ./
COPY api/ ./api/
COPY cli/ ./cli/
COPY core/ ./core/
COPY mcp_server/ ./mcp_server/
COPY models/ ./models/
COPY pipeline/ ./pipeline/
COPY profiles/ ./profiles/
COPY doc_styles/ ./doc_styles/
# The optional re-ranker service runs from this same image (docker-compose.example.yml, profile "rerank"): the libraries it needs are already here.
COPY rerank_server/server.py ./rerank_server/server.py
COPY services/ ./services/
COPY frontend/__init__.py ./frontend/__init__.py
COPY --from=frontend /frontend/dist ./frontend/dist

# The mcp extra rides along so `reqbot mcp --http` (the network door) works in the container; it is off unless started.
COPY --from=opencv /wheels /tmp/wheels
RUN pip install --no-cache-dir ".[mcp]" \
    && pip install --no-cache-dir --no-deps --force-reinstall /tmp/wheels/opencv_python_headless-*.whl \
    && rm -rf /tmp/wheels

# Docling's layout, table and OCR models, downloaded now and matched to the pinned Docling version, so nobody has to fetch or keep a models folder. The sealed reader and the
# container wall have no network, and this is why they work out of the box. Adds about 1.3 GB. Rebuilding the image (which a Docling bump needs anyway) refreshes them.
ENV DOCLING_ARTIFACTS_PATH=/opt/reqbot/docling-models
RUN docling-tools models download -o /opt/reqbot/docling-models

# The chunker's tokenizer (Docling's HybridChunker uses sentence-transformers/all-MiniLM-L6-v2, about 1 MB of tokenizer files). Without it the first ingest reaches out to huggingface.co, which
# fails on a host with no internet (found by the zero-egress lab, 2026-12-21). The second command fails the build if it cannot be loaded offline.
RUN python -c "from huggingface_hub import snapshot_download; snapshot_download('sentence-transformers/all-MiniLM-L6-v2', allow_patterns=['*.json', '*.txt'])" \
    && HF_HUB_OFFLINE=1 python -c "from transformers import AutoTokenizer; AutoTokenizer.from_pretrained('sentence-transformers/all-MiniLM-L6-v2')"

# The keyword-search (BM25) model's small word list, which fastembed otherwise fetches into /tmp on first use (index, ask, compare and evidence all load it). Kept in a fixed folder the
# app reads at run time; the check fails the build if it cannot be loaded with no network.
ENV FASTEMBED_CACHE_PATH=/opt/reqbot/fastembed
RUN python -c "from fastembed import SparseTextEmbedding; SparseTextEmbedding(model_name='Qdrant/bm25')" \
    && HF_HUB_OFFLINE=1 python -c "from fastembed import SparseTextEmbedding; list(SparseTextEmbedding(model_name='Qdrant/bm25').embed(['offline check']))" \
    && chmod -R a+rX /opt/reqbot/fastembed

# Every model file the app needs is now in the image, so tell the libraries to stay offline: left alone they still ask huggingface.co whether a cached file has a newer version (the
# zero-egress lab logged 144 lookups in one ingest-and-search session, all refused there). Set HF_HUB_OFFLINE=0 and TRANSFORMERS_OFFLINE=0 on the container to allow it again.
ENV HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1

# The app does not run as root: the entrypoint hands the data folder to an unprivileged user (uid 10001, home /root so existing Compose mounts keep working) and drops every
# privilege before starting ReqBot. See docs/DEPLOYMENT.md, "The app runs as an unprivileged user".
RUN useradd --uid 10001 --user-group --home-dir /root --no-create-home --shell /sbin/nologin reqbot \
    && mkdir -p /root/documents/processed && chown -R reqbot:reqbot /root && chmod 700 /root   # everything the build left under /root (caches included) belongs to the app user
COPY deploy/make_secrets.py ./deploy/make_secrets.py
# Red Hat asks that its agreement travel with every copy of a package built on its base; /licenses is where scanners and reviewers look.
COPY --chmod=444 LICENSE /licenses/ReqBot.LICENSE
COPY --chmod=444 licenses/RedHat_UBI_EULA.pdf /licenses/
COPY deploy/docker-entrypoint.sh /usr/local/bin/reqbot-entrypoint
ENTRYPOINT ["/usr/local/bin/reqbot-entrypoint"]

EXPOSE 8000
CMD ["reqbot", "serve", "--host", "0.0.0.0", "--port", "8000"]

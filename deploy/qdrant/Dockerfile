# The search database: Qdrant's own release program on Red Hat 9's free minimal base (UBI 9) instead of their Debian image. Nothing of Qdrant is compiled or changed here.
# The program is the statically linked (musl) build from their GitHub release, checked against a pinned checksum; the settings, dashboard and start script come from their image of the same version.
# To update: change the version in the FROM line below, VERSION and both checksums together, and the qdrant-client pin in pyproject.toml.
FROM docker.io/qdrant/qdrant:v1.21.0@sha256:2cbc4543e574deb7df55e41eea0acfe577765ed5c3eebd850e9b6000466aeb23 AS official

FROM registry.access.redhat.com/ubi9/ubi-minimal@sha256:66d1fdeeb28ccb47a769750494fddba2b23ddbca7dc3958f67ede3ff1d501b3d AS fetch
ARG VERSION=1.21.0
# (curl and sha256sum rather than ADD --checksum, which older Docker and Podman do not have)
RUN microdnf install -y curl-minimal tar gzip && case "$(uname -m)" in \
        x86_64)  sum=3d31e85e54cf6e461680dafdbe7d45ac6e16635ba6e7fa721e1b65c707d03e69 ;; \
        aarch64) sum=dbd156b5242d99c132e29bf51d23fa54e2aa6dc6cb8efdb3d203703a201a1556 ;; \
        *) echo "no Qdrant release for $(uname -m)" >&2; exit 1 ;; \
    esac \
    && curl -fsSL -o /tmp/qdrant.tar.gz "https://github.com/qdrant/qdrant/releases/download/v${VERSION}/qdrant-$(uname -m)-unknown-linux-musl.tar.gz" \
    && echo "$sum  /tmp/qdrant.tar.gz" | sha256sum -c - \
    && mkdir /out && tar -xzf /tmp/qdrant.tar.gz -C /out qdrant

FROM registry.access.redhat.com/ubi9/ubi-minimal@sha256:66d1fdeeb28ccb47a769750494fddba2b23ddbca7dc3958f67ede3ff1d501b3d
RUN microdnf upgrade -y && microdnf clean all
# The DISA STIG settings that apply inside a container, as in ReqBot's other images.
RUN echo 'umask 077' >> /etc/profile && if [ -f /etc/bashrc ]; then sed -i -E 's/(\bumask) +022/\1 077/' /etc/bashrc && echo 'umask 077' >> /etc/bashrc; fi \
    && mkdir -p /etc/tmpfiles.d && for f in .bash_logout .bash_profile .bashrc .cshrc .tcshrc; do if [ -f "/root/$f" ]; then chmod 600 "/root/$f" || exit 1; echo "C /root/$f 600 root root - /usr/share/rootfiles/$f"; fi; done > /etc/tmpfiles.d/rootfiles.conf
WORKDIR /qdrant
COPY --from=official /qdrant/config ./config
COPY --from=official /qdrant/static ./static
COPY --from=official /qdrant/entrypoint.sh /qdrant/qdrant.spdx.json ./
# (the archive carries its builder's own account number, so ownership is reset)
COPY --chown=0:0 --from=fetch /out/qdrant ./qdrant
COPY --chmod=755 start.sh ./start.sh
# The database runs as an ordinary user (10003, in group 10001 to read this install's database keys). It writes its data, its snapshots and one marker file in /qdrant;
# the program and its settings stay owned by the administrator. A new volume takes the owner of the folder it is mounted on.
RUN mkdir -p storage snapshots && chown 10003:10001 . storage snapshots && chmod 750 storage snapshots
# Red Hat asks that its agreement travel with every copy of a package built on its base; /licenses is where scanners and reviewers look.
COPY --chmod=444 licenses/ /licenses/
# Qdrant reports anonymous usage to its maker unless told not to; this database sends nothing out. (Set QDRANT__TELEMETRY_DISABLED=false to turn it back on.)
ENV TZ=Etc/UTC RUN_MODE=production QDRANT__TELEMETRY_DISABLED=true
EXPOSE 6333 6334
USER 10003:10001
ENTRYPOINT ["./start.sh"]

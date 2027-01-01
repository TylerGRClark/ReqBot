#!/bin/sh
# Starts Qdrant with this install's own key (made by the keys-init service), so the database answers only to ReqBot. A key given as QDRANT__SERVICE__API_KEY wins.
# Without either, Qdrant starts as it always has. /healthz and /readyz never ask for a key.
# A key that is there but cannot be read stops the start: carrying on would leave the database open.
for d in /run/reqbot-db /run/reqbot-db-read /run/reqbot-db-tls; do   # a key inside a folder that cannot be entered looks absent, so check the folder first
    if [ -d "$d" ] && [ ! -x "$d" ]; then echo "cannot open $d; not starting without this install's key" >&2; exit 1; fi
done
for f in /run/reqbot-db/key /run/reqbot-db-read/key /run/reqbot-db-tls/key.pem /run/reqbot-db-tls/cert.pem; do
    if [ -e "$f" ] && [ ! -r "$f" ]; then echo "cannot read $f; not starting without this install's key" >&2; exit 1; fi
done
if [ -z "${QDRANT__SERVICE__API_KEY:-}" ] && [ -s /run/reqbot-db/key ]; then
    QDRANT__SERVICE__API_KEY="$(cat /run/reqbot-db/key)"
    export QDRANT__SERVICE__API_KEY
fi
# A second key that can only read, for the AI-tool connector. One given as QDRANT__SERVICE__READ_ONLY_API_KEY wins.
if [ -z "${QDRANT__SERVICE__READ_ONLY_API_KEY:-}" ] && [ -s /run/reqbot-db-read/key ]; then
    QDRANT__SERVICE__READ_ONLY_API_KEY="$(cat /run/reqbot-db-read/key)"
    export QDRANT__SERVICE__READ_ONLY_API_KEY
fi
# With a certificate made for this install, the database answers only over TLS.
if [ -s /run/reqbot-db-tls/key.pem ] && [ -s /run/reqbot-db-tls/cert.pem ]; then
    export QDRANT__SERVICE__ENABLE_TLS=true QDRANT__TLS__CERT=/run/reqbot-db-tls/cert.pem QDRANT__TLS__KEY=/run/reqbot-db-tls/key.pem
fi
exec ./entrypoint.sh "$@"

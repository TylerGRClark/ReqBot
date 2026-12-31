#!/bin/sh
# Starts the connect bundle's front door. Fills the templates in /etc/nginx/templates into /etc/nginx/conf.d, replacing only the ${REQBOT_...} names that are set
# (nginx's own $variables are left alone), then runs nginx in the foreground.
set -eu
# The code this door and the connector share: the one given, or else the one made for this install by the keys-init service.
if [ -z "${REQBOT_CONNECT_INNER_CODE:-}" ] && [ -s /run/reqbot-connect/code ]; then
    REQBOT_CONNECT_INNER_CODE="$(cat /run/reqbot-connect/code)"
    export REQBOT_CONNECT_INNER_CODE
fi
# Empty unless given; the template needs both to exist.
export REQBOT_CONNECT_PUBLIC_URL="${REQBOT_CONNECT_PUBLIC_URL:-}" REQBOT_CONNECT_ISSUER="${REQBOT_CONNECT_ISSUER:-}"
# These go into nginx's settings and into the JSON signpost as they are, so refuse anything that could break out of either.
for name in REQBOT_CONNECT_PUBLIC_URL REQBOT_CONNECT_ISSUER REQBOT_CONNECT_SCOPES; do
    eval "value=\${$name:-}"
    case "$value" in
        *\"*|*\'*|*\\*|*\$*) echo "${name#REQBOT_} must not contain quotes, backslashes or \$" >&2; exit 1 ;;
    esac
done
# The scopes an AI tool should ask for, if given, as the signpost's JSON field. Without it, tools ask for every scope the sign-in service has, which some services refuse.
REQBOT_CONNECT_SCOPES_FIELD=""
if [ -n "${REQBOT_CONNECT_SCOPES:-}" ]; then
    list=""
    set -f
    for scope in $REQBOT_CONNECT_SCOPES; do list="$list${list:+,}\"$scope\""; done
    set +f
    REQBOT_CONNECT_SCOPES_FIELD=",\"scopes_supported\":[$list]"
fi
export REQBOT_CONNECT_SCOPES_FIELD
# Where the log goes, and which request header (if any) carries the caller's real address. Only name a header your own tunnel or gateway always sets: a caller could otherwise invent it.
export REQBOT_CONNECT_LOG="${REQBOT_CONNECT_LOG:-/dev/stdout}"
REQBOT_CONNECT_CALLER_VAR=remote_addr
if [ -n "${REQBOT_CONNECT_CLIENT_IP_HEADER:-}" ]; then
    case "$REQBOT_CONNECT_CLIENT_IP_HEADER" in
        *[!A-Za-z0-9-]*) echo "CONNECT_CLIENT_IP_HEADER must be a header name (letters, digits, dashes)" >&2; exit 1 ;;
    esac
    REQBOT_CONNECT_CALLER_VAR="http_$(printf '%s' "$REQBOT_CONNECT_CLIENT_IP_HEADER" | tr 'A-Z-' 'a-z_')"
fi
export REQBOT_CONNECT_CALLER_VAR
# The name server(s) of the container network (Docker's and Podman's differ), for the template's `resolver`. IPv6 addresses go in brackets; link-local ones are unusable there.
REQBOT_CONNECT_RESOLVER="$(sed -n '/%/d; s/^nameserver[[:space:]]\{1,\}\([^[:space:]]*:[^[:space:]]*\).*/[\1]/p; t; s/^nameserver[[:space:]]\{1,\}\([0-9.]*\).*/\1/p' /etc/resolv.conf | tr '\n' ' ')"
if [ -z "$REQBOT_CONNECT_RESOLVER" ]; then
    echo "No name server found in /etc/resolv.conf; the front door cannot find the connector" >&2; exit 1
fi
export REQBOT_CONNECT_RESOLVER
names=$(env | sed -n 's/^\(REQBOT_[A-Z0-9_]*\)=.*/${\1}/p' | tr '\n' ' ')
for template in /etc/nginx/templates/*.template; do
    [ -f "$template" ] || continue
    out="/etc/nginx/conf.d/$(basename "$template" .template)"
    envsubst "$names" < "$template" > "$out"
done
# -e: without it nginx tries to open its packaged log file before reading the configuration, and the filesystem is read-only.
exec nginx -e /dev/stderr -g 'daemon off;'

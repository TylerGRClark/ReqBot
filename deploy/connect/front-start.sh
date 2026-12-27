#!/bin/sh
# Starts the connect bundle's front door. Fills the templates in /etc/nginx/templates into /etc/nginx/conf.d, replacing only the ${REQBOT_...} names that are set
# (nginx's own $variables are left alone), then runs nginx in the foreground.
set -eu
# The code this door and the connector share: the one given, or else the one made for this install by the keys-init service.
if [ -z "${REQBOT_CONNECT_INNER_CODE:-}" ] && [ -s /run/reqbot-connect/code ]; then
    REQBOT_CONNECT_INNER_CODE="$(cat /run/reqbot-connect/code)"
    export REQBOT_CONNECT_INNER_CODE
fi
names=$(env | sed -n 's/^\(REQBOT_[A-Z0-9_]*\)=.*/${\1}/p' | tr '\n' ' ')
for template in /etc/nginx/templates/*.template; do
    [ -f "$template" ] || continue
    out="/etc/nginx/conf.d/$(basename "$template" .template)"
    envsubst "$names" < "$template" > "$out"
done
# -e: without it nginx tries to open its packaged log file before reading the configuration, and the filesystem is read-only.
exec nginx -e /dev/stderr -g 'daemon off;'

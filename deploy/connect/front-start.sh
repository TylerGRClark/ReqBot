#!/bin/sh
# Starts the connect bundle's front door. Fills the templates in /etc/nginx/templates into /etc/nginx/conf.d, replacing only the ${REQBOT_...} names that are set
# (nginx's own $variables are left alone), then runs nginx in the foreground.
set -eu
names=$(env | sed -n 's/^\(REQBOT_[A-Z0-9_]*\)=.*/${\1}/p' | tr '\n' ' ')
for template in /etc/nginx/templates/*.template; do
    [ -f "$template" ] || continue
    out="/etc/nginx/conf.d/$(basename "$template" .template)"
    envsubst "$names" < "$template" > "$out"
done
# -e: without it nginx tries to open its packaged log file before reading the configuration, and the filesystem is read-only.
exec nginx -e /dev/stderr -g 'daemon off;'

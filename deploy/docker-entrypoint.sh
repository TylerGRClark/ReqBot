#!/bin/sh
# Starts ReqBot as the unprivileged user "reqbot" (uid 10001), never as root.
#
# The container starts as root only for the moment it takes to hand the data folder to that user, because older Compose files mount ./documents/processed from the host,
# where it is owned by root. After that this script drops every root privilege and runs the real command. The user's home stays /root for compatibility with those Compose
# files (the data folder is still /root/documents/processed); the user owns it, and nothing else on the system is writable by it.
set -e
if [ "$(id -u)" = "0" ]; then
    for dir in /root/documents/processed /root/.config/reqbot; do      # the data folder, and the settings folder (a fresh named volume is owned by root)
        mkdir -p "$dir"
        if [ "$(stat -c %u "$dir")" != "10001" ]; then
            chown -R reqbot:reqbot "$dir" 2>/dev/null || echo "reqbot: could not give $dir to the reqbot user (uid 10001); fix the folder's ownership on the host" >&2
        fi
    done
    if [ -d /root/mcp-log ] && [ "$(stat -c %u /root/mcp-log)" != "10001" ]; then      # the AI-tool connector's log folder, when one is mounted
        chown -R reqbot:reqbot /root/mcp-log 2>/dev/null || echo "reqbot: could not give /root/mcp-log to the reqbot user (uid 10001); fix the folder's ownership on the host" >&2
    fi
    if [ -d /models ] && [ "$(stat -c %u /models)" != "10001" ]; then      # the re-ranker's model volume, when one is mounted
        chown -R reqbot:reqbot /models 2>/dev/null || echo "reqbot: could not give /models to the reqbot user (uid 10001); fix the folder's ownership on the host" >&2
    fi
    exec setpriv --reuid=reqbot --regid=reqbot --init-groups --inh-caps=-all --bounding-set=-all --no-new-privs "$@"
fi
exec "$@"

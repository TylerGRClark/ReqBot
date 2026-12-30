"""Refuse requests sent under a name this server does not go by.

The web API has no sign-in for reading, and some settings routes trust a caller on the same machine. A web page the user visits can point its own domain name at 127.0.0.1 or a
LAN address ("DNS rebinding") and then use the user's browser to call those routes as if it were this server's own page. The browser still sends the page's domain in Host, so
checking Host stops it. Allowed without any setting: IP addresses, single-word names (localhost, a machine or container name), names under .local, .localhost, .internal and
.home.arpa, and this machine's own name. A public domain cannot be any of those. Other names (behind a proxy, a VPN's DNS) are listed in REQBOT_ALLOWED_HOSTS, comma separated.
"""
import ipaddress
import os
import socket

ENV_ALLOWED_HOSTS = "REQBOT_ALLOWED_HOSTS"
_PRIVATE_SUFFIXES = (".local", ".localhost", ".internal", ".home.arpa")
# The public checklist interface is reached through other servers' proxies and every call needs a secret key, which a rebinding page does not have.
_KEYED_PREFIX = "/api/v1/"
# Asked once, at start: looking a name up can wait on DNS, which must not happen while a request is being served.
_OWN_NAMES = frozenset({socket.gethostname().lower(), socket.getfqdn().lower()})


def host_name(header: str) -> str:
    """The name in a Host header, without port, brackets or trailing dot; lower case."""
    value = header.strip().lower()
    if value.startswith("["):
        return value[1:].split("]", 1)[0]
    if value.count(":") == 1:
        value = value.split(":", 1)[0]
    return value.rstrip(".")


def allowed(header: str, path: str) -> bool:
    if path.startswith(_KEYED_PREFIX):
        return True
    name = host_name(header)
    if not name:
        return False
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        pass
    if "." not in name or name.endswith(_PRIVATE_SUFFIXES):
        return True
    listed = {host_name(h) for h in os.environ.get(ENV_ALLOWED_HOSTS, "").split(",") if h.strip()}
    return name in listed or name in _OWN_NAMES

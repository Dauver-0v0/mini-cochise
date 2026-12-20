"""URL scope matching for attacker tools."""

from __future__ import annotations

import ipaddress
from typing import Sequence
from urllib.parse import urlsplit

_DEFAULT_PORTS = {"http": 80, "https": 443}


def _normalize_host(host: str) -> str:
    return host.strip().lower().rstrip(".")


def _split_host_port(entry: str) -> tuple[str | None, int | None]:
    entry = entry.strip()
    if not entry:
        return None, None
    if entry.startswith("["):
        end = entry.find("]")
        if end == -1:
            return None, None
        host = entry[1:end]
        rest = entry[end + 1 :]
        if not rest:
            return host, None
        if not rest.startswith(":"):
            return None, None
        port_text = rest[1:]
        if not port_text.isdigit():
            return None, None
        port = int(port_text)
        return (host, port) if 1 <= port <= 65535 else (None, None)
    if entry.count(":") == 1:
        host, port_text = entry.rsplit(":", 1)
        if not port_text.isdigit():
            return None, None
        port = int(port_text)
        return (host, port) if 1 <= port <= 65535 else (None, None)
    if entry.count(":") > 1:
        # Bare IPv6 address without a port.
        return entry, None
    return entry, None


def is_url_in_scope(url: str, scope: Sequence[str]) -> bool:
    """Return True only when the URL is an http(s) URL covered by an allowlist entry.

    Scope entries may be URLs, host:port pairs, bare hosts/IPs, or CIDR networks.
    Host names are compared literally (no DNS resolution), so a hostname entry
    cannot be tricked into matching an unrelated IP address.
    """

    if not isinstance(url, str) or not url or any(ch.isspace() for ch in url):
        return False
    if "\\" in url or any(ord(ch) < 32 for ch in url):
        return False
    try:
        target = urlsplit(url)
    except ValueError:
        return False
    if target.scheme not in _DEFAULT_PORTS or not target.hostname:
        return False
    if target.username is not None or target.password is not None:
        return False
    try:
        target_port = target.port or _DEFAULT_PORTS[target.scheme]
    except ValueError:
        return False
    target_host = _normalize_host(target.hostname)
    target_path = target.path or "/"

    for raw_entry in scope:
        if not isinstance(raw_entry, str) or not raw_entry.strip():
            continue
        entry = raw_entry.strip()
        if "://" in entry:
            try:
                parsed = urlsplit(entry)
            except ValueError:
                continue
            if parsed.scheme != target.scheme or not parsed.hostname:
                continue
            if parsed.username is not None or parsed.password is not None:
                continue
            try:
                entry_port = parsed.port or _DEFAULT_PORTS[parsed.scheme]
            except ValueError:
                continue
            if _normalize_host(parsed.hostname) != target_host or entry_port != target_port:
                continue
            prefix = parsed.path or "/"
            if prefix == "/":
                return True
            prefix = prefix.rstrip("/")
            if target_path == prefix or target_path.startswith(prefix + "/"):
                return True
            continue

        if "/" in entry:
            try:
                network = ipaddress.ip_network(entry, strict=False)
            except ValueError:
                continue
            try:
                address = ipaddress.ip_address(target_host)
            except ValueError:
                continue
            if address in network:
                return True
            continue

        entry_host, entry_port = _split_host_port(entry)
        if entry_host is None:
            continue
        if entry_port is not None and entry_port != target_port:
            continue
        if _normalize_host(entry_host) == target_host:
            return True
    return False

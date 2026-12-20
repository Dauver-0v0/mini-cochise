"""URL scope matching for attacker tools."""

from __future__ import annotations

import ipaddress
import re
from typing import Sequence
from urllib.parse import urlsplit

_DEFAULT_PORTS = {"http": 80, "https": 443}

_URL_RE = re.compile(r"https?://[^\s\"'<>`|;()]+", re.I)
_IP_TOKEN_RE = re.compile(
    r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?:/\d{1,2})?(?![\w.])"
)
_HOST_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_.-])(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+"
    r"([A-Za-z]{2,24})(?![A-Za-z0-9_.-])"
)
_FORBIDDEN_HOSTS = {
    "169.254.169.254",
    "host.docker.internal",
    "gateway.docker.internal",
    "docker.for.mac.host.internal",
    "docker.for.win.localhost",
    "metadata.google.internal",
}
_HOST_TLDS = {
    "com", "net", "org", "info", "biz", "io", "co", "dev", "app", "ai",
    "cloud", "tech", "site", "online", "xyz", "me", "tv", "cc", "cn", "uk",
    "de", "fr", "jp", "ru", "us", "ca", "au", "nl", "es", "it", "ch", "se",
    "no", "fi", "pl", "br", "in", "kr", "sg", "hk", "tw", "gov", "edu", "mil",
    "local", "internal", "localdomain", "localhost", "lan", "home", "corp",
    "intranet", "test", "example", "invalid", "host", "docker", "svc",
    "cluster", "arpa",
}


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


def _host_in_scope(host: str, scope: Sequence[str], port: int | None = None) -> bool:
    target = _normalize_host(host)
    for raw_entry in scope:
        if not isinstance(raw_entry, str) or not raw_entry.strip():
            continue
        entry = raw_entry.strip()
        if "://" in entry:
            try:
                parsed = urlsplit(entry)
            except ValueError:
                continue
            if not parsed.hostname or _normalize_host(parsed.hostname) != target:
                continue
            if port is None:
                return True
            try:
                entry_port = parsed.port or _DEFAULT_PORTS.get(parsed.scheme)
            except ValueError:
                continue
            if entry_port == port:
                return True
            continue
        if "/" in entry:
            # CIDR entries only match IP literals, handled separately.
            continue
        entry_host, entry_port = _split_host_port(entry)
        if entry_host is None or _normalize_host(entry_host) != target:
            continue
        if port is None or entry_port is None or entry_port == port:
            return True
    return False


def _ip_in_scope(address: ipaddress._BaseAddress, scope: Sequence[str]) -> bool:
    for raw_entry in scope:
        if not isinstance(raw_entry, str) or not raw_entry.strip():
            continue
        entry = raw_entry.strip()
        if "://" in entry:
            try:
                parsed = urlsplit(entry)
                if parsed.hostname and ipaddress.ip_address(parsed.hostname) == address:
                    return True
            except ValueError:
                continue
            continue
        if "/" in entry:
            try:
                network = ipaddress.ip_network(entry, strict=False)
            except ValueError:
                continue
            if address in network:
                return True
            continue
        entry_host, _ = _split_host_port(entry)
        if entry_host is None:
            continue
        try:
            if ipaddress.ip_address(entry_host.strip("[]")) == address:
                return True
        except ValueError:
            continue
    return False


def _network_in_scope(network: ipaddress._BaseNetwork, scope: Sequence[str]) -> bool:
    for raw_entry in scope:
        if not isinstance(raw_entry, str) or not raw_entry.strip():
            continue
        entry = raw_entry.strip()
        if "://" in entry:
            continue
        if "/" in entry:
            try:
                allowed = ipaddress.ip_network(entry, strict=False)
            except ValueError:
                continue
            try:
                if network.subnet_of(allowed):  # type: ignore[arg-type]
                    return True
            except TypeError:
                continue
            continue
        entry_host, _ = _split_host_port(entry)
        if entry_host is None or network.num_addresses != 1:
            continue
        try:
            if ipaddress.ip_address(entry_host.strip("[]")) in network:
                return True
        except ValueError:
            continue
    return False


def _looks_like_hostname(host: str) -> bool:
    labels = host.split(".")
    if len(labels) < 2 or any(not label for label in labels):
        return False
    tld = labels[-1]
    if tld.isdigit():
        return False
    if tld in _HOST_TLDS:
        return True
    return any(
        label in {"internal", "local", "localhost", "lan", "corp", "home", "intranet"}
        for label in labels[:-1]
    )


def shell_scope_violation(command: str, scope: Sequence[str]) -> str | None:
    """Best-effort scope guard for explicit targets in a shell command.

    Extracts URLs, IPs/CIDRs and host-like tokens. Commands without explicit
    targets (for example ``ls`` or ``id``) are allowed. Container-level egress
    enforcement remains a separate boundary.
    """

    if not isinstance(command, str) or not command.strip():
        return None
    lowered = command.lower()
    for host in sorted(_FORBIDDEN_HOSTS):
        if host in lowered:
            return f"command references forbidden host: {host}"

    for url in _URL_RE.findall(command):
        cleaned = url.rstrip(".,;:")
        if not is_url_in_scope(cleaned, scope):
            return f"command URL is not within the allowed scope: {cleaned[:200]}"
    work = _URL_RE.sub(" ", command)

    for match in _IP_TOKEN_RE.finditer(work):
        token = match.group(0)
        if "/" in token:
            try:
                network = ipaddress.ip_network(token, strict=False)
            except ValueError:
                continue
            if not _network_in_scope(network, scope):
                return f"command network is not within the allowed scope: {token}"
            continue
        try:
            address = ipaddress.ip_address(token)
        except ValueError:
            continue
        if not _ip_in_scope(address, scope):
            return f"command IP is not within the allowed scope: {token}"

    for match in _HOST_TOKEN_RE.finditer(work):
        token = match.group(0)
        host = _normalize_host(token)
        if not _looks_like_hostname(host):
            continue
        port: int | None = None
        tail = work[match.end() : match.end() + 8]
        port_match = re.match(r":(\d{1,5})(?!\d)", tail)
        if port_match:
            candidate_port = int(port_match.group(1))
            if 1 <= candidate_port <= 65535:
                port = candidate_port
        if not _host_in_scope(host, scope, port):
            return f"command host is not within the allowed scope: {token}"
    return None

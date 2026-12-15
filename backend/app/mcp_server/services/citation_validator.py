"""URL safety (SSRF) and citation sanity checks for the research MCP server."""
from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse

BLOCKED_HOSTS = {"localhost", "metadata.google.internal", "metadata", "instance-data"}


_NAT64 = ipaddress.ip_network("64:ff9b::/96")  # DNS64/NAT64 networks return IPv4-only sites as 64:ff9b::<ipv4>


def _blocked_ip(ip: str) -> bool:
    a = ipaddress.ip_address(ip)
    if a.version == 6 and a in _NAT64:  # judge the real IPv4 inside it, not the translation prefix
        a = ipaddress.ip_address(int(a) & 0xFFFFFFFF)
        ip = str(a)
    elif a.version == 6 and a.ipv4_mapped:
        a = a.ipv4_mapped
        ip = str(a)
    return (a.is_private or a.is_loopback or a.is_link_local or a.is_reserved or a.is_multicast or a.is_unspecified
            or ip.startswith("169.254."))


def normalize_url(url: str) -> str:
    """The form holds bare addresses such as 'example.com' or 'linkedin.com/company/x'. Add https:// when no scheme is given."""
    u = (url or "").strip()
    return u if not u or "://" in u or u.lower().startswith(("mailto:", "javascript:", "data:", "file:")) else "https://" + u.lstrip("/")


def check_public_url(url: str, resolve: bool = True) -> tuple[bool, str]:
    """Allow only public http(s) URLs. Blocks private/loopback/link-local/metadata addresses."""
    try:
        p = urlparse(url)
    except ValueError:
        return False, "Unparseable URL"
    if p.scheme not in ("http", "https"):
        return False, "Only http and https are allowed"
    host = (p.hostname or "").lower()
    if not host or host in BLOCKED_HOSTS or host.endswith((".local", ".internal", ".localhost")):
        return False, "Host is not a public hostname"
    if p.username or p.password:
        return False, "Credentials in URL are not allowed"
    try:
        _ = ipaddress.ip_address(host)
        return (False, "Private or reserved IP address") if _blocked_ip(host) else (True, "ok")
    except ValueError:
        pass
    if resolve:
        try:
            for info in socket.getaddrinfo(host, p.port or (443 if p.scheme == "https" else 80), proto=socket.IPPROTO_TCP):
                if _blocked_ip(info[4][0]):
                    return False, "Host resolves to a private or reserved address"
        except socket.gaierror:
            return False, "Host does not resolve"
    return True, "ok"


def is_homepage(url: str) -> bool:
    p = urlparse(url)
    return p.path in ("", "/") and not p.query

"""SSRF protection. All inspected sites are untrusted."""
import ipaddress
import socket
from urllib.parse import urlparse


class UnsafeURL(ValueError):
    pass


def _is_public(ip_str: str) -> bool:
    ip = ipaddress.ip_address(ip_str)
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped:
        ip = mapped
    return ip.is_global and not ip.is_multicast


def resolve_public(host: str):
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        raise UnsafeURL(f"Cannot resolve host: {host}")
    ips = {i[4][0].split("%")[0] for i in infos}
    if not ips:
        raise UnsafeURL(f"No address for host: {host}")
    for ip in ips:
        if not _is_public(ip):
            raise UnsafeURL(f"Blocked: {host} resolves to a non-public address")
    return ips


def validate_url(raw: str) -> str:
    raw = (raw or "").strip()
    if not raw:
        raise UnsafeURL("URL is empty")
    if "://" not in raw:
        raw = "https://" + raw
    p = urlparse(raw)
    if p.scheme not in ("http", "https"):
        raise UnsafeURL("Only http/https URLs are allowed")
    if not p.hostname:
        raise UnsafeURL("URL has no host")
    if p.username or p.password:
        raise UnsafeURL("Credentials in URL are not allowed")
    resolve_public(p.hostname)
    return raw


class RequestGuard:
    """Checks every request the browser makes (main frame, redirects, subresources)."""

    def __init__(self):
        self.cache = {}

    def allowed(self, url: str) -> bool:
        p = urlparse(url)
        if p.scheme in ("data", "blob", "about"):
            return True
        if p.scheme not in ("http", "https", "ws", "wss") or not p.hostname:
            return False
        host = p.hostname
        if host not in self.cache:
            try:
                resolve_public(host)
                self.cache[host] = True
            except UnsafeURL:
                self.cache[host] = False
        return self.cache[host]


def install_guard(context, guard: RequestGuard, blocked_log: list):
    def handler(route):
        url = route.request.url
        if guard.allowed(url):
            route.continue_()
        else:
            blocked_log.append(url[:200])
            route.abort("blockedbyclient")

    context.route("**/*", handler)
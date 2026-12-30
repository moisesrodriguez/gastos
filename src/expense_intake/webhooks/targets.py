"""Decide where a webhook may connect to.

Companies choose the URL, so it could point to our own network (SSRF).
"""

import ipaddress
import socket
from dataclasses import dataclass

import httpx

from expense_intake.errors import InvalidInputError

MAX_URL_LENGTH = 2048
DEFAULT_PORTS = {"https": 443, "http": 80}


@dataclass(frozen=True)
class Target:
    """A URL together with the address that was checked."""

    url: httpx.URL
    address: str

    @property
    def hostname(self) -> str:
        return self.url.raw_host.decode("ascii")


def _unsafe_url() -> InvalidInputError:
    # One message for every case, so it cannot be used to explore our network.
    return InvalidInputError("invalid_webhook_url", "La URL debe ser HTTPS, pública y accesible.")


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


def _parse(raw_url: str, allow_insecure: bool) -> httpx.URL:
    try:
        url = httpx.URL(raw_url)
    except httpx.InvalidURL as error:
        raise _unsafe_url() from error
    schemes = {"https", "http"} if allow_insecure else {"https"}
    if (
        len(raw_url) > MAX_URL_LENGTH
        or url.scheme not in schemes
        or not url.raw_host
        or url.userinfo
    ):
        raise _unsafe_url()
    return url


def resolve_target(raw_url: str, *, allow_insecure: bool) -> Target:
    """Resolve and check the URL. Connect to the returned address, not to the name:
    a second lookup could give a different, private one."""
    url = _parse(raw_url, allow_insecure)
    try:
        results = socket.getaddrinfo(
            url.raw_host.decode("ascii"),
            url.port or DEFAULT_PORTS[url.scheme],
            type=socket.SOCK_STREAM,
        )
    except (OSError, UnicodeError) as error:
        raise _unsafe_url() from error
    addresses = [str(result[4][0]) for result in results]
    if not allow_insecure and not all(_is_public(address) for address in addresses):
        raise _unsafe_url()
    return Target(url, addresses[0])

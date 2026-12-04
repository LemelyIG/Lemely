"""Host checks for the URLs reference rows cite as their source.

``urlsplit`` is lenient: it accepts a backslash, a percent escape or a space in
the host, which a browser or a later parser may read as a different host. So
the netloc is checked character by character before the host is compared.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

_HOST = re.compile(r"^[a-z0-9.-]+$")


def https_host(url: str) -> str | None:
    """The lower-cased host of an https URL, or ``None`` if it is not one.

    Refused: another scheme, a port (even an empty one), credentials, a
    backslash, a percent escape or whitespace in the authority, any character
    outside ``[a-z0-9.-]`` in the host (so no IDN or punycode tricks pass as
    ASCII), and an empty label. One trailing dot (the DNS root) is dropped.
    """
    if url != url.strip() or any(c in url for c in "\t\r\n\x00"):
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != "https":
        return None
    host = parts.netloc.lower()
    if host.endswith("."):
        host = host[:-1]
    if not host or not _HOST.fullmatch(host) or "" in host.split("."):
        return None
    return host


def on_domain(host: str | None, domain: str) -> bool:
    """Whether ``host`` is ``domain`` or one of its subdomains."""
    return host is not None and (host == domain or host.endswith("." + domain))

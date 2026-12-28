"""Lightweight network helper: prefer IPv4 to avoid dead IPv6 connect hangs on Windows.

Benchmarked 2026-12-28 on Windows:
  - Upstox session check: 30.66s -> 0.74s (41x faster)
  - Yahoo global macro (6 assets): 100.27s -> 4.12s (24x faster)

Set environment variable `TL_ALLOW_IPV6=1` to keep default dual-stack resolution.
"""

from __future__ import annotations

import os
import socket


def prefer_ipv4_if_enabled() -> bool:
    """Force urllib3/requests to resolve IPv4 unless TL_ALLOW_IPV6=1 is set."""
    if os.getenv("TL_ALLOW_IPV6", "").strip() in ("1", "true", "TRUE", "yes"):
        return False
    try:
        import urllib3.util.connection as urllib3_conn

        urllib3_conn.allowed_gai_family = lambda: socket.AF_INET
        return True
    except Exception:
        return False

"""Lightweight network helper: prefer IPv4 to avoid dead IPv6 connect hangs on Windows.

Benchmarked 2026-12-28 on Windows:
  - Upstox session check: 30.66s -> 0.74s (41x faster)
  - Yahoo global macro (6 assets): 100.27s -> 4.12s (24x faster)

Set environment variable `TL_ALLOW_IPV6=1` to keep default dual-stack resolution.
"""

from __future__ import annotations

import os
import socket
import time
from typing import Any, Callable

import requests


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


def http_get_with_retry(
    url: str,
    *,
    getter: Callable[..., Any] | None = None,
    retries: int = 1,
    backoff_sec: float = 0.5,
    retry_statuses: tuple[int, ...] = (429, 500, 502, 503, 504),
    **kwargs: Any,
) -> Any:
    """Issue an HTTP GET with bounded retries on transient errors or retryable statuses.

    Passes caller kwargs verbatim so mock ``getter`` callables stay compatible.
    Never logs URLs, headers, or credentials.
    """
    fn = getter if getter is not None else requests.get
    max_retries = max(0, int(retries))
    delay = max(0.0, float(backoff_sec))
    retry_set = {int(s) for s in retry_statuses}

    for attempt in range(max_retries + 1):
        try:
            resp = fn(url, **kwargs)
        except (requests.RequestException, TimeoutError):
            if attempt >= max_retries:
                raise
            if delay > 0:
                time.sleep(delay * (attempt + 1))
            continue

        raw_status = getattr(resp, "status_code", None)
        status_code: int | None = None
        if raw_status is not None and not isinstance(raw_status, bool):
            try:
                status_code = int(raw_status)
            except (TypeError, ValueError):
                status_code = None

        if status_code in retry_set and attempt < max_retries:
            if delay > 0:
                time.sleep(delay * (attempt + 1))
            continue
        return resp

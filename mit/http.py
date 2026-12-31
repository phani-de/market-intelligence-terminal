"""Polite HTTP session for the exchange sites.

NSE and BSE sit behind Akamai bot protection. What works for a low-volume,
personal-use poller:
  * a normal desktop browser User-Agent and Accept-Language,
  * a Referer from the exchange's own site,
  * for NSE, one visit to a normal HTML page first so the session picks up the
    cookies (nsit, nseappid, bm_sv ...) that the /api/ endpoints expect,
  * at most ~1 request every few seconds, and a back-off on 401/403/429.
Do not hammer these endpoints; they block IPs that poll aggressively.
"""
from __future__ import annotations

import os
import random
import time

import requests

try:  # curl_cffi copies a real Chrome TLS fingerprint, which Akamai (BSE, NSE) checks
    from curl_cffi import requests as cffi_requests
except ImportError:  # optional: pip install curl_cffi
    cffi_requests = None

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


USING_CURL_CFFI = cffi_requests is not None


def proxy_from_env() -> dict | None:
    """Optional: route all traffic through a proxy, e.g. set MIT_PROXY=http://127.0.0.1:8080
    (also honours HTTPS_PROXY). Useful when your network filters non-browser connections."""
    p = os.getenv("MIT_PROXY") or os.getenv("HTTPS_PROXY") or os.getenv("https_proxy")
    return {"http": p, "https": p} if p else None


class PoliteSession:
    def __init__(self, min_interval: float = 3.0, timeout: float = 20.0):
        self.s = cffi_requests.Session(impersonate="chrome") if cffi_requests else requests.Session()
        px = proxy_from_env()
        if px:
            self.s.proxies.update(px)
        self.s.headers.update({
            "User-Agent": UA,
            "Accept-Language": "en-IN,en;q=0.9",
            "Accept": "application/json, text/plain, */*",
        })
        self.min_interval = min_interval
        self.timeout = timeout
        self._last = 0.0

    def _wait(self):
        gap = time.monotonic() - self._last
        if gap < self.min_interval:
            time.sleep(self.min_interval - gap + random.uniform(0, 0.5))
        self._last = time.monotonic()

    def get(self, url, *, headers=None, params=None, retries=3, warm_url=None):
        last_exc = None
        for attempt in range(retries):
            self._wait()
            try:
                r = self.s.get(url, headers=headers, params=params, timeout=self.timeout)
            except Exception as e:           # SSL error, reset, timeout: back off and retry
                last_exc = e
                time.sleep(min(20, 2 * 2 ** attempt))
                continue
            if r.status_code in (401, 403) and warm_url:
                # cookies expired or never set: refresh them from a normal page
                self._wait()
                self.s.get(warm_url, headers={"Accept": "text/html"}, timeout=self.timeout)
                continue
            if r.status_code in (429, 502, 503, 504):
                time.sleep(min(60, 5 * 2 ** attempt))
                continue
            r.raise_for_status()
            return r
        if last_exc is not None and "r" not in locals():
            raise last_exc
        r.raise_for_status()
        return r

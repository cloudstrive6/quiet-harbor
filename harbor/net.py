"""One HTTP call. No automatic retry and no redirect following: a repeated POST could post twice, and a followed
redirect would carry a login to another host. Error text never leaves this module."""
from __future__ import annotations

import http.client as hc
import json
import urllib.error
import urllib.request


class NetError(Exception):
    """No usable answer came back. The call may or may not have worked."""


class Resp:
    def __init__(self, status: int, headers: dict, body: bytes):
        self.status, self.body = status, body
        self.headers = {k.lower(): v for k, v in headers.items()}

    def json(self) -> dict:
        try:
            j = json.loads(self.body or b"{}")
        except ValueError:
            raise NetError("not json") from None
        if not isinstance(j, dict):
            raise NetError("not an object")
        return j


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def http(method: str, url: str, headers: dict | None = None, body: bytes | None = None, timeout: float = 120) -> Resp:
    r = urllib.request.Request(url, data=body, method=method, headers={"User-Agent": "Mozilla/5.0", **(headers or {})})
    try:
        with _opener.open(r, timeout=timeout) as a:
            return Resp(a.status, dict(a.headers), a.read())
    except urllib.error.HTTPError as e:
        try:
            return Resp(e.code, dict(e.headers), e.read())
        except (OSError, hc.HTTPException) as e2:
            raise NetError(type(e2).__name__) from None
    except (OSError, hc.HTTPException, ValueError) as e:
        raise NetError(type(e).__name__) from None

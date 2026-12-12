"""Bounded HTTPS requests. Errors deliberately exclude URLs, bodies and credentials."""

import json
import math
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

MAX_BYTES = 1_048_576
MAX_TIMEOUT_SECONDS = 120


class TransportError(RuntimeError):
    pass


class TransientReadError(TransportError):
    """A read-only request can be retried within the caller's deadline."""


def https_url(value: str) -> str:
    try:
        parsed = urllib.parse.urlsplit(value)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.fragment
            or any(c.isspace() for c in value)
        ):
            raise ValueError
        _ = parsed.port
    except ValueError:
        raise TransportError("invalid HTTPS endpoint") from None
    return value


def credential(value: str) -> str:
    if not isinstance(value, str) or not value or any(c.isspace() for c in value):
        raise TransportError("missing or malformed credential")
    return value


def redact(text: str, secrets: list[str]) -> str:
    """Remove known secrets from a string that might be stored or printed."""

    redacted = text
    for secret in sorted((item for item in secrets if item), key=len, reverse=True):
        redacted = redacted.replace(secret, "[redacted]")
    return redacted


def _hostname_is_loopback(hostname: str | None) -> bool:
    return hostname in {"localhost", "127.0.0.1", "::1"}


def endpoint(value: str, *, allow_loopback_http: bool = False) -> str:
    """Accept HTTPS, or HTTP only when the host is exactly loopback."""

    try:
        parsed = urllib.parse.urlsplit(value)
        loopback_http = (
            allow_loopback_http
            and parsed.scheme == "http"
            and _hostname_is_loopback(parsed.hostname)
        )
        if not loopback_http and parsed.scheme != "https":
            raise ValueError
        if (
            not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.fragment
            or parsed.query
            or any(c.isspace() for c in value)
        ):
            raise ValueError
        _ = parsed.port
    except ValueError:
        raise TransportError("invalid endpoint") from None
    if parsed.scheme == "https":
        return https_url(value)
    return value


@dataclass(frozen=True)
class HttpResponse:
    """A completed HTTP call. Error bodies are data for the caller, not log text."""

    status: int
    body: dict
    retry_after: float | None = None


def _retry_after(headers) -> float | None:
    if headers is None:
        return None
    raw = headers.get("Retry-After")
    if raw is None:
        return None
    try:
        seconds = float(str(raw).strip())
    except ValueError:
        return None
    if not math.isfinite(seconds) or seconds < 0:
        return None
    return seconds


def _json_object(raw: bytes) -> dict:
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except ValueError:
        raise TransportError("response was invalid") from None
    if not isinstance(value, dict):
        raise TransportError("expected JSON object")
    return value


def _bounded_timeout(timeout: float) -> float:
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or timeout <= 0
        or timeout > MAX_TIMEOUT_SECONDS
    ):
        raise TransportError("invalid timeout")
    return float(timeout)


def _check_headers(headers: dict) -> None:
    for key, value in headers.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise TransportError("invalid header")
        if any(c in f"{key}{value}" for c in "\r\n\x00"):
            raise TransportError("invalid header")


def exchange(
    method: str,
    url: str,
    headers: dict,
    body: bytes | None = None,
    *,
    timeout: float = 45,
    allow_loopback_http: bool = False,
) -> HttpResponse:
    """Like ``request``, but HTTP error statuses are returned so a 429 can be honored.

    Failures still omit the URL, the body, and header values. A 429 ``Retry-After``
    of a finite non-negative number of seconds is the only header value returned.
    """

    endpoint(url, allow_loopback_http=allow_loopback_http)
    _check_headers(headers)
    timeout = _bounded_timeout(timeout)
    if body is not None and len(body) > MAX_BYTES:
        raise TransportError("request exceeds size limit")
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    status = 0
    raw = b""
    retry_after = None
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=timeout) as response:
            raw = response.read(MAX_BYTES + 1)
            status = int(response.status)
            retry_after = _retry_after(response.headers)
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
        retry_after = _retry_after(exc.headers)
        try:
            raw = exc.read(MAX_BYTES + 1)
        except OSError:
            raw = b""
        exc.close()
    except (OSError, ValueError, urllib.error.URLError):
        raise TransportError(
            "request failed or response was invalid; delivery may be uncertain"
        ) from None
    if len(raw) > MAX_BYTES:
        raise TransportError("response exceeds size limit")
    if status >= 400:
        try:
            parsed = _json_object(raw)
        except TransportError:
            parsed = {}
        return HttpResponse(status=status, body=parsed, retry_after=retry_after)
    try:
        parsed = _json_object(raw)
    except TransportError:
        raise TransportError("response was invalid") from None
    return HttpResponse(status=status, body=parsed, retry_after=retry_after)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise TransportError("redirect refused")


def request(
    method: str, url: str, headers: dict, body: bytes | None = None, *, parse_json=True
) -> dict:
    https_url(url)
    if body is not None and len(body) > MAX_BYTES:
        raise TransportError("request exceeds size limit")
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=45) as response:
            raw = response.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise TransportError("response exceeds size limit")
            if not raw or not parse_json:
                return {}
            value = json.loads(raw)
            if not isinstance(value, dict):
                raise TransportError("expected JSON object")
            return value
    except urllib.error.HTTPError as exc:
        code = exc.code
        exc.close()
        if method == "GET" and code in {408, 429, 500, 502, 503, 504}:
            raise TransientReadError(f"temporary HTTP read failure ({code})") from None
        raise TransportError(f"HTTP request rejected ({code})") from None
    except OSError:
        if method == "GET":
            raise TransientReadError("temporary network read failure") from None
        raise TransportError("request failed; delivery may be uncertain") from None
    except ValueError:
        raise TransportError(
            "request failed or response was invalid; delivery may be uncertain"
        ) from None


def encoded(value: dict) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def notify(method: str, url: str, headers: dict, body: bytes | None = None) -> dict:
    """A webhook acknowledgment need not contain JSON, and is not an agent answer."""
    return request(method, url, headers, body, parse_json=False)

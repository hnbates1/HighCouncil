"""Bounded HTTPS requests. Errors deliberately exclude URLs, bodies and credentials."""

import json
import urllib.error
import urllib.parse
import urllib.request

MAX_BYTES = 1_048_576


class TransportError(RuntimeError):
    pass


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
        raise TransportError(f"HTTP request rejected ({code})") from None
    except (OSError, ValueError, urllib.error.URLError):
        raise TransportError(
            "request failed or response was invalid; delivery may be uncertain"
        ) from None


def encoded(value: dict) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def notify(method: str, url: str, headers: dict, body: bytes | None = None) -> dict:
    """A webhook acknowledgment need not contain JSON, and is not an agent answer."""
    return request(method, url, headers, body, parse_json=False)

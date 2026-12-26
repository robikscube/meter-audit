"""Security controls for remote MCP hosting (sandboxing, auth, rate limiting, SSRF).

Pure protocol/security boundary module: zero M&V math, zero ingestion parsing,
and zero hidden cross-request state. All middlewares are pure ASGI 3.0 callables
so Streamable HTTP and SSE responses are never buffered or broken.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hmac
import ipaddress
import json
import math
import os
import re
import socket
import tempfile
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable, Iterator, Mapping, MutableMapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any
from urllib.parse import urlsplit

import httpx

DEFAULT_ALLOWED_EXTENSIONS: frozenset[str] = frozenset({".csv", ".xlsx", ".xls", ".pdf", ".xml"})
DEFAULT_ALLOWED_MIME_TYPES: frozenset[str] = frozenset(
    {
        "text/csv",
        "application/csv",
        "text/plain",
        "application/vnd.ms-excel",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/pdf",
        "application/xml",
        "text/xml",
        "application/atom+xml",
        "application/octet-stream",
    }
)
DEFAULT_ALLOWED_EGRESS_HOSTS: frozenset[str] = frozenset(
    {
        "power.larc.nasa.gov",
        "www.ncei.noaa.gov",
        "ncei.noaa.gov",
        "api.weather.gc.ca",
        "re.jrc.ec.europa.eu",
    }
)

_WINDOWS_RESERVED_NAMES: frozenset[str] = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)
_SAFE_CHAR_RE = re.compile(r"[^A-Za-z0-9._-]+")
_DATA_URI_RE = re.compile(r"^data:([^;,]+);base64,(.*)$", re.DOTALL | re.IGNORECASE)
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_EXECUTABLE_PREFIXES: tuple[bytes, ...] = (
    b"MZ",
    b"\x7fELF",
    b"\xca\xfe\xba\xbe",
    b"\xfe\xed\xfa\xce",
    b"\xfe\xed\xfa\xcf",
    b"\xcf\xfa\xed\xfe",
    b"\xce\xfa\xed\xfe",
    b"#!",
)

Scope = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[MutableMapping[str, Any]]]
Send = Callable[[MutableMapping[str, Any]], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]
DnsResolver = Callable[[str], list[str]]


class SecurityValidationError(ValueError):
    """Raised when an input fails remote sandboxing, upload, or SSRF validation."""


@dataclass(frozen=True, slots=True)
class RemoteSecurityConfig:
    """Immutable security configuration for remote MCP server deployments."""

    remote_mode: bool = False
    api_keys: frozenset[str] = frozenset()
    max_upload_bytes: int = 10 * 1024 * 1024
    rate_limit_requests: int = 60
    rate_limit_window_s: float = 60.0
    request_timeout_s: float = 60.0
    allowed_extensions: frozenset[str] = DEFAULT_ALLOWED_EXTENSIONS
    allowed_egress_hosts: frozenset[str] = DEFAULT_ALLOWED_EGRESS_HOSTS
    max_rate_limit_clients: int = 10_000
    allow_insecure_no_auth: bool = False
    max_http_body_bytes: int | None = None
    workspace_dir: Path | None = None
    extra_allowed_read_dirs: tuple[Path, ...] = ()

    def __post_init__(self) -> None:
        if self.max_upload_bytes <= 0:
            raise ValueError("max_upload_bytes must be positive.")
        if self.rate_limit_requests <= 0:
            raise ValueError("rate_limit_requests must be positive.")
        if self.rate_limit_window_s <= 0 or not math.isfinite(self.rate_limit_window_s):
            raise ValueError("rate_limit_window_s must be a positive finite number.")
        if self.request_timeout_s <= 0 or not math.isfinite(self.request_timeout_s):
            raise ValueError("request_timeout_s must be a positive finite number.")
        if self.max_rate_limit_clients <= 0:
            raise ValueError("max_rate_limit_clients must be positive.")
        if self.max_http_body_bytes is not None and self.max_http_body_bytes <= 0:
            raise ValueError("max_http_body_bytes must be positive when set.")

        normalized_keys = frozenset(k for k in (key.strip() for key in self.api_keys) if k)
        normalized_exts = frozenset(
            ext.strip().lower() if ext.strip().startswith(".") else f".{ext.strip().lower()}"
            for ext in self.allowed_extensions
            if ext.strip()
        )
        normalized_hosts = frozenset(
            host.strip().rstrip(".").lower()
            for host in self.allowed_egress_hosts
            if host.strip()
        )
        normalized_workspace = Path(self.workspace_dir) if self.workspace_dir is not None else None
        normalized_extra_reads = tuple(Path(p) for p in self.extra_allowed_read_dirs)
        object.__setattr__(self, "api_keys", normalized_keys)
        object.__setattr__(self, "allowed_extensions", normalized_exts)
        object.__setattr__(self, "allowed_egress_hosts", normalized_hosts)
        object.__setattr__(self, "workspace_dir", normalized_workspace)
        object.__setattr__(self, "extra_allowed_read_dirs", normalized_extra_reads)

    @property
    def effective_max_http_body_bytes(self) -> int:
        """Return max allowed HTTP request body size including base64/JSON overhead."""
        if self.max_http_body_bytes is not None:
            return self.max_http_body_bytes
        return math.ceil(self.max_upload_bytes * 4 / 3) + 1024 * 1024

    @property
    def auth_required(self) -> bool:
        """Return True when incoming HTTP requests must present a valid API key."""
        return bool(self.api_keys) or (self.remote_mode and not self.allow_insecure_no_auth)


def _contains_control_chars(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def validate_safe_identifier(value: str, *, field_name: str = "identifier") -> str:
    """Validate an identifier (e.g., model ID or bundle ID) used inside filenames."""
    if not value or not value.strip():
        raise SecurityValidationError(f"{field_name} must not be empty.")
    if "\x00" in value or _contains_control_chars(value):
        raise SecurityValidationError(f"{field_name} contains disallowed control characters.")
    if ".." in value or "/" in value or "\\" in value or _WINDOWS_DRIVE_RE.match(value):
        raise SecurityValidationError(f"{field_name} contains disallowed path characters.")
    return value.strip()


def validate_path_string(value: str, *, field_name: str = "path") -> str:
    """Reject null bytes, traversal segments, and control characters in a path string."""
    if not value or not value.strip():
        raise SecurityValidationError(f"{field_name} must not be empty.")
    if "\x00" in value or _contains_control_chars(value):
        raise SecurityValidationError(f"{field_name} contains disallowed null/control characters.")
    parts = re.split(r"[/\\]", value)
    if ".." in parts:
        raise SecurityValidationError(f"{field_name} must not contain '..' path traversal.")
    return value


def _is_within_any_root(candidate: Path, allowed_roots: tuple[Path, ...]) -> bool:
    """Return True if canonical candidate resides strictly within any allowed root."""
    for root in allowed_roots:
        try:
            if candidate.is_relative_to(root):
                return True
        except ValueError:
            # Windows raises ValueError when comparing paths on different drives or UNC vs drive.
            continue
    return False


def _deepest_existing_ancestor(path: Path) -> Path | None:
    """Walk upward from ``path`` to locate the deepest existing path or dangling symlink."""
    current = path
    while True:
        try:
            if current.is_symlink() or current.exists() or os.path.lexists(current):
                return current
        except OSError:
            pass
        parent = current.parent
        if parent == current:
            return None
        current = parent


def resolve_workspace_path(
    raw_path: str,
    *,
    workspace_dir: Path,
    allow_missing: bool = False,
    extra_allowed_roots: tuple[Path, ...] = (),
) -> Path:
    """Canonicalize ``raw_path`` and enforce strict containment inside ``workspace_dir``.

    Defeats empty strings, null/control bytes, UNC paths (``\\\\server\\share`` and
    ``//server/share``), Windows cross-drive and drive-relative paths, ``../`` escapes,
    prefix collisions (e.g., ``workspace_evil`` vs ``workspace``), live symlink escapes,
    and dangling symlink escapes pointing outside ``workspace_dir`` (or
    ``extra_allowed_roots`` for read-only calls).
    """
    if not raw_path or not raw_path.strip():
        raise SecurityValidationError("path must not be empty.")
    if "\x00" in raw_path or _contains_control_chars(raw_path):
        raise SecurityValidationError("path contains disallowed null/control characters.")

    normalized_raw = raw_path.strip()
    if normalized_raw.startswith(("\\\\", "//")):
        raise SecurityValidationError(
            f"UNC or network path '{raw_path}' is outside allowed workspace directory."
        )

    win_path = PureWindowsPath(normalized_raw)
    if os.name == "nt" and win_path.drive and not win_path.root:
        raise SecurityValidationError(
            f"Drive-relative path '{raw_path}' is not allowed inside workspace containment."
        )

    try:
        allowed_roots = tuple(
            Path(root).resolve(strict=False) for root in (workspace_dir, *extra_allowed_roots)
        )
    except (OSError, RuntimeError) as exc:
        raise SecurityValidationError(f"Failed to resolve workspace root: {exc}") from exc

    base_root = allowed_roots[0]
    candidate_input = Path(raw_path)
    raw_target = candidate_input if candidate_input.is_absolute() else (base_root / candidate_input)

    # Check the deepest existing ancestor (including dangling symlinks) BEFORE returning
    # non-existent targets so a dangling symlink escaping the root is always caught.
    ancestor = _deepest_existing_ancestor(raw_target)
    if ancestor is not None:
        try:
            resolved_ancestor = ancestor.resolve(strict=False)
        except (OSError, RuntimeError) as exc:
            raise SecurityValidationError(
                f"Failed to resolve ancestor for path '{raw_path}': {exc}"
            ) from exc
        if not _is_within_any_root(resolved_ancestor, allowed_roots):
            raise SecurityValidationError(
                f"Path '{raw_path}' escapes allowed workspace directory '{base_root}'."
            )

    try:
        resolved_target = raw_target.resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        raise SecurityValidationError(
            f"Failed to resolve path '{raw_path}': {exc}"
        ) from exc

    if not _is_within_any_root(resolved_target, allowed_roots):
        raise SecurityValidationError(
            f"Path '{raw_path}' escapes allowed workspace directory '{base_root}'."
        )

    if not allow_missing and not resolved_target.exists():
        raise SecurityValidationError(
            f"Path '{raw_path}' does not exist inside allowed workspace directory '{base_root}'."
        )

    return resolved_target


def reject_host_path_in_remote_mode(
    value: str | None,
    *,
    field_name: str,
    remote_mode: bool,
) -> None:
    """Reject arbitrary host filesystem paths when running in remote mode.

    In local mode, still guards against null bytes and control characters.
    In remote mode, rejects any non-None caller-supplied path including traversal,
    absolute POSIX/Windows paths, UNC paths, and drive-prefixed paths.
    """
    if value is None:
        return
    if "\x00" in value or _contains_control_chars(value):
        raise SecurityValidationError(f"{field_name} contains disallowed null/control characters.")
    if remote_mode:
        raise SecurityValidationError(
            f"{field_name} is disabled in remote mode; use inline base64 payloads "
            "or server-managed identifiers."
        )


def is_traversal_or_absolute_path(value: str) -> bool:
    """Return True if value contains null bytes, '..', or absolute POSIX/Windows/UNC prefixes."""
    if "\x00" in value or _contains_control_chars(value):
        return True
    if value.startswith(("/", "\\")):
        return True
    if _WINDOWS_DRIVE_RE.match(value):
        return True
    return ".." in re.split(r"[/\\]", value)


def sanitize_upload_filename(
    filename: str,
    *,
    allowed_extensions: frozenset[str] = DEFAULT_ALLOWED_EXTENSIONS,
) -> str:
    """Validate and sanitize an uploaded filename against traversal and extension abuse."""
    if not filename or not filename.strip():
        raise SecurityValidationError("filename must not be empty.")
    if "\x00" in filename or _contains_control_chars(filename):
        raise SecurityValidationError("filename contains disallowed null/control characters.")
    if ".." in re.split(r"[/\\]", filename):
        raise SecurityValidationError("filename must not contain '..' path traversal.")
    if filename.startswith(("/", "\\")) or _WINDOWS_DRIVE_RE.match(filename):
        raise SecurityValidationError("filename must not be an absolute or drive-prefixed path.")

    # Strip any remaining benign relative directory prefixes across POSIX and Windows syntax.
    posix_name = PurePosixPath(filename).name
    basename = PureWindowsPath(posix_name).name.strip()
    if not basename or basename in {".", ".."}:
        raise SecurityValidationError("filename did not contain a valid base filename.")

    suffix = PurePosixPath(basename).suffix.lower()
    normalized_exts = {ext.lower() for ext in allowed_extensions}
    if not suffix or suffix not in normalized_exts:
        raise SecurityValidationError(
            f"Unsupported file extension '{suffix or '<none>'}'. "
            f"Allowed: {', '.join(sorted(normalized_exts))}."
        )

    raw_stem = basename[: -len(suffix)]
    safe_stem = _SAFE_CHAR_RE.sub("_", raw_stem).strip("._-")
    if not safe_stem:
        safe_stem = "upload"
    if safe_stem.upper() in _WINDOWS_RESERVED_NAMES:
        raise SecurityValidationError(f"filename uses reserved device name '{safe_stem}'.")
    return f"{safe_stem[:120]}{suffix}"


def _extract_base64_and_mime(inline_content_base64: str) -> tuple[str, str | None]:
    stripped = inline_content_base64.strip()
    if not stripped:
        raise SecurityValidationError("inline_content_base64 must not be empty.")
    match = _DATA_URI_RE.match(stripped)
    if match:
        mime = match.group(1).strip().lower()
        payload = match.group(2)
        return payload, mime
    if stripped.lower().startswith("data:"):
        raise SecurityValidationError("Malformed data URI prefix; expected base64 encoding.")
    return stripped, None


def _validate_decoded_payload(raw_bytes: bytes, *, extension: str, mime: str | None) -> None:
    if mime is not None and mime not in DEFAULT_ALLOWED_MIME_TYPES:
        raise SecurityValidationError(f"Disallowed upload MIME type '{mime}'.")
    if not raw_bytes:
        raise SecurityValidationError("Uploaded file payload must not be empty.")
    for prefix in _EXECUTABLE_PREFIXES:
        if raw_bytes.startswith(prefix):
            raise SecurityValidationError("Executable file payloads are not allowed.")
    if extension == ".xml":
        upper_sample = raw_bytes.upper()
        if b"<!ENTITY" in upper_sample:
            raise SecurityValidationError("XML entity declarations (XXE) are not allowed.")


@contextmanager
def ephemeral_uploaded_file(
    inline_content_base64: str,
    filename: str,
    *,
    config: RemoteSecurityConfig | None = None,
    max_upload_bytes: int | None = None,
    allowed_extensions: frozenset[str] | None = None,
    mime_type: str | None = None,
) -> Iterator[Path]:
    """Decode a base64 upload into an isolated temporary directory and always delete it.

    Guarantees strict pre-decode and post-decode size caps, safe filename sanitization,
    extension/MIME validation, XXE rejection, and immediate cleanup in ``finally``.
    """
    effective_max = (
        max_upload_bytes
        if max_upload_bytes is not None
        else (config.max_upload_bytes if config is not None else 10 * 1024 * 1024)
    )
    effective_exts = (
        allowed_extensions
        if allowed_extensions is not None
        else (config.allowed_extensions if config is not None else DEFAULT_ALLOWED_EXTENSIONS)
    )

    safe_name = sanitize_upload_filename(filename, allowed_extensions=effective_exts)
    extension = PurePosixPath(safe_name).suffix.lower()

    payload_text, data_uri_mime = _extract_base64_and_mime(inline_content_base64)
    declared_mime = mime_type.strip().lower() if mime_type else data_uri_mime
    if declared_mime is not None and declared_mime not in DEFAULT_ALLOWED_MIME_TYPES:
        raise SecurityValidationError(f"Disallowed upload MIME type '{declared_mime}'.")

    # Pre-decode cap prevents allocating unbounded memory for oversized base64 strings.
    max_b64_chars = math.ceil(effective_max * 4 / 3) + 4
    compact_payload = "".join(payload_text.split())
    if len(compact_payload) > max_b64_chars:
        raise SecurityValidationError(
            f"Uploaded payload exceeds maximum allowed size of {effective_max} bytes."
        )

    try:
        raw_bytes = base64.b64decode(compact_payload, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise SecurityValidationError("inline_content_base64 is not valid base64 data.") from exc

    if len(raw_bytes) > effective_max:
        raise SecurityValidationError(
            f"Decoded upload size ({len(raw_bytes)} bytes) exceeds limit of {effective_max} bytes."
        )

    _validate_decoded_payload(raw_bytes, extension=extension, mime=declared_mime)

    tmpdir = tempfile.TemporaryDirectory(prefix="meter_audit_upload_")
    try:
        target = Path(tmpdir.name) / safe_name
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_BINARY"):
            flags |= os.O_BINARY
        fd = os.open(target, flags, 0o600)
        try:
            os.write(fd, raw_bytes)
        finally:
            os.close(fd)
        yield target
    finally:
        tmpdir.cleanup()


def _default_dns_resolver(hostname: str) -> list[str]:
    infos = socket.getaddrinfo(hostname, 443, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos if info[4]]


def _is_forbidden_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        return _is_forbidden_ip(ip_obj.ipv4_mapped)
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def validate_egress_url(
    url: str,
    *,
    allowed_hosts: frozenset[str] = DEFAULT_ALLOWED_EGRESS_HOSTS,
    resolve_dns: bool = False,
    resolver: DnsResolver | None = None,
) -> str:
    """Validate an outbound weather API URL against a strict HTTPS SSRF allowlist."""
    if not url or not url.strip():
        raise SecurityValidationError("Outbound URL must not be empty.")
    if _contains_control_chars(url) or "\\" in url or any(ch.isspace() for ch in url):
        raise SecurityValidationError("Outbound URL contains disallowed characters.")

    parsed = urlsplit(url)
    if parsed.scheme.lower() != "https":
        raise SecurityValidationError(
            f"Disallowed URL scheme '{parsed.scheme or '<none>'}'; only https is permitted."
        )
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise SecurityValidationError("Credentials in outbound URLs are not allowed.")

    hostname = parsed.hostname
    if not hostname:
        raise SecurityValidationError("Outbound URL is missing a valid hostname.")

    if parsed.port is not None and parsed.port != 443:
        raise SecurityValidationError(f"Disallowed outbound port {parsed.port}; only 443 allowed.")

    normalized_host = hostname.rstrip(".").lower()

    # Reject all IP literals outright (loopback, RFC1918, link-local, unspecified, IPv4-mapped).
    try:
        ipaddress.ip_address(normalized_host)
    except ValueError:
        pass
    else:
        raise SecurityValidationError(f"IP literal egress target '{normalized_host}' is blocked.")

    normalized_allowlist = {h.strip().rstrip(".").lower() for h in allowed_hosts if h.strip()}
    if normalized_host not in normalized_allowlist:
        raise SecurityValidationError(
            f"Outbound host '{normalized_host}' is not in the egress allowlist."
        )

    if resolve_dns:
        lookup = resolver or _default_dns_resolver
        try:
            resolved_ips = lookup(normalized_host)
        except OSError as exc:
            raise SecurityValidationError(
                f"DNS resolution failed for '{normalized_host}'."
            ) from exc
        if not resolved_ips:
            raise SecurityValidationError(f"DNS returned no addresses for '{normalized_host}'.")
        for ip_text in resolved_ips:
            try:
                ip_obj = ipaddress.ip_address(ip_text)
            except ValueError as exc:
                raise SecurityValidationError(
                    f"DNS returned invalid IP literal '{ip_text}'."
                ) from exc
            if _is_forbidden_ip(ip_obj):
                raise SecurityValidationError(
                    f"Outbound host '{normalized_host}' resolved to blocked IP '{ip_text}'."
                )

    return url


def validate_egress_redirect(
    redirect_url: str,
    *,
    allowed_hosts: frozenset[str] = DEFAULT_ALLOWED_EGRESS_HOSTS,
    resolve_dns: bool = False,
    resolver: DnsResolver | None = None,
) -> str:
    """Validate an HTTP redirect ``Location`` target against the SSRF allowlist."""
    return validate_egress_url(
        redirect_url,
        allowed_hosts=allowed_hosts,
        resolve_dns=resolve_dns,
        resolver=resolver,
    )


def build_egress_httpx_event_hooks(
    *,
    allowed_hosts: frozenset[str] = DEFAULT_ALLOWED_EGRESS_HOSTS,
    resolve_dns: bool = False,
    resolver: DnsResolver | None = None,
) -> dict[str, list[Callable[..., Any]]]:
    """Return synchronous ``httpx`` event hooks enforcing SSRF validation on requests/redirects."""

    def _on_request(request: httpx.Request) -> None:
        validate_egress_url(
            str(request.url),
            allowed_hosts=allowed_hosts,
            resolve_dns=resolve_dns,
            resolver=resolver,
        )

    def _on_response(response: httpx.Response) -> None:
        if response.is_redirect:
            location = response.headers.get("location")
            if location:
                resolved = str(response.url.join(location))
                validate_egress_redirect(
                    resolved,
                    allowed_hosts=allowed_hosts,
                    resolve_dns=resolve_dns,
                    resolver=resolver,
                )

    return {"request": [_on_request], "response": [_on_response]}


def extract_presented_api_key(headers: Sequence[tuple[bytes, bytes]]) -> str | None:
    """Extract a credential from ``Authorization: Bearer <key>`` or ``X-API-Key``."""
    auth_values: list[str] = []
    api_key_values: list[str] = []
    for raw_name, raw_value in headers:
        name = raw_name.lower()
        if name == b"authorization":
            auth_values.append(raw_value.decode("latin-1").strip())
        elif name == b"x-api-key":
            api_key_values.append(raw_value.decode("latin-1").strip())

    if auth_values:
        if len(auth_values) != 1:
            return None
        scheme, _, token = auth_values[0].partition(" ")
        if scheme.lower() != "bearer" or not token.strip() or " " in token.strip():
            return None
        return token.strip()

    if api_key_values:
        if len(api_key_values) != 1 or not api_key_values[0]:
            return None
        return api_key_values[0]

    return None


def verify_api_key(presented: str | None, valid_keys: frozenset[str]) -> bool:
    """Verify an API key in constant time across all configured valid keys."""
    if not presented or not valid_keys:
        return False
    presented_bytes = presented.encode("utf-8")
    matched = False
    for candidate in valid_keys:
        if hmac.compare_digest(presented_bytes, candidate.encode("utf-8")):
            matched = True
    return matched


async def _send_json_error(
    send: Send,
    status_code: int,
    error_code: str,
    message: str,
    *,
    extra_headers: list[tuple[bytes, bytes]] | None = None,
) -> None:
    body = json.dumps({"error": error_code, "message": message}).encode("utf-8")
    headers: list[tuple[bytes, bytes]] = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("ascii")),
        (b"x-content-type-options", b"nosniff"),
        (b"cache-control", b"no-store"),
        (b"x-frame-options", b"DENY"),
    ]
    if extra_headers:
        headers.extend(extra_headers)
    await send({"type": "http.response.start", "status": status_code, "headers": headers})
    await send({"type": "http.response.body", "body": body})


class SecurityHeadersMiddleware:
    """Pure ASGI middleware adding hardened response headers."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        async def _send_with_headers(message: MutableMapping[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                existing = list(message.get("headers", ()))
                present = {k.lower() for k, _ in existing}
                defaults = (
                    (b"x-content-type-options", b"nosniff"),
                    (b"x-frame-options", b"DENY"),
                    (b"cache-control", b"no-store"),
                    (b"referrer-policy", b"no-referrer"),
                )
                for header_name, header_val in defaults:
                    if header_name not in present:
                        existing.append((header_name, header_val))
                message = {**message, "headers": existing}
            await send(message)

        await self.app(scope, receive, _send_with_headers)


class ApiKeyAuthMiddleware:
    """Pure ASGI middleware enforcing constant-time Bearer / ``X-API-Key`` auth."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        valid_keys: frozenset[str],
        exempt_paths: frozenset[str] = frozenset({"/health"}),
    ) -> None:
        self.app = app
        self.valid_keys = valid_keys
        self.exempt_paths = exempt_paths

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        if scope.get("path", "") in self.exempt_paths:
            await self.app(scope, receive, send)
            return

        headers: Sequence[tuple[bytes, bytes]] = scope.get("headers", ())
        presented = extract_presented_api_key(headers)
        if not verify_api_key(presented, self.valid_keys):
            await _send_json_error(
                send,
                401,
                "unauthorized",
                "Missing or invalid API credentials.",
                extra_headers=[(b"www-authenticate", b"Bearer")],
            )
            return

        await self.app(scope, receive, send)


class SlidingWindowRateLimiter:
    """Bounded-memory per-client sliding-window rate limiter."""

    def __init__(
        self,
        *,
        max_requests: int = 60,
        window_s: float = 60.0,
        max_clients: int = 10_000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_requests <= 0:
            raise ValueError("max_requests must be positive.")
        if window_s <= 0:
            raise ValueError("window_s must be positive.")
        if max_clients <= 0:
            raise ValueError("max_clients must be positive.")
        self.max_requests = max_requests
        self.window_s = window_s
        self.max_clients = max_clients
        self._clock = clock
        self._lock = threading.Lock()
        self._buckets: OrderedDict[str, deque[float]] = OrderedDict()

    def allow(self, client_key: str) -> tuple[bool, float]:
        """Return ``(allowed, retry_after_seconds)`` for ``client_key``."""
        now = self._clock()
        cutoff = now - self.window_s
        with self._lock:
            bucket = self._buckets.get(client_key)
            if bucket is None:
                while len(self._buckets) >= self.max_clients:
                    self._buckets.popitem(last=False)
                bucket = deque()
                self._buckets[client_key] = bucket
            else:
                self._buckets.move_to_end(client_key)

            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) >= self.max_requests:
                retry_after = max(0.0, (bucket[0] + self.window_s) - now)
                return False, retry_after

            bucket.append(now)
            return True, 0.0

    @property
    def tracked_clients(self) -> int:
        """Return the current number of tracked client buckets (bounded by ``max_clients``)."""
        with self._lock:
            return len(self._buckets)


class SlidingWindowRateLimitMiddleware:
    """Pure ASGI middleware enforcing per-client sliding-window rate limits (HTTP 429)."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        limiter: SlidingWindowRateLimiter,
        exempt_paths: frozenset[str] = frozenset({"/health"}),
    ) -> None:
        self.app = app
        self.limiter = limiter
        self.exempt_paths = exempt_paths

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        if scope.get("path", "") in self.exempt_paths:
            await self.app(scope, receive, send)
            return

        client = scope.get("client")
        client_key = str(client[0]) if client and client[0] else "unknown"
        allowed, retry_after = self.limiter.allow(client_key)
        if not allowed:
            retry_header = str(max(1, math.ceil(retry_after))).encode("ascii")
            await _send_json_error(
                send,
                429,
                "rate_limit_exceeded",
                "Rate limit exceeded. Retry after cooldown.",
                extra_headers=[(b"retry-after", retry_header)],
            )
            return

        await self.app(scope, receive, send)


class RequestTimeoutMiddleware:
    """Pure ASGI middleware enforcing a request deadline (HTTP 504 on timeout)."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        timeout_s: float = 60.0,
        exempt_paths: frozenset[str] = frozenset({"/health"}),
    ) -> None:
        if timeout_s <= 0:
            raise ValueError("timeout_s must be positive.")
        self.app = app
        self.timeout_s = timeout_s
        self.exempt_paths = exempt_paths

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        if scope.get("path", "") in self.exempt_paths:
            await self.app(scope, receive, send)
            return

        response_started = False

        async def _tracking_send(message: MutableMapping[str, Any]) -> None:
            nonlocal response_started
            if message.get("type") == "http.response.start":
                response_started = True
            await send(message)

        try:
            await asyncio.wait_for(self.app(scope, receive, _tracking_send), timeout=self.timeout_s)
        except TimeoutError:
            if not response_started:
                await _send_json_error(
                    send,
                    504,
                    "gateway_timeout",
                    "Request exceeded the configured processing timeout.",
                )


class RequestBodySizeLimitMiddleware:
    """Pure ASGI middleware enforcing a hard HTTP request body size cap (HTTP 413)."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        max_body_bytes: int,
        exempt_paths: frozenset[str] = frozenset({"/health"}),
    ) -> None:
        if max_body_bytes <= 0:
            raise ValueError("max_body_bytes must be positive.")
        self.app = app
        self.max_body_bytes = max_body_bytes
        self.exempt_paths = exempt_paths

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        if scope.get("path", "") in self.exempt_paths:
            await self.app(scope, receive, send)
            return

        for raw_name, raw_value in scope.get("headers", ()):
            if raw_name.lower() == b"content-length":
                try:
                    content_length = int(raw_value.decode("ascii").strip())
                except ValueError:
                    await _send_json_error(
                        send, 400, "invalid_content_length", "Invalid Content-Length header."
                    )
                    return
                if content_length < 0:
                    await _send_json_error(
                        send, 400, "invalid_content_length", "Negative Content-Length header."
                    )
                    return
                if content_length > self.max_body_bytes:
                    await _send_json_error(
                        send,
                        413,
                        "payload_too_large",
                        f"Request body exceeds limit of {self.max_body_bytes} bytes.",
                    )
                    return
                break

        # Skip body pre-read on methods without request bodies (e.g., GET SSE streams).
        if scope.get("method", "").upper() in {"GET", "HEAD", "OPTIONS", "DELETE"}:
            await self.app(scope, receive, send)
            return

        chunks: list[bytes] = []
        bytes_seen = 0
        while True:
            message = await receive()
            msg_type = message.get("type")
            if msg_type == "http.disconnect":
                return
            if msg_type != "http.request":
                continue
            chunk: bytes = message.get("body", b"")
            bytes_seen += len(chunk)
            if bytes_seen > self.max_body_bytes:
                await _send_json_error(
                    send,
                    413,
                    "payload_too_large",
                    f"Request body exceeds limit of {self.max_body_bytes} bytes.",
                )
                return
            chunks.append(chunk)
            if not message.get("more_body", False):
                break

        body_bytes = b"".join(chunks)
        body_sent = False

        async def _replay_receive() -> MutableMapping[str, Any]:
            nonlocal body_sent
            if not body_sent:
                body_sent = True
                return {"type": "http.request", "body": body_bytes, "more_body": False}
            return await receive()

        await self.app(scope, _replay_receive, send)


def load_security_config_from_env(
    *,
    remote_mode: bool = False,
    allow_insecure_no_auth: bool = False,
    workspace_dir: Path | None = None,
    extra_allowed_read_dirs: tuple[Path, ...] = (),
    env: Mapping[str, str] | None = None,
) -> RemoteSecurityConfig:
    """Build a ``RemoteSecurityConfig`` from environment variables (fail-closed)."""
    source = os.environ if env is None else env
    keys: set[str] = set()
    primary = source.get("METER_AUDIT_API_KEY", "").strip()
    if primary:
        keys.add(primary)
    extra = source.get("METER_AUDIT_API_KEYS", "")
    for item in extra.split(","):
        cleaned = item.strip()
        if cleaned:
            keys.add(cleaned)

    env_remote = source.get("METER_AUDIT_REMOTE_MODE", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    env_insecure = source.get("METER_AUDIT_ALLOW_INSECURE_NO_AUTH", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    effective_remote = remote_mode or env_remote
    effective_insecure = allow_insecure_no_auth or env_insecure

    effective_workspace: Path | None = Path(workspace_dir) if workspace_dir is not None else None
    if effective_workspace is None:
        raw_workspace = source.get("METER_AUDIT_WORKSPACE_DIR", "").strip()
        if raw_workspace:
            if "\x00" in raw_workspace or _contains_control_chars(raw_workspace):
                raise ValueError(
                    "METER_AUDIT_WORKSPACE_DIR contains disallowed null/control characters."
                )
            effective_workspace = Path(raw_workspace)

    def _parse_int(name: str, default: int) -> int:
        raw = source.get(name, "").strip()
        if not raw:
            return default
        value = int(raw)
        if value <= 0:
            raise ValueError(f"{name} must be positive (got {value}).")
        return value

    def _parse_float(name: str, default: float) -> float:
        raw = source.get(name, "").strip()
        if not raw:
            return default
        value = float(raw)
        if value <= 0 or not math.isfinite(value):
            raise ValueError(f"{name} must be a positive finite number (got {value}).")
        return value

    return RemoteSecurityConfig(
        remote_mode=effective_remote,
        api_keys=frozenset(keys),
        max_upload_bytes=_parse_int("METER_AUDIT_MAX_UPLOAD_BYTES", 10 * 1024 * 1024),
        rate_limit_requests=_parse_int("METER_AUDIT_RATE_LIMIT_REQUESTS", 60),
        rate_limit_window_s=_parse_float("METER_AUDIT_RATE_LIMIT_WINDOW_S", 60.0),
        request_timeout_s=_parse_float("METER_AUDIT_REQUEST_TIMEOUT_S", 60.0),
        allow_insecure_no_auth=effective_insecure,
        workspace_dir=effective_workspace,
        extra_allowed_read_dirs=extra_allowed_read_dirs,
    )

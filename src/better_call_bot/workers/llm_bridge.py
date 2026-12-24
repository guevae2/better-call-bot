"""Bounded LLM transport bridge: loopback `local_http`, metered `official_api`, and `semi`-only `ide`."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import http.client
import ipaddress
import json
import math
import os
import posixpath
import re
import socket
import ssl
import time
from typing import Any
from urllib.parse import unquote, urlparse, urlunparse

from better_call_bot.action_gate import ActionVerdict, verify_verdict_alignment
from better_call_bot.linter import redact_and_clip, redact_secrets
from better_call_bot.spec import (
    BotSpec,
    BotSpecError,
    RepoConfig,
    _check_tos_and_oauth,
    _normalize_idna_hostname,
    _unwrap_ip,
    is_non_public_ip,
    resolve_effective_bot_config,
    validate_backend_config,
)

MAX_RESPONSE_BYTES = 512 * 1024  # 512 KiB
MAX_TIMEOUT_SECONDS = 60.0


class LLMBridgeError(RuntimeError):
    """Base error for LLM bridge execution."""


class SecurityError(LLMBridgeError):
    """Raised on non-loopback `local_http`, DNS rebind, or forbidden mode/backend usage."""


class BudgetExceededError(LLMBridgeError):
    """Raised when `cost_cap_usd` or response size cap is exceeded."""


@dataclass(frozen=True)
class LLMResponse:
    content: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    estimated_cost_usd: float
    backend: str
    model_tier: str
    delegation_payload: dict[str, Any] | None = None


def _estimate_tokens(text: str) -> int:
    return max(1, (len(text) + 3) // 4) if text else 0


def truncate_messages_to_budget(
    messages: Sequence[Mapping[str, str]],
    max_tokens: int,
) -> tuple[list[dict[str, str]], int]:
    """Truncate message contents deterministically to stay within `max_tokens`."""
    budget = max(1, int(max_tokens))
    used = 0
    out: list[dict[str, str]] = []
    for msg in messages:
        role = str(msg.get("role", "user"))
        content = str(msg.get("content", ""))
        tokens = _estimate_tokens(content)
        if used + tokens <= budget:
            out.append({"role": role, "content": content})
            used += tokens
        else:
            remaining_tokens = max(0, budget - used)
            if remaining_tokens == 0:
                break
            max_chars = remaining_tokens * 4
            clipped = content[:max_chars]
            out.append({"role": role, "content": clipped})
            used += _estimate_tokens(clipped)
            break
    return out, used


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """Connect TCP directly to a validated pinned IP while enforcing TLS SNI/cert verification for `server_hostname`."""

    def __init__(
        self,
        pinned_ip: str,
        server_hostname: str,
        *,
        port: int = 443,
        timeout: float = 15.0,
    ) -> None:
        super().__init__(pinned_ip, port=port, timeout=timeout, context=ssl.create_default_context())
        self._server_hostname = server_hostname

    def connect(self) -> None:
        sock = socket.create_connection((self.host, self.port), self.timeout, self.source_address)
        if self._tunnel_host:
            self.sock = sock
            self._tunnel()
        self.sock = self._context.wrap_socket(sock, server_hostname=self._server_hostname)


def _resolve_pinned_ips(
    url: str,
    *,
    require_scheme: str,
    policy: str,
    resolver: Callable[..., list[Any]] = socket.getaddrinfo,
) -> tuple[str, str, int, str, str]:
    """Validate URL, reject userinfo, resolve DNS once, check all IPs, and return `(cleaned_url, pinned_ip, port, host_header, server_hostname)`."""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in url):
        raise SecurityError("Endpoint URL must not contain control characters or newlines.")
    cleaned = url.strip()
    if not cleaned or any(ch.isspace() for ch in cleaned):
        raise SecurityError(f"Endpoint URL must be non-empty without whitespace (got '{url}').")
    parsed = urlparse(cleaned)
    if parsed.username is not None or parsed.password is not None:
        raise SecurityError(f"URL userinfo credentials are forbidden (got '{url}').")
    try:
        port = parsed.port
    except ValueError as exc:
        raise SecurityError(f"Invalid URL port in '{url}': {exc}") from exc
    if port is not None and not (1 <= port <= 65535):
        raise SecurityError(f"Endpoint port must be between 1 and 65535 (got '{url}').")

    if parsed.scheme != require_scheme or not parsed.hostname:
        raise SecurityError(f"Endpoint requires {require_scheme}:// with a valid hostname (got '{url}').")

    raw_host = unquote(parsed.hostname.strip("[]"))
    try:
        ipaddress.ip_address(raw_host)
        hostname = raw_host.lower()
    except ValueError:
        try:
            hostname = raw_host.encode("idna").decode("ascii").rstrip(".").lower()
        except UnicodeError as exc:
            raise SecurityError(f"Invalid endpoint hostname '{parsed.hostname}': {exc}") from exc
    if not hostname:
        raise SecurityError(f"Endpoint requires a valid hostname (got '{url}').")
    for part_name, part_val in (("path", parsed.path), ("query", parsed.query), ("params", parsed.params)):
        if part_val and not part_val.isascii():
            raise SecurityError(f"Endpoint {part_name} must contain ASCII characters only.")
    dec_path = unquote(unquote(parsed.path or "/"))
    norm_path = re.sub(r"/+", "/", posixpath.normpath(dec_path if dec_path.startswith("/") else f"/{dec_path}"))
    try:
        _check_tos_and_oauth(f"{hostname}{norm_path}?{unquote(parsed.params)};{unquote(parsed.query)}")
    except BotSpecError as exc:
        raise SecurityError(str(exc)) from exc
    target_port = port or (443 if require_scheme == "https" else 80)
    host_literal = f"[{hostname}]" if ":" in hostname else hostname
    host_header = f"{host_literal}:{port}" if port is not None else host_literal

    def _check_addr(ip_str: str) -> str:
        try:
            addr = _unwrap_ip(ip_str)
        except ValueError as exc:
            raise SecurityError(f"Invalid resolved IP '{ip_str}' for '{hostname}'.") from exc
        if policy == "loopback":
            if not addr.is_loopback:
                raise SecurityError(
                    f"DNS rebind / non-loopback blocked: '{hostname}' resolved to '{ip_str}'."
                )
        elif policy == "public":
            if is_non_public_ip(str(addr)):
                raise SecurityError(
                    f"SSRF / non-public IP blocked: '{hostname}' resolved to '{ip_str}'."
                )
        return str(ip_str.split("%")[0].strip("[]"))

    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        try:
            infos = resolver(hostname, target_port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise SecurityError(f"Unable to resolve host '{hostname}': {exc}") from exc
        if not infos:
            raise SecurityError(f"Host '{hostname}' returned no IP addresses.")
        pinned_ips: list[str] = []
        for info in infos:
            resolved_ip = info[4][0]
            checked = _check_addr(resolved_ip)
            if checked not in pinned_ips:
                pinned_ips.append(checked)
        return cleaned, tuple(pinned_ips), target_port, host_header, hostname

    pinned = _check_addr(hostname)
    return cleaned, (pinned,), target_port, host_header, hostname


def validate_loopback_url(
    url: str,
    *,
    resolver: Callable[..., list[Any]] = socket.getaddrinfo,
) -> str:
    """Verify `url` uses `http://` and resolves ONLY to strict loopback IP addresses."""
    cleaned, _pinned, _port, _hdr, _host = _resolve_pinned_ips(
        url, require_scheme="http", policy="loopback", resolver=resolver
    )
    return cleaned


class _ConnectFailoverError(OSError):
    """Internal signal that socket connection failed before HTTP request bytes were sent."""


def pinned_http_request(
    *,
    scheme: str,
    pinned_ip: str,
    port: int,
    host_header: str,
    server_hostname: str,
    method: str,
    path_and_query: str,
    body: bytes | None,
    headers: Mapping[str, str],
    timeout_seconds: float,
    max_response_bytes: int,
) -> tuple[int, str | None, bytes]:
    """Execute HTTP/HTTPS request directly against `pinned_ip` with zero redirects & wall-clock deadline."""
    req_headers = {k: v for k, v in headers.items() if k.lower() != "host"}
    req_headers["Host"] = host_header
    deadline = time.monotonic() + max(0.1, float(timeout_seconds))
    if scheme == "https":
        conn: http.client.HTTPConnection = _PinnedHTTPSConnection(
            pinned_ip, server_hostname, port=port, timeout=timeout_seconds
        )
    else:
        conn = http.client.HTTPConnection(pinned_ip, port=port, timeout=timeout_seconds)
    try:
        try:
            conn.connect()
        except ssl.SSLError:
            raise
        except OSError as exc:
            raise _ConnectFailoverError(str(exc)) from exc
        remaining_req = deadline - time.monotonic()
        if remaining_req <= 0:
            raise TimeoutError(f"HTTP connection exceeded total wall-clock timeout ({timeout_seconds}s).")
        if conn.sock is not None:
            conn.sock.settimeout(remaining_req)
        conn.request(method, path_and_query or "/", body=body, headers=req_headers)
        remaining_resp = deadline - time.monotonic()
        if remaining_resp <= 0:
            raise TimeoutError(f"HTTP request exceeded total wall-clock timeout ({timeout_seconds}s).")
        if conn.sock is not None:
            conn.sock.settimeout(remaining_resp)
        resp = conn.getresponse()
        location = resp.getheader("Location")
        if 300 <= int(resp.status) <= 399:
            return int(resp.status), location, b""
        chunks: list[bytes] = []
        total = 0
        limit = max_response_bytes + 1
        while total < limit:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"HTTP response exceeded total wall-clock timeout ({timeout_seconds}s).")
            if conn.sock is not None:
                conn.sock.settimeout(remaining)
            chunk = resp.read(min(16384, limit - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        return int(resp.status), location, b"".join(chunks)
    finally:
        conn.close()


def _sanitize_redirect_location(location: str | None) -> str:
    if not location:
        return "unknown"
    cleaned = " ".join(location.splitlines()).strip()
    parsed = urlparse(cleaned)
    safe = f"{parsed.scheme}://{parsed.netloc}{parsed.path}" if parsed.scheme and parsed.netloc else parsed.path or cleaned
    return redact_and_clip(safe, 160)


def _default_http_post_pinned(
    url: str,
    pinned_ips: str | Sequence[str],
    port: int,
    host_header: str,
    server_hostname: str,
    payload: bytes,
    headers: Mapping[str, str],
    timeout_seconds: float,
    max_response_bytes: int,
) -> bytes:
    parsed = urlparse(url)
    path_q = parsed.path or "/"
    if parsed.query:
        path_q = f"{path_q}?{parsed.query}"
    ips = (pinned_ips,) if isinstance(pinned_ips, str) else tuple(pinned_ips)
    overall_deadline = time.monotonic() + max(0.1, float(timeout_seconds))
    last_exc: Exception | None = None
    status = 0
    location: str | None = None
    raw = b""
    for idx, ip in enumerate(ips):
        remaining = overall_deadline - time.monotonic()
        if remaining <= 0:
            raise LLMBridgeError(f"LLM HTTP transport timed out after {timeout_seconds}s across pinned IPs.")
        try:
            status, location, raw = pinned_http_request(
                scheme=parsed.scheme,
                pinned_ip=ip,
                port=port,
                host_header=host_header,
                server_hostname=server_hostname,
                method="POST",
                path_and_query=path_q,
                body=payload,
                headers=headers,
                timeout_seconds=remaining,
                max_response_bytes=max_response_bytes,
            )
            last_exc = None
            break
        except _ConnectFailoverError as exc:
            last_exc = exc
            if idx + 1 < len(ips):
                continue
            raise LLMBridgeError(f"LLM HTTP transport failed: {exc}") from exc
        except (http.client.HTTPException, OSError) as exc:
            raise LLMBridgeError(f"LLM HTTP transport failed: {exc}") from exc
    if last_exc is not None:
        raise LLMBridgeError(f"LLM HTTP transport failed: {last_exc}") from last_exc
    if 300 <= status <= 399:
        raise SecurityError(
            f"HTTP redirect ({status} -> {_sanitize_redirect_location(location)}) is forbidden on LLM POST."
        )
    if status >= 400:
        raise LLMBridgeError(f"LLM endpoint returned HTTP {status}.")
    if len(raw) > max_response_bytes:
        raise BudgetExceededError(f"LLM response exceeded max cap of {max_response_bytes} bytes.")
    return raw


def normalize_chat_completions_url(url: str) -> str:
    """Normalize base `/v1` OpenAI-compatible URLs to `/v1/chat/completions` without altering custom endpoints."""
    parsed = urlparse(url.strip())
    norm_path = parsed.path.rstrip("/")
    if norm_path == "/v1" or norm_path.endswith("/v1"):
        next_path = f"{norm_path}/chat/completions"
        return urlunparse((parsed.scheme, parsed.netloc, next_path, parsed.params, parsed.query, parsed.fragment))
    return url.strip()


def invoke_llm(
    verdict: ActionVerdict,
    spec: BotSpec,
    messages: Sequence[Mapping[str, str]],
    *,
    api_key: str | None = None,
    spent_cost_usd: float = 0.0,
    cost_per_1k_tokens_usd: float = 0.002,
    timeout_seconds: float = MAX_TIMEOUT_SECONDS,
    max_response_bytes: int = MAX_RESPONSE_BYTES,
    resolver: Callable[..., list[Any]] = socket.getaddrinfo,
    http_post_fn: Callable[[str, bytes, Mapping[str, str], float, int], bytes] | None = None,
    repo_config: RepoConfig | None = None,
    model_tier_override: str | None = None,
) -> LLMResponse:
    """Execute bounded inference honoring `ActionVerdict`, loopback/ToS rules, and cost/size caps."""
    for fname, fval in (
        ("spent_cost_usd", spent_cost_usd),
        ("cost_per_1k_tokens_usd", cost_per_1k_tokens_usd),
        ("timeout_seconds", timeout_seconds),
        ("max_response_bytes", max_response_bytes),
    ):
        if isinstance(fval, bool) or not isinstance(fval, (int, float)) or not math.isfinite(float(fval)) or float(fval) < 0:
            raise LLMBridgeError(f"Invalid numeric parameter {fname}={fval!r}; expected finite non-negative number.")
    verify_verdict_alignment(verdict)
    combined_instructions = f"{spec.goal}\n{spec.instructions}" if spec.goal else spec.instructions
    validate_backend_config(
        verdict.llm_backend,
        verdict.resolved_mode,
        llm_endpoint=spec.llm_endpoint,
        instructions=combined_instructions,
    )

    capped_timeout = min(MAX_TIMEOUT_SECONDS, max(1.0, float(timeout_seconds)))
    capped_bytes = min(MAX_RESPONSE_BYTES, max(1024, int(max_response_bytes)))
    clipped_msgs, prompt_tok_est = truncate_messages_to_budget(
        messages, spec.resource_limits.max_tokens_per_execution
    )

    effective_cfg = resolve_effective_bot_config(spec, repo_config, tier_override=model_tier_override)
    resolved_model = effective_cfg["model_name"]

    if verdict.llm_backend == "ide":
        if verdict.resolved_mode != "semi":
            raise SecurityError("ide backend is strictly restricted to mode: semi.")
        payload = {
            "target": "new",
            "bot_name": spec.name,
            "role": spec.role,
            "model_tier": spec.model_tier,
            "model_name": resolved_model,
            "thinking_effort": effective_cfg["effective_effort"],
            "thinking_budget_tokens": effective_cfg["thinking_budget_tokens"],
            "messages": clipped_msgs,
        }
        return LLMResponse(
            content=json.dumps(payload, indent=2),
            prompt_tokens=prompt_tok_est,
            completion_tokens=0,
            total_tokens=prompt_tok_est,
            estimated_cost_usd=0.0,
            backend="ide",
            model_tier=spec.model_tier,
            delegation_payload=payload,
        )

    completion_budget = max(1, spec.resource_limits.max_tokens_per_execution - prompt_tok_est)
    req_payload: dict[str, Any] = {
        "model": resolved_model,
        "messages": clipped_msgs,
        "max_tokens": completion_budget,
    }
    if effective_cfg["effort_source"] != "role_fallback" or str(resolved_model).startswith("gemini-"):
        req_payload["thinking_effort"] = effective_cfg["effective_effort"]
        req_payload["thinking_budget_tokens"] = effective_cfg["thinking_budget_tokens"]
    req_body = json.dumps(req_payload).encode("utf-8")

    if verdict.llm_backend == "local_http":
        endpoint = normalize_chat_completions_url(spec.llm_endpoint or "http://127.0.0.1:8080/v1/chat/completions")
        safe_url, pinned_ip, port, host_hdr, server_host = _resolve_pinned_ips(
            endpoint, require_scheme="http", policy="loopback", resolver=resolver
        )
        headers = {"Content-Type": "application/json"}
        if http_post_fn is not None:
            raw = http_post_fn(safe_url, req_body, headers, capped_timeout, capped_bytes)
        else:
            raw = _default_http_post_pinned(
                safe_url, pinned_ip, port, host_hdr, server_host, req_body, headers, capped_timeout, capped_bytes
            )
        if len(raw) > capped_bytes:
            raise BudgetExceededError(f"local_http response exceeded {capped_bytes} bytes.")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise LLMBridgeError(f"Invalid JSON from local_http endpoint: {exc}") from exc
        if not isinstance(data, Mapping):
            raise LLMBridgeError("Invalid JSON from local_http endpoint: expected JSON object.")
        content = _extract_chat_content(data)
        p_tok, c_tok = _parse_usage_tokens(data, prompt_tok_est, _estimate_tokens(content))
        return LLMResponse(
            content=content,
            prompt_tokens=p_tok,
            completion_tokens=c_tok,
            total_tokens=p_tok + c_tok,
            estimated_cost_usd=0.0,
            backend="local_http",
            model_tier=spec.model_tier,
        )

    if verdict.llm_backend == "official_api":
        min_prompt_cost = (prompt_tok_est / 1000.0) * cost_per_1k_tokens_usd
        if spent_cost_usd >= spec.resource_limits.cost_cap_usd or (
            spent_cost_usd + min_prompt_cost > spec.resource_limits.cost_cap_usd
        ):
            raise BudgetExceededError(
                f"cost_cap_usd reached before call: {spent_cost_usd + min_prompt_cost:.4f} > {spec.resource_limits.cost_cap_usd:.4f}"
            )
        if cost_per_1k_tokens_usd > 0:
            rem_usd = max(0.0, spec.resource_limits.cost_cap_usd - spent_cost_usd - min_prompt_cost)
            max_affordable_completion = int((rem_usd / cost_per_1k_tokens_usd) * 1000.0)
            if max_affordable_completion < 1:
                raise BudgetExceededError(
                    f"cost_cap_usd leaves < 1 completion token before call: rem_usd={rem_usd:.6f}"
                )
            if max_affordable_completion < completion_budget:
                completion_budget = max_affordable_completion
        redacted_msgs = [
            {"role": m["role"], "content": redact_secrets(m["content"])} for m in clipped_msgs
        ]
        official_payload: dict[str, Any] = {
            "model": resolved_model,
            "messages": redacted_msgs,
            "max_tokens": completion_budget,
        }
        if effective_cfg["effort_source"] != "role_fallback" or str(resolved_model).startswith("gemini-"):
            official_payload["thinking_effort"] = effective_cfg["effective_effort"]
            official_payload["thinking_budget_tokens"] = effective_cfg["thinking_budget_tokens"]
        req_body = json.dumps(official_payload).encode("utf-8")
        resolved_key = api_key if api_key is not None else os.environ.get("BCB_API_KEY", "")
        if not resolved_key.strip():
            raise SecurityError("official_api requires BCB_API_KEY or explicit api_key.")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in resolved_key):
            raise SecurityError("official_api key must not contain control characters or newlines.")
        if not spec.llm_endpoint:
            raise SecurityError("official_api requires an explicit https:// llm_endpoint.")
        endpoint = normalize_chat_completions_url(spec.llm_endpoint)
        safe_url, pinned_ips, port, host_hdr, server_host = _resolve_pinned_ips(
            endpoint, require_scheme="https", policy="public", resolver=resolver
        )
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {resolved_key.strip()}",
        }
        if http_post_fn is not None:
            raw = http_post_fn(safe_url, req_body, headers, capped_timeout, capped_bytes)
        else:
            raw = _default_http_post_pinned(
                safe_url, pinned_ips, port, host_hdr, server_host, req_body, headers, capped_timeout, capped_bytes
            )
        if len(raw) > capped_bytes:
            raise BudgetExceededError(f"official_api response exceeded {capped_bytes} bytes.")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise LLMBridgeError(f"Invalid JSON from official_api endpoint: {exc}") from exc
        if not isinstance(data, Mapping):
            raise LLMBridgeError("Invalid JSON from official_api endpoint: expected JSON object.")
        content = _extract_chat_content(data)
        p_tok, c_tok = _parse_usage_tokens(data, prompt_tok_est, _estimate_tokens(content))
        total_tok = p_tok + c_tok
        call_cost = round((total_tok / 1000.0) * cost_per_1k_tokens_usd, 6)
        if (spent_cost_usd + call_cost) > spec.resource_limits.cost_cap_usd:
            raise BudgetExceededError(
                f"cost_cap_usd exceeded: {spent_cost_usd + call_cost:.4f} > {spec.resource_limits.cost_cap_usd:.4f}"
            )
        return LLMResponse(
            content=content,
            prompt_tokens=p_tok,
            completion_tokens=c_tok,
            total_tokens=total_tok,
            estimated_cost_usd=call_cost,
            backend="official_api",
            model_tier=spec.model_tier,
        )

    raise SecurityError(f"Unsupported llm_backend '{verdict.llm_backend}'.")


def _parse_usage_token(raw: Any, default: int, field_name: str) -> int:
    if raw is None:
        return default
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise LLMBridgeError(f"Invalid usage.{field_name}: expected non-negative integer.")
    if raw < 0:
        raise LLMBridgeError(f"Invalid usage.{field_name}: negative token count {raw} is forbidden.")
    return raw


def _parse_usage_tokens(
    data: Mapping[str, Any],
    default_prompt: int,
    default_completion: int,
) -> tuple[int, int]:
    raw_usage = data.get("usage")
    if raw_usage is None:
        return default_prompt, default_completion
    if not isinstance(raw_usage, Mapping):
        raise LLMBridgeError("Invalid usage payload: expected JSON object.")
    p_tok = _parse_usage_token(raw_usage.get("prompt_tokens"), default_prompt, "prompt_tokens")
    c_tok = _parse_usage_token(raw_usage.get("completion_tokens"), default_completion, "completion_tokens")
    if default_prompt > 0 and p_tok == 0:
        p_tok = default_prompt
    if default_completion > 0 and c_tok == 0:
        c_tok = default_completion
    return p_tok, c_tok


def _extract_chat_content(data: Mapping[str, Any]) -> str:
    choices = data.get("choices")
    if isinstance(choices, list) and choices:
        msg = choices[0].get("message") if isinstance(choices[0], Mapping) else None
        if isinstance(msg, Mapping) and isinstance(msg.get("content"), str):
            return msg["content"]
    if isinstance(data.get("content"), str):
        return str(data["content"])
    return ""

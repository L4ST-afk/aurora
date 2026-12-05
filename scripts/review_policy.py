#!/usr/bin/env python3
"""天明渡评审纯函数决策内核。

本模块不执行命令、不读文件、不联网。调用方负责提供票面、注册席位、当前证据指纹，
并把 ``allowed_actions`` 接到 aurora.py / review_bridge.py 的执行层。

五个正交维度：
  substantive  仅 pass/fail，其余为 None；
  channel     传输/执行通道状态；
  contract     票面契约状态；
  identity     评审席身份状态；
  evidence     票面是否仍对应当前证据。
``valid`` 是这五维的投影，不采信输入里的旧 valid。
"""

import errno
import json
import math
import re
import socket
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass, replace
from typing import Any, List, Mapping, Optional, Tuple
from urllib.error import HTTPError, URLError


POLICY_VERSION = "tianmingdu-review-policy-v1"
REVIEW_VERDICTS = frozenset({"pass", "fail", "abstain", "split"})
SUBSTANTIVE_VERDICTS = frozenset({"pass", "fail"})

__all__ = [
    "POLICY_VERSION",
    "REVIEW_VERDICTS",
    "ChannelError",
    "classify_http_status",
    "classify_channel_error",
    "classify_channel_result",
    "classify_result",
    "normalize_vote",
    "is_channel_failure",
    "decide_review",
]

_CONTRACT_OK = "valid_json"
_CONTRACT_STATES = frozenset({
    _CONTRACT_OK, "missing_verdict", "invalid_enum", "json_not_object",
    "invalid_json", "no_matching_vote", "no_verdict", "review_invalid",
    "duplicate_reviewer",
})
_IDENTITY_STATES = frozenset({
    "reviewer_match", "reviewer_mismatch", "same_source",
    "model_mismatch", "model_not_reported",
})
_EVIDENCE_STATES = frozenset({"current", "drift", "incomplete"})
_TRANSIENT_HTTP = frozenset({500, 502, 503, 504})
_AUTH_HTTP = frozenset({401, 403})
_INVALIDATING_STATUSES = frozenset({
    "waiting_host_signature", "invalid_host_signature",
    "reviewer_unavailable", "review_invalid",
})
_CHANNEL_PRIORITY = (
    "401", "403", "429", "500", "502", "503", "504", "408",
    "timeout", "network", "reviewer_unavailable", "command_failed",
    "permission", "os_error", "channel_error", "unknown",
)


@dataclass(frozen=True)
class ChannelError:
    """通道错误的结构化事实；attempt 从 0 开始，同一证据最多一次临时重试。"""

    code: str
    retryable: bool = False
    owner: str = "caller"
    retry_after: Any = None
    auth_epoch: Any = None
    root_cause: Any = None
    attempt: int = 0
    handle: Any = None

    def __post_init__(self) -> None:
        code = str(self.code or "unknown").strip().lower()
        if not code:
            code = "unknown"
        try:
            attempt = max(0, int(self.attempt))
        except (TypeError, ValueError):
            attempt = 0
        object.__setattr__(self, "code", code)
        object.__setattr__(self, "attempt", attempt)

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "retryable": bool(self.retryable),
            "owner": self.owner,
            "retry_after": self.retry_after,
            "auth_epoch": self.auth_epoch,
            "root_cause": self.root_cause,
            "attempt": self.attempt,
            "handle": self.handle,
        }


def _header(headers: Any, name: str) -> Any:
    if headers is None:
        return None
    wanted = name.lower()
    if isinstance(headers, Mapping):
        for key, value in headers.items():
            if str(key).lower() == wanted:
                return value
        return None
    if hasattr(headers, "items"):
        for key, value in headers.items():
            if str(key).lower() == wanted:
                return value
    getter = getattr(headers, "get", None)
    if callable(getter):
        return getter(name)
    return None


def _attempt_number(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _status_number(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        match = re.search(r"(?<!\d)([1-5]\d{2})(?!\d)", value.strip())
        if match:
            return int(match.group(1))
    return None


def classify_http_status(
    status: int,
    *,
    retry_after: Any = None,
    auth_epoch: Any = None,
    root_cause: Any = None,
    attempt: int = 0,
    handle: Any = None,
) -> ChannelError:
    """把 HTTP 状态分类为通道事实。

    Retry-After 原样保留（秒数或 HTTP 日期均可），由执行层决定何时重试。
    502/503/504（连同 500）仅在 attempt=0 时允许同证据重试一次。
    """
    code = _status_number(status)
    if code is None:
        return ChannelError(
            "unknown", owner="channel", auth_epoch=auth_epoch,
            root_cause=root_cause or f"invalid HTTP status: {status!r}",
            attempt=attempt, handle=handle,
        )
    attempt = _attempt_number(attempt)
    if 200 <= code < 400:
        return ChannelError(
            "ok", owner="channel", auth_epoch=auth_epoch,
            root_cause=root_cause, attempt=attempt, handle=handle,
        )
    if code in _AUTH_HTTP:
        return ChannelError(
            str(code), retryable=False, owner="host", auth_epoch=auth_epoch,
            root_cause=root_cause or f"http_{code}", attempt=attempt, handle=handle,
        )
    if code == 429:
        return ChannelError(
            "429", retryable=True, owner="channel", retry_after=retry_after,
            auth_epoch=auth_epoch, root_cause=root_cause or "http_429",
            attempt=attempt, handle=handle,
        )
    if code in _TRANSIENT_HTTP or code == 408:
        return ChannelError(
            str(code), retryable=attempt < 1, owner="channel",
            retry_after=retry_after, auth_epoch=auth_epoch,
            root_cause=root_cause or f"http_{code}", attempt=attempt, handle=handle,
        )
    owner = "caller" if 400 <= code < 500 else "channel"
    return ChannelError(
        str(code), retryable=False, owner=owner, retry_after=retry_after,
        auth_epoch=auth_epoch, root_cause=root_cause or f"http_{code}",
        attempt=attempt, handle=handle,
    )


def _timeout_error(attempt: int, handle: Any, root_cause: Any, auth_epoch: Any) -> ChannelError:
    attempt = _attempt_number(attempt)
    return ChannelError(
        "timeout", retryable=attempt < 1, owner="channel", auth_epoch=auth_epoch,
        root_cause=root_cause or "timeout", attempt=attempt, handle=handle,
    )


def classify_channel_error(
    error: Any,
    *,
    status: Any = None,
    retry_after: Any = None,
    auth_epoch: Any = None,
    root_cause: Any = None,
    attempt: int = 0,
    handle: Any = None,
    headers: Any = None,
) -> ChannelError:
    """分类 HTTPError、TimeoutExpired、URLError/OSError 或已有 ChannelError。"""
    attempt = _attempt_number(attempt)
    if isinstance(error, ChannelError):
        known_status = _status_number(error.code)
        if known_status is not None:
            return classify_http_status(
                known_status,
                retry_after=error.retry_after if retry_after is None else retry_after,
                auth_epoch=error.auth_epoch if auth_epoch is None else auth_epoch,
                root_cause=error.root_cause if root_cause is None else root_cause, attempt=attempt, handle=error.handle if handle is None else handle,
            )
        if error.code == "timeout":
            return _timeout_error(
                attempt, error.handle if handle is None else handle,
                error.root_cause if root_cause is None else root_cause,
                error.auth_epoch if auth_epoch is None else auth_epoch,
            )
        return replace(
            error,
            retryable=bool(error.retryable and attempt < 1),
            retry_after=error.retry_after if retry_after is None else retry_after,
            auth_epoch=error.auth_epoch if auth_epoch is None else auth_epoch,
            root_cause=error.root_cause if root_cause is None else root_cause,
            attempt=attempt,
            handle=error.handle if handle is None else handle,
        )

    if isinstance(error, HTTPError):
        code = error.code if status is None else status
        retry_after = retry_after if retry_after is not None else _header(error.headers, "retry-after")
        if retry_after is None:
            retry_after = _header(headers, "retry-after")
        auth_epoch = auth_epoch if auth_epoch is not None else getattr(error, "auth_epoch", None)
        handle = handle if handle is not None else getattr(error, "handle", None)
        return classify_http_status(
            code, retry_after=retry_after, auth_epoch=auth_epoch,
            root_cause=root_cause or f"HTTPError: {error}", attempt=attempt, handle=handle,
        )

    if isinstance(error, subprocess.TimeoutExpired):
        handle = handle if handle is not None else getattr(error, "handle", None)
        if handle is None:
            handle = getattr(error, "cmd", None)
        return _timeout_error(
            attempt, handle, root_cause or f"TimeoutExpired: {error}",
            auth_epoch if auth_epoch is not None else getattr(error, "auth_epoch", None),
        )

    if isinstance(error, URLError):
        reason = getattr(error, "reason", None)
        auth_epoch = auth_epoch if auth_epoch is not None else getattr(error, "auth_epoch", None)
        handle = handle if handle is not None else getattr(error, "handle", None)
        cause = root_cause or f"URLError: {error}"
        if isinstance(reason, (TimeoutError, socket.timeout)) or re.search(r"timeout|timed out|time out", str(reason), re.IGNORECASE):
            return _timeout_error(attempt, handle, cause, auth_epoch)
        return ChannelError(
            "network", retryable=attempt < 1, owner="channel", auth_epoch=auth_epoch,
            root_cause=cause, attempt=attempt, handle=handle,
        )

    if isinstance(error, OSError):
        auth_epoch = auth_epoch if auth_epoch is not None else getattr(error, "auth_epoch", None)
        handle = handle if handle is not None else getattr(error, "handle", None)
        cause = root_cause or f"{type(error).__name__}: {error}"
        if isinstance(error, (TimeoutError, socket.timeout)) or error.errno == errno.ETIMEDOUT:
            return _timeout_error(attempt, handle, cause, auth_epoch)
        if error.errno in {errno.ECONNRESET, errno.ECONNREFUSED, errno.ECONNABORTED,
                           errno.EHOSTUNREACH, errno.ENETUNREACH, errno.ENETDOWN}:
            return ChannelError(
                "network", retryable=attempt < 1, owner="channel", auth_epoch=auth_epoch,
                root_cause=cause, attempt=attempt, handle=handle,
            )
        if isinstance(error, PermissionError) or error.errno in {errno.EACCES, errno.EPERM}:
            return ChannelError(
                "permission", owner="host", auth_epoch=auth_epoch,
                root_cause=cause, attempt=attempt, handle=handle,
            )
        code = "command_failed" if isinstance(error, FileNotFoundError) else "os_error"
        return ChannelError(
            code, owner="caller", auth_epoch=auth_epoch,
            root_cause=cause, attempt=attempt, handle=handle,
        )

    code = "channel_error"
    return ChannelError(
        code, owner="caller", auth_epoch=auth_epoch,
        root_cause=root_cause or f"{type(error).__name__}: {error}",
        attempt=attempt, handle=handle,
    )


def classify_channel_result(result: Any, **kwargs: Any) -> ChannelError:
    """从 aurora.py 的 result dict 或 review_bridge.py 的 JSON 信封分类通道。"""
    if isinstance(result, (ChannelError, BaseException)):
        return classify_channel_error(result, **kwargs)
    if not isinstance(result, Mapping):
        return classify_channel_error(TypeError("result is not a mapping"), **kwargs)

    nested = result.get("channel_error")
    if nested is not None:
        options = dict(kwargs)
        options.setdefault("attempt", result.get("attempt", 0))
        options.setdefault("auth_epoch", result.get("auth_epoch"))
        options.setdefault("handle", result.get("handle") or result.get("process_handle"))
        options.setdefault("retry_after", result.get("retry_after"))
        options.setdefault("root_cause", result.get("root_cause"))
        if isinstance(nested, Mapping):
            nested_error = ChannelError(
                str(nested.get("code") or "unknown"),
                retryable=bool(nested.get("retryable", False)),
                owner=str(nested.get("owner") or "caller"),
                retry_after=nested.get("retry_after"),
                auth_epoch=nested.get("auth_epoch"),
                root_cause=nested.get("root_cause"),
                attempt=nested.get("attempt", 0),
                handle=nested.get("handle"),
            )
            for key in ("retry_after", "auth_epoch", "root_cause", "handle", "attempt"):
                if options.get(key) in (None, 0):
                    options[key] = getattr(nested_error, key)
            return classify_channel_error(nested_error, **options)
        return classify_channel_error(nested, **options)

    attempt = _attempt_number(kwargs.pop("attempt", result.get("attempt", 0)))
    auth_epoch = kwargs.pop("auth_epoch", result.get("auth_epoch"))
    handle = kwargs.pop(
        "handle",
        result.get("handle") or result.get("process_handle") or result.get("threadId") or result.get("runId"),
    )
    root_cause = kwargs.pop("root_cause", None)
    retry_after = kwargs.pop("retry_after", None)
    headers = kwargs.pop("headers", result.get("headers"))
    explicit_status = kwargs.pop("status", None)
    if retry_after is None:
        retry_after = result.get("retry_after")
    if retry_after is None:
        retry_after = _header(result, "retry-after")
    if retry_after is None:
        retry_after = _header(headers, "retry-after")

    if explicit_status is None:
        explicit_status = result.get("http_status", result.get("status_code"))
    if explicit_status is None:
        raw_status = result.get("status")
        if _status_number(raw_status) is not None:
            explicit_status = raw_status
    if explicit_status is not None:
        return classify_http_status(
            explicit_status, retry_after=retry_after, auth_epoch=auth_epoch,
            root_cause=root_cause, attempt=attempt, handle=handle,
        )

    status = str(result.get("status") or "").strip().lower()
    if status in {"invalid_host_signature", "waiting_host_signature"}:
        return ChannelError(
            status, owner="host", auth_epoch=auth_epoch,
            root_cause=root_cause or status, attempt=attempt, handle=handle,
        )

    error = result.get("error")
    if isinstance(error, BaseException):
        return classify_channel_error(
            error, attempt=attempt, auth_epoch=auth_epoch, handle=handle,
            retry_after=retry_after, headers=headers, root_cause=root_cause,
        )
    if isinstance(error, Mapping):
        error_status = error.get("http_status", error.get("status_code", error.get("status")))
        if _status_number(error_status) is not None:
            return classify_http_status(
                error_status,
                retry_after=retry_after if retry_after is not None else error.get("retry_after"),
                auth_epoch=auth_epoch if auth_epoch is not None else error.get("auth_epoch"),
                root_cause=root_cause or error.get("root_cause") or error.get("message"),
                attempt=error.get("attempt", attempt), handle=handle if handle is not None else error.get("handle"),
            )
        structured_error = _channel_from_value(error)
        if structured_error is not None:
            return classify_channel_error(
                structured_error, attempt=error.get("attempt", attempt),
                auth_epoch=auth_epoch, handle=handle, root_cause=root_cause,
            )
    diagnostic = "\n".join(str(result.get(key) or "") for key in ("error", "reason", "output"))
    http_match = re.search(
        r"\bHTTP(?:\s+Error)?\s*[:=]?\s*(401|403|408|429|500|502|503|504)\b",
        diagnostic, re.IGNORECASE,
    )
    if http_match:
        return classify_http_status(
            int(http_match.group(1)), retry_after=retry_after, auth_epoch=auth_epoch,
            root_cause=root_cause or diagnostic.strip()[:500], attempt=attempt, handle=handle,
        )
    if result.get("timeout") is True or re.search(r"\b(?:timeout|timed out)\b|超时", diagnostic, re.IGNORECASE):
        return _timeout_error(attempt, handle, root_cause or diagnostic.strip()[:500], auth_epoch)
    if re.search(r"authentication failed|unauthorized|invalid api[_ -]?key", diagnostic, re.IGNORECASE):
        return ChannelError(
            "401", retryable=False, owner="host", auth_epoch=auth_epoch,
            root_cause=root_cause or diagnostic.strip()[:500], attempt=attempt, handle=handle,
        )
    if re.search(r"permission denied|forbidden", diagnostic, re.IGNORECASE):
        return ChannelError(
            "permission", retryable=False, owner="host", auth_epoch=auth_epoch,
            root_cause=root_cause or diagnostic.strip()[:500], attempt=attempt, handle=handle,
        )
    if re.search(r"weekly limit reached|daily limit reached|rate limit|quota exceeded|insufficient quota",
                 diagnostic, re.IGNORECASE):
        return ChannelError(
            "429", retryable=True, owner="channel", retry_after=retry_after,
            auth_epoch=auth_epoch, root_cause=root_cause or diagnostic.strip()[:500],
            attempt=attempt, handle=handle,
        )
    if re.search(r"bad gateway|service unavailable|gateway time ?out", diagnostic, re.IGNORECASE):
        code = "502" if re.search(r"bad gateway", diagnostic, re.IGNORECASE) else (
            "503" if re.search(r"service unavailable", diagnostic, re.IGNORECASE) else "504")
        return classify_http_status(
            int(code), retry_after=retry_after, auth_epoch=auth_epoch,
            root_cause=root_cause or diagnostic.strip()[:500], attempt=attempt, handle=handle,
        )
    if status == "reviewer_unavailable" or re.search(r"model is busy|model not found", diagnostic, re.IGNORECASE):
        retryable = attempt < 1 and not re.search(r"model not found", diagnostic, re.IGNORECASE)
        return ChannelError(
            "reviewer_unavailable", retryable=retryable, owner="channel",
            auth_epoch=auth_epoch, root_cause=root_cause or diagnostic.strip()[:500],
            attempt=attempt, handle=handle,
        )
    if result.get("ok") is True:
        return ChannelError("ok", owner="channel", auth_epoch=auth_epoch, attempt=attempt, handle=handle)
    if not result:
        return ChannelError(
            "command_failed", owner="caller", root_cause=root_cause or "empty result",
            attempt=attempt, handle=handle,
        )
    exit_code = result.get("exit")
    if exit_code not in (None, 0) or result.get("ok") is False:
        return ChannelError(
            "command_failed", owner="caller", auth_epoch=auth_epoch,
            root_cause=root_cause or diagnostic.strip()[:500] or f"exit={exit_code}",
            attempt=attempt, handle=handle,
        )
    return ChannelError("ok", owner="channel", auth_epoch=auth_epoch, attempt=attempt, handle=handle)


# 兼容短名，供桥接层按直觉导入。
classify_result = classify_channel_result


def _model_pair(value: Any) -> Optional[Tuple[str, str]]:
    if isinstance(value, Mapping):
        provider = str(value.get("provider") or "").strip()
        model = str(value.get("model") or "").strip()
    elif isinstance(value, (tuple, list)) and len(value) == 2:
        provider, model = (str(part or "").strip() for part in value)
    elif isinstance(value, str) and "/" in value:
        provider, model = (part.strip() for part in value.split("/", 1))
    else:
        return None
    return (provider, model) if provider and model else None


def _vote_model_pair(vote: Mapping[str, Any]) -> Optional[Tuple[str, str]]:
    return _model_pair({
        "provider": vote.get("provider"),
        "model": vote.get("model"),
    })


def _parse_output(output: Any, reviewer_id: Any, legacy_exit: Any) -> Tuple[str, str, Optional[dict]]:
    """兼容 aurora 的末行 JSON/旧文本与 review_bridge 的全文 JSON 片段。"""
    text = str(output or "")
    objects: list[dict] = []
    non_object = bool(re.search(
        r'(?m)^\s*(?:null|true|false|"(?:[^"\\]|\\.)*"|-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*$',
        text,
    ))
    decoder = json.JSONDecoder()
    for match in re.finditer(r"[\{\[]", text):
        try:
            value, _end = decoder.raw_decode(text[match.start():])
        except (ValueError, TypeError):
            continue
        if isinstance(value, dict):
            objects.append(value)
        elif match.group(0) != "{":
            non_object = True

    candidates = [obj for obj in objects if "verdict" in obj]
    if candidates:
        obj = candidates[-1]
    elif objects:
        obj = objects[-1]
    elif non_object:
        return "invalid", "json_not_object", None
    elif re.search(r"[\{\[]", text):
        return "unknown", "invalid_json", None
    else:
        obj = None

    if obj is not None:
        if reviewer_id is not None and obj.get("reviewer_id") not in (None, reviewer_id):
            return "unknown", "no_matching_vote", obj
        if "verdict" not in obj:
            return "unknown", "missing_verdict", obj
        verdict = obj.get("verdict")
        if not isinstance(verdict, str) or verdict.strip().lower() not in REVIEW_VERDICTS:
            return "invalid", "invalid_enum", obj
        verdict = verdict.strip().lower()
        reason = str(obj.get("reason") or "").lower()
        if verdict == "abstain" and ("尚未签字" in reason or "waiting_host_signature" in reason):
            return "waiting_host_signature", _CONTRACT_OK, obj
        return verdict, _CONTRACT_OK, obj

    low = text.lower()
    if re.search(r"weekly limit reached|daily limit reached|rate limit|quota exceeded|"
                 r"insufficient quota|unauthorized|authentication failed|401 unauthorized|"
                 r"http 502|502 bad gateway|bad gateway|model is busy|model not found",
                 low):
        return "reviewer_unavailable", "no_verdict", None
    if "waiting_host_signature" in low or "宿主尚未签字" in low:
        return "waiting_host_signature", "no_verdict", None
    match = re.search(r"\bverdict\s*:\s*(pass|fail|abstain|split)\b", low)
    if match:
        return match.group(1), _CONTRACT_OK, None
    if legacy_exit not in (None, 0):
        return "unknown", "no_verdict", None
    return "unknown", "no_verdict", None


def _contract_from_reason(reason: Any) -> Optional[str]:
    value = str(reason or "").strip().lower()
    aliases = {
        "invalid_verdict_enum": "invalid_enum",
        "command_failed_no_verdict": "no_verdict",
        "json": _CONTRACT_OK,
        "legacy_text": _CONTRACT_OK,
    }
    value = aliases.get(value, value)
    return value if value in _CONTRACT_STATES else None


def _channel_from_value(value: Any) -> Optional[ChannelError]:
    if isinstance(value, ChannelError):
        return value
    if isinstance(value, Mapping):
        return ChannelError(
            str(value.get("code") or "unknown"),
            retryable=bool(value.get("retryable", False)),
            owner=str(value.get("owner") or "caller"),
            retry_after=value.get("retry_after"),
            auth_epoch=value.get("auth_epoch"),
            root_cause=value.get("root_cause"),
            attempt=value.get("attempt", 0),
            handle=value.get("handle"),
        )
    if isinstance(value, str) and value.strip():
        code = value.strip().lower()
        if _status_number(code) is not None:
            return classify_http_status(int(_status_number(code)))
        if code == "ok":
            return ChannelError("ok", owner="channel")
        if code == "timeout":
            return _timeout_error(0, None, "timeout", None)
        owner = "host" if code in _AUTH_HTTP | {"invalid_host_signature", "waiting_host_signature"} else "channel"
        return ChannelError(code, retryable=code in {"429", "network", "reviewer_unavailable"},
                            owner=owner, root_cause=code)
    return None


def is_channel_failure(vote: Mapping[str, Any]) -> bool:
    return not (
        vote.get("channel") == "ok"
        or (
            vote.get("channel") == "command_failed"
            and vote.get("substantive") in SUBSTANTIVE_VERDICTS
            and vote.get("contract") == _CONTRACT_OK
        )
    )


def normalize_vote(
    vote: Any,
    *,
    reviewer_ids: Any = None,
    expected_reviewer_id: Any = None,
    expected_model: Any = None,
    sailor_model: Any = None,
    require_model_selfreport: bool = False,
    independence_policy: Optional[str] = None,
    advisory: bool = False,
    approval_policy: str = "legacy_all",
    current_evidence_fingerprint: Any = None,
    evidence_drift: Any = False,
    policy_version: str = POLICY_VERSION,
) -> dict:
    """把旧票面/result dict 归一为五维状态，并重算旧 valid 投影。"""
    if not isinstance(vote, Mapping):
        vote = {}
    out = dict(vote)
    if independence_policy is None:
        independence_policy = str(vote.get("independence_policy") or "cross_vendor")
    independence_policy = independence_policy.strip().lower()
    if expected_reviewer_id is None and vote.get("reviewer_id") is not None:
        expected_reviewer_id = vote.get("reviewer_id")
    reason = str(vote.get("reason") or "").strip()
    status = str(vote.get("status") or "").strip().lower()
    result = vote.get("result") if isinstance(vote.get("result"), Mapping) else None
    direct_result = result is None and (
        any(key in vote for key in ("ok", "exit", "timeout", "http_status", "status_code", "error"))
        or _status_number(vote.get("status")) is not None
    )
    output = vote.get("output")
    if output is None and result is not None:
        output = result.get("output")
    legacy_exit = result.get("exit") if result is not None else vote.get("exit")

    declared_verdict = vote.get("verdict")
    if isinstance(declared_verdict, str):
        declared_verdict = declared_verdict.strip().lower()
    parsed_obj = None
    parsed_verdict, parsed_contract = "unknown", "no_verdict"
    if output:
        parsed_verdict, parsed_contract, parsed_obj = _parse_output(output, expected_reviewer_id, legacy_exit)
        if parsed_obj is not None:
            out.setdefault("parsed_vote", parsed_obj)
            parsed_status = str(parsed_obj.get("status") or "").strip().lower()
            if parsed_status:
                status = status or parsed_status
    contract_value = vote.get("contract")
    if isinstance(contract_value, Mapping):
        contract_value = contract_value.get("code")
    contract = str(contract_value or "").strip().lower()
    if contract not in _CONTRACT_STATES:
        contract = _contract_from_reason(reason) or ""

    invalid_contracts = {
        "invalid_json", "json_not_object", "no_matching_vote",
        "missing_verdict", "invalid_enum",
    }
    if declared_verdict in REVIEW_VERDICTS:
        verdict = declared_verdict
        if parsed_contract in invalid_contracts:
            verdict = parsed_verdict if parsed_verdict in {"unknown", "invalid"} else "unknown"
            contract = contract or parsed_contract
        elif parsed_verdict in REVIEW_VERDICTS:
            verdict = parsed_verdict
            contract = contract or parsed_contract
        elif parsed_verdict in _INVALIDATING_STATUSES:
            verdict = parsed_verdict
            status = status or parsed_verdict
            contract = contract or parsed_contract
        else:
            contract = contract or _CONTRACT_OK
    elif declared_verdict in _INVALIDATING_STATUSES:
        verdict = declared_verdict
        status = status or declared_verdict
        contract = contract or _CONTRACT_OK
    else:
        verdict = parsed_verdict
        contract = contract or parsed_contract

    if verdict == "abstain" and ("尚未签字" in reason or "waiting_host_signature" in reason.lower()):
        verdict = "waiting_host_signature"
        status = status or "waiting_host_signature"

    if status in _INVALIDATING_STATUSES:
        substantive = None
    else:
        substantive = verdict if verdict in SUBSTANTIVE_VERDICTS else None

    if result is not None or direct_result:
        channel_source = result if result is not None else vote
        if substantive in SUBSTANTIVE_VERDICTS and contract == _CONTRACT_OK:
            channel_source = {
                key: value for key, value in channel_source.items()
                if key not in {"output", "reason"}
            }
        channel_error = classify_channel_result(channel_source)
    else:
        channel_error = _channel_from_value(vote.get("channel_error"))
        if channel_error is None:
            channel_error = _channel_from_value(vote.get("channel"))
        if channel_error is None:
            lowered_reason = reason.lower()
            if lowered_reason in {"reviewer_timeout", "timeout"}:
                channel_error = _timeout_error(vote.get("attempt", 0), vote.get("handle"), reason, vote.get("auth_epoch"))
            elif lowered_reason in {"reviewer_unavailable", "command_failed"}:
                channel_error = ChannelError(lowered_reason, retryable=False, owner="channel", root_cause=reason)
            elif status in _INVALIDATING_STATUSES:
                channel_error = ChannelError(status, owner="host" if "signature" in status else "channel", root_cause=status)
            elif vote.get("timeout") is True:
                channel_error = _timeout_error(vote.get("attempt", 0), vote.get("handle"), reason, vote.get("auth_epoch"))
            else:
                channel_error = ChannelError("ok", owner="channel")
    if channel_error.code == "ok" and verdict == "reviewer_unavailable":
        channel_error = classify_channel_result(
            {"ok": False, "output": output or "", "status": status or None},
            attempt=vote.get("attempt", 0), handle=vote.get("handle"),
            auth_epoch=vote.get("auth_epoch"),
        )
    channel_overrides = {
        key: vote[key] for key in ("attempt", "auth_epoch", "handle", "retry_after", "root_cause")
        if key in vote
    }
    if channel_overrides:
        channel_error = classify_channel_error(channel_error, **channel_overrides)
    if status in {"waiting_host_signature", "invalid_host_signature"}:
        channel_error = ChannelError(
            status, owner="host", auth_epoch=channel_error.auth_epoch,
            root_cause=channel_error.root_cause or status,
            attempt=channel_error.attempt, handle=channel_error.handle,
        )
    elif status == "reviewer_unavailable" and channel_error.code in {"ok", "command_failed"}:
        channel_error = ChannelError(
            status, retryable=channel_error.attempt < 1, owner="channel",
            auth_epoch=channel_error.auth_epoch, root_cause=reason or status,
            attempt=channel_error.attempt, handle=channel_error.handle,
        )
    if channel_error.code not in {"ok", "command_failed"}:
        # 超时、鉴权、限流、网关故障都不是评审席做出的实质判断。
        substantive = None

    identity_value = vote.get("identity")
    if isinstance(identity_value, Mapping):
        identity_value = identity_value.get("code")
    identity = str(identity_value or "").strip().lower()
    if identity not in _IDENTITY_STATES:
        identity = ""

    expected_pair = _model_pair(expected_model)
    actual_pair = _vote_model_pair(vote)
    same_source = bool(
        reason.lower() == "same_source_as_sailor"
        or identity == "same_source"
        or (independence_policy == "cross_vendor" and vote.get("independence") == "same_vendor")
    )
    sailor_pair = _model_pair(sailor_model)
    if sailor_pair is not None and actual_pair == sailor_pair and independence_policy == "cross_vendor":
        same_source = True
    # 第四档（advisory_same_source，2026-12-03）：同源席不判死，改记「建议席」——
    # 它的 pass 不占 quorum、不作为放行票；它的 fail 仍能拦（能拦不能放）。
    # ⛔ 别把这里写成 same_source=False 就完事：不标记 advisory 的话，同源票会被当成跨源票计数。
    # 票里不一定带 provider/model（anor 侧只递期望二元组），所以实际二元组缺失时
    # 退回 expected_pair——否则 advisory 判定会静默失配，同源席被当成跨源席。
    seat_pair = actual_pair or expected_pair
    advisory_seat = bool(vote.get("advisory_seat")) if independence_policy == "advisory_same_source" else False
    if not advisory_seat:
        advisory_seat = bool(
            independence_policy == "advisory_same_source"
            and not same_source
            and sailor_pair is not None
            and seat_pair is not None
            and seat_pair == sailor_pair
        )

    selfreported = vote.get("selfreported_model")
    if selfreported is None and output:
        for line in str(output).splitlines():
            if line.strip():
                match = re.match(r"^MODEL=(\S+)\s*$", line.strip())
                selfreported = match.group(1) if match else None
                break

    if same_source:
        # 同源优先于自报不符：先修评审席独立性，再谈模型契约。
        identity = "same_source"
    elif reason.lower() in {"model_mismatch", "model_not_reported"}:
        identity = reason.lower()
    elif require_model_selfreport and expected_pair is not None:
        if selfreported is None:
            identity = "model_not_reported"
        elif str(selfreported).strip() != f"{expected_pair[0]}/{expected_pair[1]}":
            identity = "model_mismatch"
    elif not identity:
        identity = "reviewer_match"

    registered: list[Any] = []
    if isinstance(reviewer_ids, (list, tuple, set, frozenset)):
        registered = list(reviewer_ids)
    reviewer_mismatch = bool(
        expected_reviewer_id is not None
        and vote.get("reviewer_id") != expected_reviewer_id
    )
    if registered and vote.get("reviewer_id") not in registered:
        reviewer_mismatch = True
    if reviewer_mismatch and identity != "same_source":
        identity = "reviewer_mismatch"
        contract = "no_matching_vote"

    evidence_value = vote.get("evidence")
    if isinstance(evidence_value, Mapping):
        evidence_value = evidence_value.get("state", evidence_value.get("code"))
    evidence = str(evidence_value or "").strip().lower()
    if evidence not in _EVIDENCE_STATES:
        evidence = ""
    stamped = vote.get("evidence_fingerprint", vote.get("reviewed_fingerprint")) or None
    current = current_evidence_fingerprint or vote.get("current_evidence_fingerprint")
    if evidence_drift or vote.get("evidence_drift") is True or vote.get("fingerprint_drift") is True:
        evidence = "drift"
    elif evidence == "drift":
        pass
    elif evidence == "incomplete":
        pass
    elif current is not None and stamped is None:
        evidence = "incomplete"
    elif current is not None and stamped != current:
        evidence = "drift"
    elif stamped is not None:
        evidence = "current"
    else:
        evidence = "incomplete"

    if not contract:
        contract = "no_verdict"
    if status in {"review_invalid", "invalid_host_signature"}:
        contract = "review_invalid"
    elif verdict not in REVIEW_VERDICTS and verdict not in _INVALIDATING_STATUSES and contract == _CONTRACT_OK:
        contract = "no_verdict"

    # 完整票面可压过普通非零退出；显式传输故障/超时不能伪装成实质判断。
    channel_ok = not is_channel_failure({
        "channel": channel_error.code,
        "substantive": substantive,
        "contract": contract,
    })
    identity_ok = identity == "reviewer_match" or (advisory and identity == "same_source")
    judgment_valid = bool(
        substantive in SUBSTANTIVE_VERDICTS
        and contract == _CONTRACT_OK
        and channel_ok
        and identity_ok
        and status not in _INVALIDATING_STATUSES
    )
    valid = judgment_valid and evidence == "current"

    out.update({
        "reviewer_id": vote.get("reviewer_id"),
        "verdict": verdict,
        "substantive": substantive,
        "substantive_verdict": substantive,
        "channel": channel_error.code,
        "channel_error": channel_error.to_dict(),
        "contract": contract,
        "identity": identity,
        "evidence": evidence,
        "judgment_valid": judgment_valid,
        "valid": valid,
        "status": status or None,
        "reason": reason or None,
        "independence": ("same_source_advisory" if advisory_seat
                         else vote.get("independence")
                         or ("same_vendor" if identity == "same_source" else None)),
        "independence_policy": independence_policy,
        "selfreported_model": selfreported,
        "evidence_fingerprint": stamped,
        "current_evidence_fingerprint": current,
        "normalized": True,
        "policy_version": policy_version or POLICY_VERSION,
    })
    # 2026-12-04 加（61203NE 换席烧了一轮）：身份不符时要能一眼看出是「哪一头」没同步——
    # 期望（注册／卡面）是哪个 id，票面自报的是哪个 id。只在这一支多出两个键，
    # 其余票面形状不变（可继续做前后同构比对）。
    if identity == "reviewer_mismatch":
        out["identity_expected"] = (
            expected_reviewer_id
            if expected_reviewer_id is not None
            else (registered[0] if len(registered) == 1 else None)
        )
        out["identity_reported"] = vote.get("reviewer_id")
    if independence_policy == "advisory_same_source":
        # 只有这一档才多出这个键：旧三档的输出形状逐字节不变，可做前后同构比对。
        out["advisory_seat"] = advisory_seat
    return out


def _registered(value: Any, reviewer_count: Any) -> Tuple[int, List[Any]]:
    ids: list[Any] = []
    count: Optional[int] = None
    if isinstance(value, bool):
        raise ValueError("registered_reviewers must be a count or reviewer list")
    if isinstance(value, int):
        count = value
    elif isinstance(value, (list, tuple, set, frozenset)):
        ids = list(value)
        count = len(ids)
    elif value is not None:
        raise ValueError("registered_reviewers must be a count or reviewer list")
    if reviewer_count is not None:
        if isinstance(reviewer_count, bool):
            raise ValueError("reviewer_count must be an integer")
        try:
            explicit_count = int(reviewer_count)
        except (TypeError, ValueError) as exc:
            raise ValueError("reviewer_count must be an integer") from exc
        if count is not None and count != explicit_count:
            raise ValueError("registered reviewer count and list disagree")
        count = explicit_count
    if count is None:
        count = 0
    if count < 0:
        raise ValueError("registered reviewer count cannot be negative")
    return count, ids


def _failure(vote: Mapping[str, Any], drift: bool) -> dict:
    detail = "有效评审席给出实质 fail；允许进入下一轮 fix"
    if drift:
        detail = "存在有效实质 fail，但证据已漂移；先止稳证据，不允许实现器修复"
    return {
        "kind": "substantive_fail",
        "reason": "review_substantive_fail",
        "detail": detail,
        "reviewer_ids": [vote.get("reviewer_id")],
    }


def decide_review(
    votes: Any,
    registered_reviewers: Any = None,
    approval_policy: str = "legacy_all",
    advisory: bool = False,
    evidence_drift: Any = False,
    policy_version: str = POLICY_VERSION,
    *,
    reviewer_count: Optional[int] = None,
) -> dict:
    """纯函数：归一票面并决定 ready、修复许可与下一步归属。"""
    policy = str(approval_policy or "legacy_all").strip().lower()
    if policy not in {"none", "majority", "legacy_all", "all", "unanimous"}:
        raise ValueError("approval_policy must be none, majority, legacy_all, all or unanimous")
    if isinstance(votes, Mapping):
        raw_votes = votes.get("votes") or []
        if not isinstance(raw_votes, (list, tuple)):
            raise ValueError("vote set votes must be a list")
        raw_votes = list(raw_votes)
    elif isinstance(votes, (list, tuple)):
        raw_votes = list(votes)
    elif votes is None:
        raw_votes = []
    else:
        raise ValueError("votes must be a list or vote set")

    seats, registered_ids = _registered(registered_reviewers, reviewer_count)
    if registered_reviewers is None and reviewer_count is None:
        seats = len(raw_votes)
    drift_flag = bool(evidence_drift)
    normalized = [
        normalize_vote(
            vote, reviewer_ids=registered_ids, approval_policy=policy,
            advisory=bool(advisory), evidence_drift=drift_flag,
            policy_version=policy_version,
        )
        for vote in raw_votes
    ]

    # 第四档：同源席记 advisory，不占 quorum。⛔ 其余三档一个字段都不额外加，
    # 保证旧档的 outcome／blocked_reason／counts 逐字段不变（可回归比对）。
    advisory_policy = any(
        str(vote.get("independence_policy") or "") == "advisory_same_source"
        for vote in normalized
    )
    advisory_votes = [vote for vote in normalized if vote.get("advisory_seat")] if advisory_policy else []
    advisory_id_set = {id(vote) for vote in advisory_votes}
    quorum_votes = [vote for vote in normalized if id(vote) not in advisory_id_set]
    quorum_seats = seats - len(advisory_votes) if advisory_policy else seats

    valid_votes = [vote for vote in quorum_votes if vote["valid"]]
    # 2026-12-04 订正（realm-lingering-photo-p1 实测四次白烧预算）：
    # 宿主席「没签字」的票面是 verdict=fail + status=waiting_host_signature，
    # 它**不是**实质缺陷判定——宿主席只递票、不替人判，没签就是没判。
    # 原先这里只看 substantive=="fail"，把它算进 substantive_fails ⇒
    # outcome=substantive_fail、repair_allowed=True ⇒ 引擎每轮都放实现器去「修」
    # 一个不存在的缺陷，两轮预算烧完判 stuck，而测试闸早就全绿。
    # 口径：宿主席的 waiting/invalid 票只影响**放行**，不产生修复许可。
    _HOST_SEAT_STATUSES = {"waiting_host_signature", "invalid_host_signature"}
    substantive_fails = [
        vote for vote in quorum_votes
        if vote.get("judgment_valid", vote["valid"]) and vote["substantive"] == "fail"
        and vote.get("status") not in _HOST_SEAT_STATUSES
        and vote.get("verdict") != "waiting_host_signature"
        and vote.get("channel") != "waiting_host_signature"
    ]
    advisory_fails = [
        vote for vote in advisory_votes
        if vote.get("judgment_valid", vote["valid"]) and vote["substantive"] == "fail"
    ]
    pass_count = sum(1 for vote in valid_votes if vote["substantive"] == "pass")
    fail_count = len(substantive_fails)
    valid_total = len(valid_votes)
    same_vendor_seats = sum(
        1 for vote in normalized
        if vote.get("independence") == "same_vendor" or vote["identity"] == "same_source"
    )
    required_pass = valid_total if same_vendor_seats else math.ceil(valid_total * 2 / 3)
    if policy in {"legacy_all", "all", "unanimous"}:
        required_pass = valid_total

    reviewer_ids = [vote.get("reviewer_id") for vote in normalized if vote.get("reviewer_id") is not None]
    duplicates = sorted({rid for rid, count in Counter(reviewer_ids).items() if count > 1}, key=str)
    channel_counts = Counter(vote["channel"] for vote in normalized)
    contract_counts = Counter(vote["contract"] for vote in normalized)
    identity_counts = Counter(vote["identity"] for vote in normalized)
    evidence_counts = Counter(vote["evidence"] for vote in normalized)
    counts = {
        "total": len(normalized),
        "registered_seats": seats,
        "valid_total": valid_total,
        "pass_count": pass_count,
        "fail_count": fail_count,
        "abstain_count": sum(1 for vote in normalized if vote["verdict"] == "abstain"),
        "split_count": sum(1 for vote in normalized if vote["verdict"] == "split"),
        "invalid_count": sum(1 for vote in normalized if not vote["valid"]),
        "required_pass": required_pass,
        "same_vendor_seats": same_vendor_seats,
        "duplicate_reviewers": duplicates,
        "channel": dict(sorted(channel_counts.items())),
        "contract": dict(sorted(contract_counts.items())),
        "identity": dict(sorted(identity_counts.items())),
        "evidence": dict(sorted(evidence_counts.items())),
    }
    if advisory_policy:
        counts["advisory_seats"] = len(advisory_votes)
        counts["quorum_seats"] = quorum_seats
        counts["advisory_fail_count"] = len(advisory_fails)

    any_drift = drift_flag or any(vote["evidence"] == "drift" for vote in normalized)
    incomplete = any(vote["evidence"] == "incomplete" for vote in normalized)
    waiting = [vote for vote in normalized if vote.get("status") == "waiting_host_signature"
               or vote["channel"] == "waiting_host_signature"
               or vote["verdict"] == "waiting_host_signature"]
    invalid_signature = [vote for vote in normalized if vote.get("status") == "invalid_host_signature"]
    same_source = [vote for vote in normalized if vote["identity"] == "same_source"]
    model_bad = [vote for vote in normalized if vote["identity"] in {"model_mismatch", "model_not_reported"}]
    reviewer_bad = [vote for vote in normalized if vote["identity"] == "reviewer_mismatch"]
    contract_bad = [vote for vote in normalized if vote["contract"] != _CONTRACT_OK]
    # 2026-12-01：宿主席的「没签／签错轮次」不是评审通道故障——它有自己的 waiting/invalid
    # 分支与 allowed_actions；混进 channel_bad 会把「两席都说该修」误判成 reviewer_unavailable，
    # 再让船停回去等人签那张永远签不上的字（61128VA 实测）。
    _HOST_SEAT_STATUS = {"waiting_host_signature", "invalid_host_signature"}
    channel_bad = [vote for vote in normalized
                   if is_channel_failure(vote) and vote.get("status") not in _HOST_SEAT_STATUS]

    failure = _failure(substantive_fails[0], any_drift) if substantive_fails else None
    outcome = "ready"
    blocked_reason: Optional[str] = None
    next_owner: Optional[str] = None
    required_evidence: list[str] = []
    allowed_actions: list[str] = ["mark_ready"]
    repair_allowed = False
    passed = True

    if policy == "none" and not any_drift:
        outcome = "review_waived"
        failure = None
    elif advisory and not any_drift:
        # 建议席不拦 ready，但真实 fail 仍留在 failure/counts，不伪装成通过票。
        outcome = "advisory_ready"
        blocked_reason = None
        repair_allowed = False
    elif any_drift:
        outcome = "evidence_drift"
        blocked_reason = "review_fingerprint_drift"
        passed = False
        next_owner = "host"
        required_evidence = ["stable_evidence_fingerprint", "fresh_review_votes"]
        allowed_actions = ["stabilize_evidence", "rerun_review"]
    elif same_source:
        outcome = "review_identity_mismatch"
        blocked_reason = "review_identity_mismatch"
        passed = False
        next_owner = "host"
        required_evidence = ["independent_reviewer_identity", "fresh_review_votes"]
        allowed_actions = ["replace_or_reconfigure_reviewer", "rerun_review"]
    elif channel_bad:
        outcome = "reviewer_unavailable"
        blocked_reason = "reviewer_unavailable"
        passed = False
        errors = [ChannelError(**vote["channel_error"]) for vote in channel_bad]
        errors.sort(key=lambda item: (
            _CHANNEL_PRIORITY.index(item.code) if item.code in _CHANNEL_PRIORITY else len(_CHANNEL_PRIORITY),
            item.attempt,
        ))
        error = errors[0]
        next_owner = error.owner
        required_evidence = ["successful_review_channel_result"]
        if error.code in {"401", "403"}:
            required_evidence.append("host_auth_epoch")
            allowed_actions = ["refresh_host_auth", "rerun_review"]
        elif error.code == "429":
            required_evidence.extend(["retry_after", "same_evidence_fingerprint"])
            allowed_actions = ["wait_retry_after", "rerun_review_same_evidence"]
        elif error.retryable:
            required_evidence.append("same_evidence_fingerprint")
            if error.handle is not None:
                required_evidence.append("channel_error_handle")
            allowed_actions = ["retry_review_same_evidence_once"]
        else:
            if error.handle is not None:
                required_evidence.append("channel_error_handle")
            allowed_actions = ["restore_review_channel", "rerun_review"]
    elif substantive_fails and pass_count < required_pass and (waiting or invalid_signature) and not (
            same_source or model_bad or any_drift):
        # 2026-12-01 订正（61128VA 实测两次）：**拦下不需要人的通过权，放行才需要。**
        # 现状：评审席已给出合规实质 fail，但宿主席那一票是 waiting_host_signature /
        # invalid_host_signature（没签、或签的是上一轮的 run_id），原先会先命中 invalid_signature
        # 分支 ⇒ outcome=review_invalid ⇒ 停船等一张**永远签不上**的字（引擎停后 run_id 就变了），
        # 修复许可 False，实现器一轮都跑不起来。61128VA 两席都判 fail（缺 dsh 源码/测试、
        # 缺 agy hooks/scripts、缺逐目标四栏），却因为这张空票卡在 acceptance_vote 上。
        # 口径：只要 fail 来自有效通道＋合规票面，就应当放去修；宿主席缺席只影响**放行**。
        outcome = "substantive_fail"
        blocked_reason = "review_substantive_fail"
        passed = False
        repair_allowed = True
        next_owner = "implementer"
        required_evidence = ["implementer_fix_result", "build_test_results", "fresh_review_votes"]
        allowed_actions = ["request_implementer_fix"]
    elif waiting:
        outcome = "waiting_host_signature"
        blocked_reason = "waiting_host_signature"
        passed = False
        next_owner = "host"
        required_evidence = ["host_signature"]
        allowed_actions = ["collect_host_signature"]
    elif invalid_signature:
        outcome = "review_invalid"
        blocked_reason = "review_invalid"
        passed = False
        next_owner = "host"
        required_evidence = ["valid_host_signature"]
        allowed_actions = ["collect_valid_host_signature", "rerun_review"]
    elif model_bad:
        outcome = "review_model_mismatch"
        blocked_reason = "review_model_mismatch"
        passed = False
        next_owner = "host"
        required_evidence = ["expected_model_selfreport", "fresh_review_votes"]
        allowed_actions = ["replace_or_reconfigure_reviewer", "rerun_review"]
    elif reviewer_bad or contract_bad or duplicates:
        outcome = "review_invalid"
        blocked_reason = "review_invalid"
        passed = False
        next_owner = "reviewer"
        required_evidence = ["valid_review_contract", "fresh_review_votes"]
        allowed_actions = ["repair_review_contract", "rerun_review"]
    elif incomplete:
        outcome = "review_evidence_incomplete"
        blocked_reason = "review_evidence_incomplete"
        passed = False
        next_owner = "host"
        required_evidence = ["reviewed_evidence_fingerprint"]
        allowed_actions = ["complete_evidence", "rerun_review"]
    elif valid_total == 0 and any(
            vote["verdict"] in {"abstain", "split"} for vote in normalized):
        outcome = "review_invalid"
        blocked_reason = "review_invalid"
        passed = False
        next_owner = "reviewer"
        required_evidence = ["valid_review_contract", "fresh_review_votes"]
        allowed_actions = ["repair_review_contract", "rerun_review"]
    elif advisory_policy and quorum_seats <= 0:
        # 全席同源：这一档不能退化成「没有反对就算过」——放行必须有一张跨源票。
        outcome = "review_no_quorum_seat"
        blocked_reason = "review_no_quorum_seat"
        passed = False
        next_owner = "reviewer"
        required_evidence = ["independent_reviewer_identity"]
        allowed_actions = ["replace_or_reconfigure_reviewer"]
    elif seats == 0 or valid_total != (quorum_seats if advisory_policy else seats):
        outcome = "review_quorum_not_reached"
        blocked_reason = "review_quorum_not_reached"
        passed = False
        next_owner = "reviewer"
        required_evidence = ["all_registered_reviewer_votes"]
        allowed_actions = ["collect_missing_review_votes"]
    elif advisory_fails:
        # 能拦不能放：同源席的 pass 不算票，但它的 fail 指向真实缺陷，照样返工。
        outcome = "advisory_substantive_fail"
        blocked_reason = "advisory_substantive_fail"
        passed = False
        repair_allowed = True
        next_owner = "implementer"
        required_evidence = ["implementer_fix_result", "build_test_results", "fresh_review_votes"]
        allowed_actions = ["request_implementer_fix"]
        failure = {
            "kind": "advisory_substantive_fail",
            "reason": "advisory_substantive_fail",
            "detail": "同源建议席给出实质 fail：该票不能用来放行，但可以用来拦；按缺陷返工后重跑评审",
            "reviewer_ids": [vote.get("reviewer_id") for vote in advisory_fails],
        }
    elif pass_count >= required_pass:
        outcome = "ready"
        blocked_reason = None
        allowed_actions = ["mark_ready"]
        repair_allowed = False
    elif same_vendor_seats and pass_count < valid_total:
        outcome = "review_not_unanimous_same_vendor"
        blocked_reason = "review_not_unanimous_same_vendor"
        passed = False
        repair_allowed = bool(substantive_fails)
        next_owner = "implementer" if repair_allowed else "reviewer"
        required_evidence = (["implementer_fix_result", "build_test_results", "fresh_review_votes"]
                             if repair_allowed else ["unanimous_same_vendor_votes"])
        allowed_actions = (["request_implementer_fix"] if repair_allowed
                           else ["collect_unanimous_same_vendor_votes"])
    elif substantive_fails:
        outcome = "substantive_fail"
        blocked_reason = "review_substantive_fail"
        passed = False
        repair_allowed = True
        next_owner = "implementer"
        required_evidence = ["implementer_fix_result", "build_test_results", "fresh_review_votes"]
        allowed_actions = ["request_implementer_fix"]
    else:
        outcome = "review_tie"
        blocked_reason = "review_tie"
        passed = False
        next_owner = "reviewer"
        required_evidence = ["two_thirds_valid_pass_votes"]
        allowed_actions = ["collect_more_pass_votes"]

    result = {
        "outcome": outcome,
        "allowed_actions": allowed_actions,
        "blocked_reason": blocked_reason,
        "next_owner": next_owner,
        "required_evidence": required_evidence,
        "policy_version": policy_version or POLICY_VERSION,
        "repair_allowed": repair_allowed,
        "passed": passed,
        "counts": counts,
        "failure": failure,
        "vote_states": [{
            "reviewer_id": vote.get("reviewer_id"),
            "verdict": vote["verdict"],
            "valid": vote["valid"],
            "status": vote.get("status"),
            "reason": vote.get("reason"),
        } for vote in normalized],
    }
    if advisory_policy:
        # 证据强度：只有全跨源票才配叫 cross_vendor；混了同源席就是 advisory_mixed。
        result["independence_strength"] = "advisory_mixed" if advisory_votes else "cross_vendor"
        if advisory_votes:
            result["note"] = ("含 %d 席同源建议席，本次不含跨厂商独立票"
                              % len(advisory_votes))
    return result


def _self_test() -> None:
    def seat(reviewer: str, verdict: str = "pass", **extra: Any) -> dict:
        vote = {
            "reviewer_id": reviewer,
            "verdict": verdict,
            "evidence_fingerprint": "fp-current",
            "provider": "vendor-a",
            "model": f"model-{reviewer}",
        }
        vote.update(extra)
        return vote

    # decide_review 没有 current_evidence_fingerprint 形参：归一已在测试票上完成。
    def normalized(vote: dict, **kwargs: Any) -> dict:
        return normalize_vote(vote, current_evidence_fingerprint="fp-current", **kwargs)

    all_pass = [normalized(seat(f"r{i}")) for i in range(3)]
    result = decide_review(all_pass, 3, "majority")
    assert result["passed"] and result["outcome"] == "ready"
    assert result["failure"] is None and not result["repair_allowed"]
    assert "votes" not in result and "SECRET" not in json.dumps(
        decide_review([normalized(seat("r0", output="SECRET"))], 1))

    with_fail = [normalized(seat("r0")), normalized(seat("r1")), normalized(seat("r2", "fail"))]
    result = decide_review(with_fail, 3, "majority")
    assert result["passed"] and result["outcome"] == "ready"
    assert result["failure"] and not result["repair_allowed"]

    blocked_fail = [normalized(seat("r0")), normalized(seat("r1", "fail")), normalized(seat("r2", "fail"))]
    result = decide_review(blocked_fail, 3, "majority")
    assert result["outcome"] == "substantive_fail" and result["failure"]
    assert result["repair_allowed"] and result["next_owner"] == "implementer"

    legacy_fail_output = '{"reviewer_id":"r0","verdict":"fail","reason":"needs fix"}'
    legacy_fail = normalized(seat(
        "r0", "fail", output=legacy_fail_output,
        result={"ok": False, "exit": 1, "output": legacy_fail_output},
    ))
    assert legacy_fail["valid"] and legacy_fail["channel"] == "command_failed"
    assert not is_channel_failure(legacy_fail)
    result = decide_review([legacy_fail], 1)
    assert result["outcome"] == "substantive_fail" and result["repair_allowed"]

    keyword_output = (
        '{"reviewer_id":"r0","verdict":"fail",'
        '"reason":"retry timeout caused duplicate writes"}'
    )
    keyword_fail = normalized(seat(
        "r0", "fail", reason="retry timeout caused duplicate writes",
        output=keyword_output,
        result={"ok": False, "exit": 2, "output": keyword_output},
    ))
    assert keyword_fail["valid"] and keyword_fail["channel"] == "command_failed"
    assert not is_channel_failure(keyword_fail)
    result = decide_review([keyword_fail], 1)
    assert result["outcome"] == "substantive_fail" and result["repair_allowed"]
    no_vote_nonzero = normalize_vote({
        "reviewer_id": "r0", "result": {"ok": False, "exit": 2, "output": "noise"},
    }, current_evidence_fingerprint="fp-current")
    assert no_vote_nonzero["channel"] == "command_failed"
    assert is_channel_failure(no_vote_nonzero)

    abstain = [normalized(seat("r0")), normalized(seat("r1")), normalized(seat("r2", "abstain"))]
    result = decide_review(abstain, 3, "majority")
    assert result["blocked_reason"] == "review_quorum_not_reached"
    assert not result["repair_allowed"] and result["failure"] is None

    unauthorized = normalize_vote(seat(
        "r0", result={"ok": False, "status": 401, "output": "HTTP Error 401: Unauthorized"},
    ), current_evidence_fingerprint="fp-current")
    assert unauthorized["channel"] == "401"
    assert unauthorized["channel_error"]["owner"] == "host"
    assert is_channel_failure(unauthorized)
    legacy_auth = normalize_vote({
        "reviewer_id": "r0", "output": "authentication failed: unauthorized",
    }, current_evidence_fingerprint="fp-current")
    assert legacy_auth["channel"] == "401" and legacy_auth["channel_error"]["owner"] == "host"
    legacy_quota = normalize_vote({
        "reviewer_id": "r0", "output": "weekly limit reached",
    }, current_evidence_fingerprint="fp-current")
    assert legacy_quota["channel"] == "429" and legacy_quota["channel_error"]["retryable"]
    legacy_missing_model = normalize_vote({
        "reviewer_id": "r0", "output": "model not found",
    }, current_evidence_fingerprint="fp-current")
    assert legacy_missing_model["channel"] == "reviewer_unavailable"
    assert not legacy_missing_model["channel_error"]["retryable"]
    assert not unauthorized["channel_error"]["retryable"]
    result = decide_review([unauthorized], 1)
    assert result["blocked_reason"] == "reviewer_unavailable" and not result["repair_allowed"]

    gateway = classify_http_status(502, attempt=0)
    assert gateway.retryable
    assert not classify_http_status(502, attempt=1).retryable
    bad_gateway = normalize_vote(seat(
        "r0", result={"ok": False, "output": "HTTP 502 Bad Gateway"},
    ), current_evidence_fingerprint="fp-current")
    result = decide_review([bad_gateway], 1)
    assert result["blocked_reason"] == "reviewer_unavailable"
    assert "retry_review_same_evidence_once" in result["allowed_actions"]
    assert not result["repair_allowed"]

    timeout = normalize_vote(seat(
        "r0", "fail", result={"ok": False, "timeout": True, "handle": "review-handle-7"},
    ), current_evidence_fingerprint="fp-current")
    assert timeout["channel"] == "timeout" and timeout["substantive"] is None
    assert timeout["channel_error"]["handle"] == "review-handle-7"
    result = decide_review([timeout], 1)
    assert result["blocked_reason"] == "reviewer_unavailable"
    assert not result["repair_allowed"] and result["failure"] is None

    rate_limit = classify_http_status(429, retry_after="17")
    assert rate_limit.retryable and rate_limit.retry_after == "17"
    http_rate_limit = HTTPError(
        "https://example.invalid", 429, "Too Many Requests", {"Retry-After": "19"}, None,
    )
    assert classify_channel_error(http_rate_limit).retry_after == "19"
    expired = classify_channel_error(subprocess.TimeoutExpired("review", 30), handle="h")
    assert expired.code == "timeout" and expired.handle == "h"

    drift = normalize_vote(seat("r0", evidence_fingerprint="fp-old"), current_evidence_fingerprint="fp-current")
    assert drift["evidence"] == "drift" and not drift["valid"]
    result = decide_review([drift], 1)
    assert result["outcome"] == "evidence_drift" and not result["repair_allowed"]

    drift_fail = normalize_vote(
        seat("r0", "fail", evidence_fingerprint="fp-old"),
        current_evidence_fingerprint="fp-current",
    )
    result = decide_review([drift_fail], 1)
    assert result["outcome"] == "evidence_drift" and not result["repair_allowed"]
    assert result["failure"] and result["failure"]["kind"] == "substantive_fail"

    all_abstain = [normalized(seat(f"r{i}", "abstain")) for i in range(2)]
    result = decide_review(all_abstain, 2, "legacy_all")
    assert result["outcome"] == "review_invalid" and result["blocked_reason"] == "review_invalid"
    assert not result["repair_allowed"] and result["failure"] is None

    parsed_unavailable = normalize_vote({
        "reviewer_id": "r0",
        "output": ('{"reviewer_id":"r0","verdict":"fail",'
                   '"status":"reviewer_unavailable","reason":"relay HTTP 502"}'),
        "result": {"ok": False, "exit": 2, "output": ""},
    }, current_evidence_fingerprint="fp-current")
    assert parsed_unavailable["channel"] == "reviewer_unavailable"
    assert not parsed_unavailable["valid"]
    result = decide_review([parsed_unavailable], 1)
    assert result["blocked_reason"] == "reviewer_unavailable"
    assert not result["repair_allowed"] and result["failure"] is None

    wrong_model = normalize_vote(
        seat("r0", selfreported_model="someone/else"),
        expected_model=("vendor-a", "model-r0"),
        require_model_selfreport=True,
        current_evidence_fingerprint="fp-current",
    )
    assert wrong_model["identity"] == "model_mismatch" and not wrong_model["valid"]

    same_source = normalize_vote(
        seat("r0"), sailor_model={"provider": "vendor-a", "model": "model-r0"},
        independence_policy="cross_vendor", current_evidence_fingerprint="fp-current",
    )
    assert same_source["identity"] == "same_source" and not same_source["valid"]
    result = decide_review([same_source], 1)
    assert result["blocked_reason"] == "review_identity_mismatch" and not result["repair_allowed"]

    majority = [normalized(seat("r0")), normalized(seat("r1")), normalized(seat("r2"))]
    result = decide_review(majority, 3, "majority")
    assert result["passed"] and result["counts"]["required_pass"] == 2
    same_vendor = [
        normalize_vote(seat("r0", independence="same_vendor"), independence_policy="multi_session"),
        normalize_vote(seat("r1", independence="same_vendor"), independence_policy="multi_session"),
        normalize_vote(seat("r2", independence="same_vendor"), independence_policy="multi_session"),
    ]
    result = decide_review(same_vendor, 3, "majority")
    assert result["passed"] and result["counts"]["required_pass"] == 3
    same_vendor_fail = list(same_vendor)
    same_vendor_fail[-1] = normalize_vote(
        seat("r2", "fail", independence="same_vendor"), independence_policy="multi_session",
    )
    result = decide_review(same_vendor_fail, 3, "majority")
    assert result["outcome"] == "review_not_unanimous_same_vendor"
    assert result["blocked_reason"] == "review_not_unanimous_same_vendor"
    assert result["repair_allowed"] and result["failure"]

    advisory = decide_review([unauthorized], 1, advisory=True)
    assert advisory["passed"] and advisory["blocked_reason"] is None
    assert advisory["outcome"] == "advisory_ready" and not advisory["repair_allowed"]

    invalid_contract = normalize_vote({"reviewer_id": "r0", "output": '{"reviewer_id":"r0"}'},
                                      current_evidence_fingerprint="fp-current")
    assert invalid_contract["contract"] == "missing_verdict" and not invalid_contract["valid"]
    print(f"review_policy self-test PASS ({POLICY_VERSION})")


if __name__ == "__main__":
    if sys.argv[1:] == ["--self-test"]:
        _self_test()
    elif sys.argv[1:]:
        raise SystemExit("usage: python3 review_policy.py --self-test")
    else:
        _self_test()

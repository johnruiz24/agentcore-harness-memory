#!/usr/bin/env python3
from __future__ import annotations

import json
import mimetypes
import os
import re
import threading
import time
import uuid
from hashlib import sha1
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import boto3
from botocore.config import Config
from botocore.exceptions import NoCredentialsError, ProfileNotFound

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
INDEX_FILE = STATIC_DIR / "index.html"

CHANNEL_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
DEFAULT_REGION = os.environ.get("AWS_DEFAULT_REGION", "eu-central-1")
DEFAULT_PROFILE = os.environ.get("AWS_PROFILE", "")
DEFAULT_HARNESS_ID = "Enterprise_CollabDemo_IAM_0504-da7fT3P6cu"
RUNS_DIR = BASE_DIR / "runs"

_HARNESS_CACHE: dict[str, dict[str, Any]] = {}
AWS_CLIENT_CONFIG = Config(
    connect_timeout=10,
    read_timeout=600,
    retries={"max_attempts": 5, "mode": "standard"},
)
SUPPORTED_EXPECTED_FORMATS = ["auto", "html", "markdown", "svg", "svg_and_integrate", "text"]
SERVER_BUILD = "2026-05-05T12:40Z"
EXPOSE_HEALTH_IDENTITY = os.environ.get("COLLAB_EXPOSE_HEALTH_IDENTITY", "").lower() in {"1", "true", "yes"}
COGNITO_AUTH_BASE_URL = os.environ.get("COGNITO_AUTH_BASE_URL", "").rstrip("/")
COGNITO_CLIENT_ID = os.environ.get("COGNITO_CLIENT_ID", "").strip()
COGNITO_REDIRECT_URI = os.environ.get("COGNITO_REDIRECT_URI", "").strip()
COGNITO_OAUTH_SCOPE = os.environ.get("COGNITO_OAUTH_SCOPE", "openid email profile").strip()

_INVOKE_JOBS: dict[str, dict[str, Any]] = {}
_INVOKE_JOBS_LOCK = threading.Lock()


def _json_response(handler: BaseHTTPRequestHandler, payload: dict[str, Any], code: int = 200) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(code)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def _new_invoke_job(payload: dict[str, Any]) -> str:
    job_id = f"invoke-{uuid.uuid4().hex}"
    now = datetime.now(timezone.utc).isoformat()
    with _INVOKE_JOBS_LOCK:
        _INVOKE_JOBS[job_id] = {
            "jobId": job_id,
            "status": "queued",
            "createdAt": now,
            "updatedAt": now,
            "payload": payload,
        }
        # keep memory bounded
        if len(_INVOKE_JOBS) > 300:
            oldest = sorted(
                _INVOKE_JOBS.values(),
                key=lambda x: x.get("updatedAt", ""),
            )[:100]
            for item in oldest:
                _INVOKE_JOBS.pop(item["jobId"], None)
    return job_id


def _set_invoke_job(job_id: str, **updates: Any) -> None:
    with _INVOKE_JOBS_LOCK:
        cur = _INVOKE_JOBS.get(job_id)
        if not cur:
            return
        cur.update(updates)
        cur["updatedAt"] = datetime.now(timezone.utc).isoformat()


def _get_invoke_job(job_id: str) -> dict[str, Any] | None:
    with _INVOKE_JOBS_LOCK:
        item = _INVOKE_JOBS.get(job_id)
        return dict(item) if item else None


def _invoke_from_payload(payload: dict[str, Any]) -> dict[str, Any]:
    return _invoke(
        harness_id=payload.get("harness_id", DEFAULT_HARNESS_ID),
        channel_id=payload.get("channel_id", "demo-room"),
        user_id=payload.get("user_id", "user1"),
        prompt=payload.get("prompt", ""),
        timeout_seconds=int(payload.get("timeout_seconds", 40)),
        aws_profile=payload.get("aws_profile", DEFAULT_PROFILE),
        aws_region=payload.get("aws_region", DEFAULT_REGION),
        runtime_session_id=payload.get("runtime_session_id"),
        run_id=payload.get("run_id"),
        expected_format=payload.get("expected_format", "auto"),
        max_attempts=int(payload.get("max_attempts", 1)),
        required_tool_calls=int(payload.get("required_tool_calls", 0)),
        required_tool_name_contains=payload.get("required_tool_name_contains", []),
    )


def _start_invoke_job(payload: dict[str, Any]) -> str:
    job_id = _new_invoke_job(payload)

    def _runner() -> None:
        _set_invoke_job(job_id, status="running")
        try:
            out = _invoke_from_payload(payload)
            _set_invoke_job(job_id, status="completed", result={"ok": True, **out})
        except Exception as exc:  # noqa: BLE001
            _set_invoke_job(job_id, status="failed", error=str(exc))

    threading.Thread(target=_runner, name=f"invoke-job-{job_id}", daemon=True).start()
    return job_id


def _read_json_body(handler: BaseHTTPRequestHandler) -> dict[str, Any]:
    length = int(handler.headers.get("Content-Length", "0"))
    if length <= 0:
        return {}
    data = handler.rfile.read(length)
    return json.loads(data.decode("utf-8"))


def _validate_channel_id(channel_id: str) -> str:
    if not CHANNEL_ID_PATTERN.fullmatch(channel_id):
        raise ValueError("channel_id must match ^[a-zA-Z0-9_-]{1,64}$")
    return channel_id


def _normalize_aws(profile: str | None, region: str | None) -> tuple[str, str]:
    normalized_profile = (profile or DEFAULT_PROFILE).strip()
    normalized_region = (region or DEFAULT_REGION).strip() or DEFAULT_REGION
    return normalized_profile, normalized_region


def _session(profile: str | None, region: str | None) -> boto3.session.Session:
    normalized_profile, normalized_region = _normalize_aws(profile, region)
    if normalized_profile:
        return boto3.Session(profile_name=normalized_profile, region_name=normalized_region)
    return boto3.Session(region_name=normalized_region)


def _dp_client(profile: str | None, region: str | None):
    return _session(profile, region).client("bedrock-agentcore", config=AWS_CLIENT_CONFIG)


def _cp_client(profile: str | None, region: str | None):
    return _session(profile, region).client("bedrock-agentcore-control", config=AWS_CLIENT_CONFIG)


def _aws_identity(profile: str | None, region: str | None) -> dict[str, Any]:
    normalized_profile, normalized_region = _normalize_aws(profile, region)
    try:
        sts = _session(normalized_profile, normalized_region).client("sts")
        identity = sts.get_caller_identity()
        return {
            "authenticated": True,
            "account": identity.get("Account", ""),
            "arn": identity.get("Arn", ""),
            "profile": normalized_profile or "(default-chain)",
            "region": normalized_region,
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "authenticated": False,
            "profile": normalized_profile or "(default-chain)",
            "region": normalized_region,
            "error": str(exc),
        }


def _safe_name(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "_", name).strip("._") or "unnamed"


def _ensure_run_dir(channel_id: str, run_id: str) -> Path:
    run_dir = RUNS_DIR / _safe_name(channel_id) / _safe_name(run_id)
    run_dir.mkdir(parents=True, exist_ok=True)
    return run_dir


def _decode_tool_use_input(raw: str) -> dict[str, Any]:
    try:
        return json.loads(raw)
    except Exception:  # noqa: BLE001
        return {"rawInput": raw}


def _write_artifact(run_dir: Path, session_id: str, user_id: str, source_name: str, text: str) -> dict[str, Any]:
    source_clean = _safe_name(source_name)
    filename = f"{_safe_name(user_id)}-{_safe_name(session_id)}-{source_clean}"
    if not Path(filename).suffix:
        filename = f"{filename}.txt"
    path = run_dir / filename
    path.write_text(text, encoding="utf-8")
    rel = path.relative_to(BASE_DIR).as_posix()
    return {
        "name": path.name,
        "path": str(path),
        "url": f"/{rel}",
        "sizeBytes": path.stat().st_size,
    }


def _looks_like_markdown(text: str) -> bool:
    stripped = (text or "").strip()
    if not stripped:
        return False
    if stripped.startswith(("#", "- ", "* ", "• ")):
        return True
    if re.match(r"^\d+\.\s+", stripped):
        return True
    if any(marker in text for marker in ("\n## ", "\n- ", "\n* ", "\n• ")):
        return True
    if re.search(r"\n\d+\.\s+", text):
        return True
    return False


def _response_artifact(run_dir: Path, session_id: str, user_id: str, final_text: str) -> list[dict[str, Any]]:
    cleaned = final_text.strip()
    if not cleaned:
        return []
    artifacts: list[dict[str, Any]] = []
    try:
        artifacts.append(_write_artifact(run_dir, session_id, user_id, "assistant-response.txt", final_text))
    except Exception:  # noqa: BLE001
        pass

    # Content-driven materialization (no prompt-based assumptions).
    lowered = cleaned.lower()
    material = cleaned

    # Prefer structured fenced blocks when present, even if text includes extra notes.
    fenced = re.search(r"```(?:\s*(html|markdown|md|svg))?\s*\n(.*?)\n```", cleaned, flags=re.IGNORECASE | re.DOTALL)
    if fenced:
        lang = (fenced.group(1) or "").lower()
        block = (fenced.group(2) or "").strip()
        if block:
            material = block
            lowered = material.lower()
            try:
                if lang == "svg" or (lowered.startswith("<svg") and "</svg>" in lowered):
                    artifacts.append(_write_artifact(run_dir, session_id, user_id, "assistant-response-materialized.svg", material))
                elif lang in {"html"} or (lowered.startswith("<!doctype html") or (lowered.startswith("<html") and "</html>" in lowered)):
                    artifacts.append(_write_artifact(run_dir, session_id, user_id, "assistant-response-materialized.html", material))
                elif lang in {"markdown", "md"} or _looks_like_markdown(material):
                    artifacts.append(_write_artifact(run_dir, session_id, user_id, "assistant-response-materialized.md", material))
            except Exception:  # noqa: BLE001
                pass

    # Fallback: capture inline XML/HTML envelopes anywhere in text.
    if "assistant-response-materialized.svg" not in [a["name"] for a in artifacts]:
        svg_match = re.search(r"(<svg[\s\S]*?</svg>)", cleaned, flags=re.IGNORECASE)
        if svg_match:
            try:
                artifacts.append(
                    _write_artifact(
                        run_dir,
                        session_id,
                        user_id,
                        "assistant-response-materialized.svg",
                        svg_match.group(1).strip(),
                    )
                )
            except Exception:  # noqa: BLE001
                pass

    if "assistant-response-materialized.html" not in [a["name"] for a in artifacts]:
        html_match = re.search(r"(<html[\s\S]*?</html>)", cleaned, flags=re.IGNORECASE)
        if html_match:
            try:
                artifacts.append(
                    _write_artifact(
                        run_dir,
                        session_id,
                        user_id,
                        "assistant-response-materialized.html",
                        html_match.group(1).strip(),
                    )
                )
            except Exception:  # noqa: BLE001
                pass

    try:
        if lowered.startswith("<!doctype html") or (lowered.startswith("<html") and "</html>" in lowered):
            artifacts.append(_write_artifact(run_dir, session_id, user_id, "assistant-response-materialized.html", material))
        elif lowered.startswith("<svg") and "</svg>" in lowered:
            artifacts.append(_write_artifact(run_dir, session_id, user_id, "assistant-response-materialized.svg", material))
        elif _looks_like_markdown(material):
            artifacts.append(_write_artifact(run_dir, session_id, user_id, "assistant-response-materialized.md", material))
    except Exception:  # noqa: BLE001
        pass

    dedup: dict[str, dict[str, Any]] = {}
    for item in artifacts:
        dedup[item.get("url", item.get("path", item.get("name", "")))] = item
    return list(dedup.values())


def _artifact_name_from_content(content: str, idx: int) -> str:
    stripped = content.lstrip()
    lowered = stripped.lower()
    if lowered.startswith("<!doctype html") or lowered.startswith("<html"):
        return f"materialized-{idx}.html"
    if lowered.startswith("<svg"):
        return f"materialized-{idx}.svg"
    if _looks_like_markdown(content):
        return f"materialized-{idx}.md"
    return f"materialized-{idx}.txt"


def _recover_markdown_from_tool_calls(
    run_dir: Path,
    session_id: str,
    user_id: str,
    tool_calls: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    merged_lines: list[str] = []
    for tc in tool_calls or []:
        text = (tc.get("resultText") or "").strip()
        if not text:
            continue
        merged_lines.append(text)
    if not merged_lines:
        return []
    merged_text = "\n\n".join(merged_lines).strip()
    if not _looks_like_markdown(merged_text):
        return []
    try:
        return [
            _write_artifact(
                run_dir=run_dir,
                session_id=session_id,
                user_id=user_id,
                source_name="assistant-response-tool-recovered.md",
                text=merged_text,
            )
        ]
    except Exception:  # noqa: BLE001
        return []


def _extract_materialized_from_execute_code(
    run_dir: Path,
    session_id: str,
    user_id: str,
    code: str,
) -> list[dict[str, Any]]:
    artifacts: list[dict[str, Any]] = []
    # Capture multiline triple-quoted literals often used to build html/md/svg payloads.
    blocks = re.findall(r"(?:'''|\"\"\")(.*?)(?:'''|\"\"\")", code, flags=re.DOTALL)
    seen: set[str] = set()
    for i, block in enumerate(blocks, 1):
        candidate = block.strip()
        if len(candidate) < 80:
            continue
        digest = sha1(candidate.encode("utf-8")).hexdigest()
        if digest in seen:
            continue
        seen.add(digest)
        name = _artifact_name_from_content(candidate, i)
        try:
            artifacts.append(_write_artifact(run_dir, session_id, user_id, name, candidate))
        except Exception:  # noqa: BLE001
            pass
    return artifacts


def _parse_stream(
    stream_response: dict[str, Any],
    run_dir: Path,
    session_id: str,
    user_id: str,
) -> dict[str, Any]:
    text_chunks: list[str] = []
    trace: list[dict[str, Any]] = []
    tools: dict[str, dict[str, Any]] = {}
    tool_order: list[str] = []
    artifacts: list[dict[str, Any]] = []
    content_block_types: dict[int, str] = {}
    current_tool_result: str | None = None
    current_message_idx = 0
    usage_snapshots: list[dict[str, Any]] = []

    for event_idx, event in enumerate(stream_response.get("stream", []), 1):
        if "messageStart" in event:
            current_message_idx += 1
            role = event["messageStart"].get("role", "")
            trace.append({"eventIdx": event_idx, "type": "messageStart", "messageIndex": current_message_idx, "role": role})
            continue

        if "contentBlockStart" in event:
            start = event["contentBlockStart"].get("start", {})
            block_idx = event["contentBlockStart"].get("contentBlockIndex", -1)
            if "toolUse" in start:
                tool_use = start["toolUse"]
                tool_id = tool_use.get("toolUseId", f"tooluse-{uuid.uuid4().hex}")
                tool_name = tool_use.get("name", "unknown_tool")
                content_block_types[block_idx] = "toolUse"
                tools[tool_id] = {
                    "toolUseId": tool_id,
                    "name": tool_name,
                    "inputRaw": "",
                    "input": None,
                    "status": "pending",
                    "resultText": "",
                    "resources": [],
                }
                tool_order.append(tool_id)
                trace.append(
                    {
                        "eventIdx": event_idx,
                        "type": "toolUseStart",
                        "messageIndex": current_message_idx,
                        "toolUseId": tool_id,
                        "toolName": tool_name,
                    }
                )
            elif "toolResult" in start:
                tr = start["toolResult"]
                current_tool_result = tr.get("toolUseId")
                content_block_types[block_idx] = "toolResult"
                if current_tool_result and current_tool_result in tools:
                    tools[current_tool_result]["status"] = tr.get("status", "unknown")
                trace.append(
                    {
                        "eventIdx": event_idx,
                        "type": "toolResultStart",
                        "messageIndex": current_message_idx,
                        "toolUseId": current_tool_result,
                        "status": tr.get("status", "unknown"),
                    }
                )
            else:
                content_block_types[block_idx] = "assistantText"
            continue

        if "contentBlockDelta" in event:
            cbd = event["contentBlockDelta"]
            block_idx = cbd.get("contentBlockIndex", -1)
            delta = cbd.get("delta", {})
            if "text" in delta:
                text_chunks.append(delta["text"])
                trace.append(
                    {
                        "eventIdx": event_idx,
                        "type": "assistantTextDelta",
                        "messageIndex": current_message_idx,
                        "preview": delta["text"][:160],
                    }
                )
            elif "toolUse" in delta:
                if content_block_types.get(block_idx) == "toolUse":
                    latest_tool_id = tool_order[-1] if tool_order else None
                    if latest_tool_id:
                        tools[latest_tool_id]["inputRaw"] += delta["toolUse"].get("input", "")
            elif "toolResult" in delta and current_tool_result:
                entries = delta.get("toolResult", [])
                for entry in entries:
                    if "text" in entry:
                        tools[current_tool_result]["resultText"] += entry["text"]
                    if "resource" in entry:
                        resource = entry["resource"]
                        uri = resource.get("uri", "")
                        mime = resource.get("mimeType", "")
                        name = Path(uri.replace("file://", "")).name if uri else "resource.txt"
                        payload = resource.get("text", "")
                        res_obj = {"uri": uri, "mimeType": mime, "name": name}
                        tools[current_tool_result]["resources"].append(res_obj)
                        if isinstance(payload, str) and payload:
                            ext = Path(name).suffix.lower()
                            if ext in {".html", ".md", ".svg"} or mime in {"text/html", "text/markdown", "image/svg+xml"}:
                                artifacts.append(_write_artifact(run_dir, session_id, user_id, name, payload))
            continue

        if "contentBlockStop" in event:
            current_tool_result = None
            continue

        if "messageStop" in event:
            stop_reason = event["messageStop"].get("stopReason", "")
            trace.append(
                {"eventIdx": event_idx, "type": "messageStop", "messageIndex": current_message_idx, "stopReason": stop_reason}
            )
            continue

        if "metadata" in event:
            md = event["metadata"]
            usage = md.get("usage", {})
            metrics = md.get("metrics", {})
            usage_snapshots.append({"usage": usage, "metrics": metrics})
            trace.append(
                {
                    "eventIdx": event_idx,
                    "type": "metadata",
                    "usage": usage,
                    "metrics": metrics,
                }
            )
            continue

    for tool_id in tool_order:
        raw = tools[tool_id].get("inputRaw", "")
        tools[tool_id]["input"] = _decode_tool_use_input(raw) if raw else None
        parsed_input = tools[tool_id]["input"] or {}
        ci_input = parsed_input.get("code_interpreter_input", {})
        action = ci_input.get("action", {})
        if action.get("type") == "writeFiles":
            for item in action.get("content", []):
                path = item.get("path", "")
                text = item.get("text", "")
                if not path or not isinstance(text, str) or not text:
                    continue
                try:
                    artifacts.append(_write_artifact(run_dir, session_id, user_id, path, text))
                except Exception:  # noqa: BLE001
                    pass
        if action.get("type") == "executeCode":
            code_blob = action.get("code", "")
            if isinstance(code_blob, str) and code_blob:
                artifacts.extend(
                    _extract_materialized_from_execute_code(
                        run_dir=run_dir,
                        session_id=session_id,
                        user_id=user_id,
                        code=code_blob,
                    )
                )

    final_text = "".join(text_chunks).strip()
    tool_calls = [tools[x] for x in tool_order]
    return {
        "finalText": final_text,
        "trace": trace,
        "toolCalls": tool_calls,
        "usageSnapshots": usage_snapshots,
        "artifacts": artifacts,
    }


def _resolve_harness(harness_id: str, profile: str | None, region: str | None) -> dict[str, Any]:
    normalized_profile, normalized_region = _normalize_aws(profile, region)
    cache_key = f"{normalized_profile}|{normalized_region}|{harness_id}"
    cached = _HARNESS_CACHE.get(cache_key)
    if cached:
        return cached
    harness = _cp_client(normalized_profile, normalized_region).get_harness(harnessId=harness_id)["harness"]
    mem_cfg = harness.get("memory", {}).get("agentCoreMemoryConfiguration", {})
    retrieval = mem_cfg.get("retrievalConfig", {})
    semantic_cfg = retrieval.get("/semantic/{actorId}/", {})
    out = {
        "harnessId": harness["harnessId"],
        "harnessName": harness["harnessName"],
        "harnessArn": harness["arn"],
        "memoryId": mem_cfg.get("arn", "").split("/")[-1] if mem_cfg.get("arn") else "",
        "semanticStrategyId": semantic_cfg.get("strategyId", ""),
        "profile": normalized_profile or "(default-chain)",
        "region": normalized_region,
    }
    _HARNESS_CACHE[cache_key] = out
    return out


def _append_chat_record(
    dp: Any,
    memory_id: str,
    strategy_id: str,
    namespace: str,
    user_id: str,
    prompt: str,
    response: str,
) -> None:
    if not memory_id or not strategy_id:
        return
    text = f"CHAT user={user_id} prompt={prompt[:300]} response={response[:300]}"
    dp.batch_create_memory_records(
        memoryId=memory_id,
        records=[
            {
                "requestIdentifier": f"chat-{uuid.uuid4().hex[:10]}",
                "namespaces": [namespace],
                "content": {"text": text},
                "timestamp": datetime.now(timezone.utc),
                "memoryStrategyId": strategy_id,
            }
        ],
    )


def _invoke(
    harness_id: str,
    channel_id: str,
    user_id: str,
    prompt: str,
    timeout_seconds: int = 40,
    aws_profile: str | None = None,
    aws_region: str | None = None,
    run_id: str | None = None,
    runtime_session_id: str | None = None,
    expected_format: str | None = None,
    max_attempts: int = 1,
    required_tool_calls: int = 0,
    required_tool_name_contains: list[str] | None = None,
) -> dict[str, Any]:
    channel = _validate_channel_id(channel_id)
    if not prompt.strip():
        raise ValueError("prompt is required")
    info = _resolve_harness(harness_id, aws_profile, aws_region)
    actor_id = f"channel-{channel}"
    session_id = runtime_session_id or f"{user_id}-{uuid.uuid4().hex}"
    effective_run_id = run_id or f"run-{int(time.time())}-{uuid.uuid4().hex[:8]}"
    run_dir = _ensure_run_dir(channel, effective_run_id)
    invoke_started_at = datetime.now(timezone.utc)

    dp = _dp_client(aws_profile, aws_region)
    normalized_expected = (expected_format or "auto").strip().lower()
    allowed_expected = set(SUPPORTED_EXPECTED_FORMATS)
    if normalized_expected not in allowed_expected:
        raise ValueError(f"expected_format must be one of {sorted(allowed_expected)}")
    attempts = max(1, min(int(max_attempts), 3))
    min_tool_calls = max(0, int(required_tool_calls or 0))
    required_tool_tokens = [
        str(token).strip().lower()
        for token in (required_tool_name_contains or [])
        if str(token).strip()
    ]

    def _materialized_format(artifact_name: str) -> str:
        lower = artifact_name.lower()
        if lower.endswith(".html"):
            return "html"
        if lower.endswith(".md"):
            return "markdown"
        if lower.endswith(".svg"):
            return "svg"
        return "text"

    def _is_valid_for_expected(text_value: str, artifacts_value: list[dict[str, Any]], expected: str) -> tuple[bool, str]:
        if expected == "auto":
            return (bool(text_value.strip()), "auto accepts non-empty response")
        formats = {_materialized_format(a.get("name", "")) for a in artifacts_value if a.get("name")}
        if expected == "svg_and_integrate":
            expected = "svg"
        if expected in {"html", "markdown", "svg"}:
            if expected in formats:
                return (True, f"found artifact format={expected}")
            return (False, f"missing artifact format={expected}; found={sorted(formats)}")
        if expected == "text":
            return (bool(text_value.strip()), "text requires non-empty response")
        return (False, "unknown expected format")

    def _is_valid_for_tool_requirements(tool_calls_value: list[dict[str, Any]]) -> tuple[bool, str]:
        if min_tool_calls <= 0 and not required_tool_tokens:
            return (True, "no tool requirements")
        tool_calls_value = tool_calls_value or []
        if len(tool_calls_value) < min_tool_calls:
            return (
                False,
                f"insufficient tool calls; required>={min_tool_calls}, got={len(tool_calls_value)}",
            )
        used_names = [str(x.get("name", "")).lower() for x in tool_calls_value]
        for token in required_tool_tokens:
            if not any(token in name for name in used_names):
                return (
                    False,
                    f"required tool token '{token}' not found in used tool names={used_names}",
                )
        return (True, "tool requirements satisfied")

    attempt_summaries: list[dict[str, Any]] = []
    last_parsed: dict[str, Any] | None = None
    last_text = ""
    merged_artifacts: list[dict[str, Any]] = []
    trace_path: Path | None = None
    final_valid = False
    validation_reason = ""
    current_prompt = prompt
    transient_tool_err_tokens = (
        "runtimeClientError",
        "Failed to load tool",
        "remote_mcp",
        "Failed to start MCP client",
    )
    transient_capacity_err_tokens = (
        "runtimeClientError",
        "ServiceUnavailableException",
        "Too many connections",
        "ConverseStream",
    )

    def _invoke_harness_with_retries(user_prompt: str) -> dict[str, Any]:
        last_exc: Exception | None = None
        max_transient_tries = 6
        for transient_try in range(1, max_transient_tries + 1):
            try:
                return dp.invoke_harness(
                    harnessArn=info["harnessArn"],
                    runtimeSessionId=session_id,
                    actorId=actor_id,
                    timeoutSeconds=timeout_seconds,
                    maxIterations=30,
                    maxTokens=8000,
                    messages=[{"role": "user", "content": [{"text": user_prompt}]}],
                )
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                msg = str(exc)
                is_transient_tool_bootstrap = all(tok in msg for tok in transient_tool_err_tokens[:2]) or (
                    "runtimeClientError" in msg and ("remote_mcp" in msg or "MCP client" in msg)
                )
                is_transient_capacity = all(tok in msg for tok in transient_capacity_err_tokens[:3]) and (
                    "ConverseStream" in msg or "Bedrock region" in msg
                )
                is_transient = is_transient_tool_bootstrap or is_transient_capacity
                if not is_transient or transient_try >= max_transient_tries:
                    raise
                sleep_seconds = min(20.0, 1.25 * (2 ** (transient_try - 1)))
                time.sleep(sleep_seconds)
        if last_exc:
            raise last_exc
        raise RuntimeError("invoke_harness retry loop exited unexpectedly")

    for attempt in range(1, attempts + 1):
        response = _invoke_harness_with_retries(current_prompt)
        parsed = _parse_stream(response, run_dir=run_dir, session_id=session_id, user_id=user_id)
        text = parsed["finalText"]

        trace_path = run_dir / f"{_safe_name(user_id)}-{_safe_name(session_id)}-trace-attempt-{attempt}.json"
        trace_path.write_text(
            json.dumps(
                {
                    "runId": effective_run_id,
                    "channelId": channel,
                    "actorId": actor_id,
                    "sessionId": session_id,
                    "userId": user_id,
                    "attempt": attempt,
                    "expectedFormat": normalized_expected,
                    "prompt": current_prompt,
                    "toolCalls": parsed["toolCalls"],
                    "trace": parsed["trace"],
                    "usageSnapshots": parsed["usageSnapshots"],
                    "artifacts": parsed["artifacts"],
                    "finalText": text,
                },
                ensure_ascii=False,
                indent=2,
                default=str,
            ),
            encoding="utf-8",
        )

        text_artifacts = _response_artifact(
            run_dir=run_dir,
            session_id=session_id,
            user_id=user_id,
            final_text=text,
        )
        existing_urls = {a.get("url") for a in parsed["artifacts"]}
        attempt_artifacts = list(parsed["artifacts"])
        for artifact in text_artifacts:
            if artifact.get("url") not in existing_urls:
                attempt_artifacts.append(artifact)
                existing_urls.add(artifact.get("url"))

        # If model used tools and satisfied tool requirements but returned no materialized markdown,
        # recover markdown from tool-result text to avoid false negative validations.
        if normalized_expected == "markdown" and "markdown" not in {_materialized_format(a.get("name", "")) for a in attempt_artifacts}:
            recovered = _recover_markdown_from_tool_calls(
                run_dir=run_dir,
                session_id=session_id,
                user_id=user_id,
                tool_calls=parsed.get("toolCalls", []),
            )
            for artifact in recovered:
                if artifact.get("url") not in existing_urls:
                    attempt_artifacts.append(artifact)
                    existing_urls.add(artifact.get("url"))

        format_valid, format_reason = _is_valid_for_expected(text, attempt_artifacts, normalized_expected)
        tool_valid, tool_reason = _is_valid_for_tool_requirements(parsed.get("toolCalls", []))
        valid = format_valid and tool_valid
        reason = f"{format_reason}; {tool_reason}"
        attempt_summaries.append(
            {
                "attempt": attempt,
                "valid": valid,
                "reason": reason,
                "artifactCount": len(attempt_artifacts),
            }
        )

        last_parsed = parsed
        last_text = text
        merged_artifacts = attempt_artifacts
        final_valid = valid
        validation_reason = reason

        if valid:
            break
        if attempt < attempts:
            tool_requirement_hint = ""
            if min_tool_calls > 0 or required_tool_tokens:
                tool_requirement_hint = (
                    f" Also mandatory: use at least {max(min_tool_calls, 1)} tool call(s)"
                    + (f" including tool names containing {required_tool_tokens}." if required_tool_tokens else ".")
                )
            current_prompt = (
                f"Original request:\n{prompt}\n\n"
                f"Your last output failed validation for required format '{normalized_expected}' ({reason}). "
                f"Return ONLY the final deliverable in valid {normalized_expected} format. "
                f"{tool_requirement_hint} "
                "No explanation, no preface, no extra text."
            )

    invoke_finished_at = datetime.now(timezone.utc)
    parsed = last_parsed or {"toolCalls": [], "usageSnapshots": [], "trace": []}
    text = last_text

    namespace = f"/semantic/{actor_id}/"
    _append_chat_record(
        dp=dp,
        memory_id=info["memoryId"],
        strategy_id=info["semanticStrategyId"],
        namespace=namespace,
        user_id=user_id,
        prompt=prompt,
        response=text,
    )

    trace_path = run_dir / f"{_safe_name(user_id)}-{_safe_name(session_id)}-trace.json"
    trace_path.write_text(
        json.dumps(
            {
                "runId": effective_run_id,
                "channelId": channel,
                "actorId": actor_id,
                "sessionId": session_id,
                "userId": user_id,
                "prompt": prompt,
                "expectedFormat": normalized_expected,
                "attempts": attempt_summaries,
                "toolCalls": parsed["toolCalls"],
                "trace": parsed["trace"],
                "usageSnapshots": parsed["usageSnapshots"],
                "artifacts": merged_artifacts,
                "finalText": text,
                "validation": {"valid": final_valid, "reason": validation_reason},
            },
            ensure_ascii=False,
            indent=2,
            default=str,
        ),
        encoding="utf-8",
    )

    return {
        "harnessId": info["harnessId"],
        "harnessName": info["harnessName"],
        "harnessArn": info["harnessArn"],
        "actorId": actor_id,
        "sessionId": session_id,
        "namespace": namespace,
        "runId": effective_run_id,
        "runDir": str(run_dir),
        "invokeStartedAt": invoke_started_at.isoformat(),
        "invokeFinishedAt": invoke_finished_at.isoformat(),
        "durationMs": int((invoke_finished_at - invoke_started_at).total_seconds() * 1000),
        "prompt": prompt,
        "response": text,
        "toolCalls": parsed["toolCalls"],
        "usageSnapshots": parsed["usageSnapshots"],
        "traceEventsCount": len(parsed["trace"]),
        "artifacts": merged_artifacts,
        "expectedFormat": normalized_expected,
        "attempts": attempt_summaries,
        "validation": {"valid": final_valid, "reason": validation_reason},
        "traceFile": {
            "path": str(trace_path),
            "url": f"/{trace_path.relative_to(BASE_DIR).as_posix()}",
        },
        "awsProfile": info["profile"],
        "awsRegion": info["region"],
    }


def _resolve_run_file(url_path: str, run_dir: Path) -> Path:
    if not url_path.startswith("/runs/"):
        raise ValueError("artifact url must start with /runs/")
    candidate = (BASE_DIR / url_path.lstrip("/")).resolve()
    if not str(candidate).startswith(str(run_dir.resolve())):
        raise ValueError("artifact path escapes run directory")
    if not candidate.exists() or not candidate.is_file():
        raise ValueError(f"artifact not found: {url_path}")
    return candidate


def _inject_svg_into_html(html_text: str, svg_text: str, svg_link: str | None) -> str:
    link_html = ""
    if svg_link:
        link_html = (
            f'<p><a href="{svg_link}" target="_blank" rel="noopener">'
            "Open original SVG artifact</a></p>"
        )
    svg_block = (
        "\n<!-- Collaborative integration: injected shared SVG asset -->\n"
        "<section id=\"shared-collab-asset\" style=\"margin:2rem auto;max-width:980px;padding:1rem;border:1px solid #445;border-radius:12px;\">"
        "<h2>Shared Visual Asset</h2>"
        f"{svg_text}\n"
        f"{link_html}"
        "</section>\n"
    )
    if "</body>" in html_text:
        return html_text.replace("</body>", f"{svg_block}</body>")
    return html_text + svg_block


def _append_svg_to_markdown(markdown_text: str, svg_url: str) -> str:
    return (
        markdown_text.rstrip()
        + "\n\n---\n\n## Collaborative Integration Asset\n\n"
        + f"- Shared SVG artifact: [{svg_url}]({svg_url})\n"
        + f"- Embedded preview:\n\n<img src=\"{svg_url}\" alt=\"Shared SVG generated by collaborator\" />\n"
    )


def _integrate_run_outputs(
    channel_id: str,
    run_id: str,
    html_artifact_url: str | None,
    markdown_artifact_url: str | None,
    svg_artifact_url: str | None,
    overwrite_source_artifacts: bool = False,
) -> dict[str, Any]:
    run_dir = _ensure_run_dir(channel_id, run_id)
    if not svg_artifact_url:
        return {"ok": True, "integratedArtifacts": [], "notes": ["No SVG artifact provided; nothing to integrate."]}

    svg_path = _resolve_run_file(svg_artifact_url, run_dir)
    svg_text = svg_path.read_text(encoding="utf-8")
    integrated: list[dict[str, Any]] = []
    overwritten: list[dict[str, Any]] = []
    notes: list[str] = []

    if html_artifact_url:
        html_path = _resolve_run_file(html_artifact_url, run_dir)
        html_text = html_path.read_text(encoding="utf-8")
        html_integrated = _inject_svg_into_html(html_text, svg_text, svg_artifact_url)
        if overwrite_source_artifacts:
            html_path.write_text(html_integrated, encoding="utf-8")
            overwritten.append(
                {
                    "kind": "html",
                    "url": html_artifact_url,
                    "path": str(html_path),
                }
            )
        integrated.append(
            _write_artifact(
                run_dir=run_dir,
                session_id="collab",
                user_id="integrated",
                source_name="site-with-shared-svg.html",
                text=html_integrated,
            )
        )
    else:
        notes.append("No HTML artifact provided; skipped HTML integration.")

    if markdown_artifact_url:
        md_path = _resolve_run_file(markdown_artifact_url, run_dir)
        md_text = md_path.read_text(encoding="utf-8")
        md_integrated = _append_svg_to_markdown(md_text, svg_artifact_url)
        if overwrite_source_artifacts:
            md_path.write_text(md_integrated, encoding="utf-8")
            overwritten.append(
                {
                    "kind": "markdown",
                    "url": markdown_artifact_url,
                    "path": str(md_path),
                }
            )
        integrated.append(
            _write_artifact(
                run_dir=run_dir,
                session_id="collab",
                user_id="integrated",
                source_name="deck-with-shared-svg.md",
                text=md_integrated,
            )
        )
    else:
        notes.append("No Markdown artifact provided; skipped deck integration.")

    return {"ok": True, "integratedArtifacts": integrated, "overwrittenSourceArtifacts": overwritten, "notes": notes}


def _list_memory(
    harness_id: str,
    channel_id: str,
    max_results: int = 30,
    aws_profile: str | None = None,
    aws_region: str | None = None,
) -> dict[str, Any]:
    channel = _validate_channel_id(channel_id)
    info = _resolve_harness(harness_id, aws_profile, aws_region)
    actor_id = f"channel-{channel}"
    namespace = f"/semantic/{actor_id}/"
    if not info["memoryId"]:
        return {
            "actorId": actor_id,
            "namespace": namespace,
            "records": [],
            "awsProfile": info["profile"],
            "awsRegion": info["region"],
        }
    dp = _dp_client(aws_profile, aws_region)
    resp = dp.list_memory_records(memoryId=info["memoryId"], namespacePath=namespace, maxResults=max_results)
    records = []
    for rec in resp.get("memoryRecordSummaries", []):
        records.append(
            {
                "memoryRecordId": rec.get("memoryRecordId"),
                "text": (rec.get("content") or {}).get("text", ""),
                "createdAt": str(rec.get("createdAt", "")),
                "strategy": rec.get("memoryStrategyId"),
            }
        )
    return {
        "actorId": actor_id,
        "namespace": namespace,
        "records": records,
        "awsProfile": info["profile"],
        "awsRegion": info["region"],
    }


def _run_three_prompts(
    harness_id: str,
    channel_id: str,
    prompts: dict[str, str],
    aws_profile: str | None = None,
    aws_region: str | None = None,
) -> dict[str, Any]:
    run_id = f"run-three-{int(time.time())}-{uuid.uuid4().hex[:8]}"
    user1 = (prompts.get("user1") or "").strip()
    user2 = (prompts.get("user2") or "").strip()
    user3 = (prompts.get("user3") or "").strip()
    if not user1 or not user2 or not user3:
        raise ValueError("prompts.user1, prompts.user2, and prompts.user3 are required")
    r1 = _invoke(
        harness_id,
        channel_id,
        "user1",
        user1,
        aws_profile=aws_profile,
        aws_region=aws_region,
        run_id=run_id,
    )
    time.sleep(1)
    r2 = _invoke(
        harness_id,
        channel_id,
        "user2",
        user2,
        aws_profile=aws_profile,
        aws_region=aws_region,
        run_id=run_id,
    )
    time.sleep(1)
    r3 = _invoke(
        harness_id,
        channel_id,
        "user3",
        user3,
        aws_profile=aws_profile,
        aws_region=aws_region,
        run_id=run_id,
    )
    mem = _list_memory(harness_id, channel_id, aws_profile=aws_profile, aws_region=aws_region)
    return {"runId": run_id, "user1": r1, "user2": r2, "user3": r3, "memory": mem}


class Handler(BaseHTTPRequestHandler):
    def _serve_index(self) -> None:
        body = INDEX_FILE.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path == "/favicon.ico":
            self.send_response(HTTPStatus.NO_CONTENT)
            self.end_headers()
            return
        if parsed.path in ("/", "/index.html"):
            return self._serve_index()
        if parsed.path.startswith("/runs/"):
            rel = parsed.path.lstrip("/")
            target = (BASE_DIR / rel).resolve()
            if not str(target).startswith(str(RUNS_DIR.resolve())) or not target.exists() or not target.is_file():
                return _json_response(self, {"ok": False, "error": "run artifact not found"}, code=404)
            content = target.read_bytes()
            mime, _ = mimetypes.guess_type(str(target))
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", (mime or "application/octet-stream") + "; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)
            return
        if parsed.path == "/api/health":
            qs = parse_qs(parsed.query)
            aws_profile = qs.get("aws_profile", [DEFAULT_PROFILE])[0]
            aws_region = qs.get("aws_region", [DEFAULT_REGION])[0]
            identity = _aws_identity(aws_profile, aws_region) if EXPOSE_HEALTH_IDENTITY else {"authenticated": False, "note": "hidden"}
            return _json_response(
                self,
                {
                    "ok": True,
                    "region": aws_region,
                    "profile": aws_profile or "(default-chain)",
                    "defaultHarnessId": DEFAULT_HARNESS_ID,
                    "serverBuild": SERVER_BUILD,
                    "supportedExpectedFormats": SUPPORTED_EXPECTED_FORMATS,
                    "identity": identity,
                    "authConfig": {
                        "baseUrl": COGNITO_AUTH_BASE_URL,
                        "clientId": COGNITO_CLIENT_ID,
                        "redirectUri": COGNITO_REDIRECT_URI,
                        "scope": COGNITO_OAUTH_SCOPE,
                    },
                },
            )
        if parsed.path == "/api/invoke-result":
            qs = parse_qs(parsed.query)
            job_id = (qs.get("job_id", [""])[0] or "").strip()
            if not job_id:
                return _json_response(self, {"ok": False, "error": "job_id is required"}, code=400)
            job = _get_invoke_job(job_id)
            if not job:
                return _json_response(self, {"ok": False, "error": "job not found"}, code=404)
            status = job.get("status", "unknown")
            if status == "completed":
                return _json_response(self, {"ok": True, "jobId": job_id, "status": status, "result": job.get("result", {})})
            if status == "failed":
                return _json_response(self, {"ok": False, "jobId": job_id, "status": status, "error": job.get("error", "unknown error")}, code=400)
            return _json_response(
                self,
                {
                    "ok": True,
                    "jobId": job_id,
                    "status": status,
                    "createdAt": job.get("createdAt"),
                    "updatedAt": job.get("updatedAt"),
                },
            )
        if parsed.path == "/api/memory":
            qs = parse_qs(parsed.query)
            harness_id = qs.get("harness_id", [DEFAULT_HARNESS_ID])[0]
            channel_id = qs.get("channel_id", ["demo-room"])[0]
            aws_profile = qs.get("aws_profile", [DEFAULT_PROFILE])[0]
            aws_region = qs.get("aws_region", [DEFAULT_REGION])[0]
            try:
                data = _list_memory(
                    harness_id,
                    channel_id,
                    aws_profile=aws_profile,
                    aws_region=aws_region,
                )
                return _json_response(self, {"ok": True, **data})
            except Exception as e:  # noqa: BLE001
                return _json_response(self, {"ok": False, "error": str(e)}, code=400)
        return _json_response(self, {"ok": False, "error": "not found"}, code=404)

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        try:
            body = _read_json_body(self)
            if parsed.path == "/api/invoke":
                out = _invoke_from_payload(body)
                return _json_response(self, {"ok": True, **out})
            if parsed.path == "/api/invoke-async":
                job_id = _start_invoke_job(body)
                return _json_response(self, {"ok": True, "jobId": job_id, "status": "queued"}, code=202)
            if parsed.path == "/api/integrate-run":
                out = _integrate_run_outputs(
                    channel_id=body.get("channel_id", "demo-room"),
                    run_id=body.get("run_id", ""),
                    html_artifact_url=body.get("html_artifact_url"),
                    markdown_artifact_url=body.get("markdown_artifact_url"),
                    svg_artifact_url=body.get("svg_artifact_url"),
                    overwrite_source_artifacts=bool(body.get("overwrite_source_artifacts", False)),
                )
                return _json_response(self, out)
            if parsed.path == "/api/run-three":
                out = _run_three_prompts(
                    harness_id=body.get("harness_id", DEFAULT_HARNESS_ID),
                    channel_id=body.get("channel_id", "demo-room"),
                    prompts=body.get("prompts", {}),
                    aws_profile=body.get("aws_profile", DEFAULT_PROFILE),
                    aws_region=body.get("aws_region", DEFAULT_REGION),
                )
                return _json_response(self, {"ok": True, **out})
            return _json_response(self, {"ok": False, "error": "not found"}, code=404)
        except NoCredentialsError:
            return _json_response(
                self,
                {
                    "ok": False,
                    "error": (
                        "Unable to locate AWS credentials. Configure AWS credentials "
                        "(aws configure / aws sso login) or set AWS_PROFILE, then retry."
                    ),
                },
                code=400,
            )
        except ProfileNotFound as e:
            return _json_response(
                self,
                {
                    "ok": False,
                    "error": f"AWS profile not found: {e}",
                },
                code=400,
            )
        except Exception as e:  # noqa: BLE001
            return _json_response(self, {"ok": False, "error": str(e)}, code=400)


def main() -> None:
    port = int(os.environ.get("COLLAB_CHAT_PORT", "8787"))
    host = os.environ.get("COLLAB_CHAT_HOST", "127.0.0.1")
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"Collab chat UI running at http://{host}:{port}")
    print(f"Region: {DEFAULT_REGION}")
    print(f"Profile: {DEFAULT_PROFILE or '(default-chain)'}")
    print(f"Default harness: {DEFAULT_HARNESS_ID}")
    server.serve_forever()


if __name__ == "__main__":
    main()

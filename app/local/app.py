#!/usr/bin/env python3
from __future__ import annotations

import json
import mimetypes
import os
import random
import re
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
ACTOR_ID_PATTERN = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9-_/]*(?::[a-zA-Z0-9-_/]+)*[a-zA-Z0-9-_/]*$")
SESSION_ID_PATTERN = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9-_]*$")
DEFAULT_REGION = os.environ.get("AWS_DEFAULT_REGION", "eu-central-1")
DEFAULT_PROFILE = os.environ.get("AWS_PROFILE", "")
DEFAULT_HARNESS_ID = "Enterprise_CollabDemo_IAM_0504-da7fT3P6cu"
DEFAULT_MAX_TOKENS = int(os.environ.get("HARNESS_MAX_TOKENS", "32000"))
DEFAULT_ACTOR_TEMPLATE = os.environ.get("HARNESS_ACTOR_TEMPLATE", "channel-{channelId}")
DEFAULT_SESSION_TEMPLATE = os.environ.get("HARNESS_SESSION_TEMPLATE", "{userId}-{uuid}")
HARNESS_CACHE_TTL_SECONDS = int(os.environ.get("HARNESS_CACHE_TTL_SECONDS", "0"))
RUNS_DIR = BASE_DIR / "runs"

_HARNESS_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
AWS_CLIENT_CONFIG = Config(
    connect_timeout=10,
    read_timeout=600,
    retries={"max_attempts": 5, "mode": "standard"},
)
SUPPORTED_EXPECTED_FORMATS = ["auto", "html", "markdown", "svg", "svg_and_integrate", "text"]
SERVER_BUILD = "2026-05-05T12:40Z"
MAX_REQUEST_BYTES = int(os.environ.get("COLLAB_CHAT_MAX_REQUEST_BYTES", "2000000"))


class InvokeValidationError(RuntimeError):
    """Raised when invoke retries are exhausted without meeting expected output contract."""


def _json_response(handler: BaseHTTPRequestHandler, payload: dict[str, Any], code: int = 200) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    try:
        handler.send_response(code)
        handler.send_header("Content-Type", "application/json; charset=utf-8")
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)
    except (BrokenPipeError, ConnectionResetError, OSError):
        # Client disconnected before receiving the response.
        return


def _read_json_body(handler: BaseHTTPRequestHandler) -> dict[str, Any]:
    length = int(handler.headers.get("Content-Length", "0"))
    if length <= 0:
        return {}
    if length > MAX_REQUEST_BYTES:
        raise ValueError(f"request body too large ({length} bytes > {MAX_REQUEST_BYTES} bytes)")
    data = handler.rfile.read(length)
    return json.loads(data.decode("utf-8"))


def _validate_channel_id(channel_id: str) -> str:
    if not CHANNEL_ID_PATTERN.fullmatch(channel_id):
        raise ValueError("channel_id must match ^[a-zA-Z0-9_-]{1,64}$")
    return channel_id


def _validate_actor_id(actor_id: str) -> str:
    value = (actor_id or "").strip()
    if not value:
        raise ValueError("actor_id must not be empty")
    if len(value) > 255:
        raise ValueError("actor_id must be <= 255 characters")
    if not ACTOR_ID_PATTERN.fullmatch(value):
        raise ValueError("actor_id has invalid format")
    return value


def _validate_runtime_session_id(session_id: str) -> str:
    value = (session_id or "").strip()
    if not value:
        raise ValueError("runtime_session_id must not be empty")
    if len(value) > 100:
        raise ValueError("runtime_session_id must be <= 100 characters")
    if not SESSION_ID_PATTERN.fullmatch(value):
        raise ValueError("runtime_session_id has invalid format")
    return value


def _render_identity_template(template: str, values: dict[str, str], field_name: str) -> str:
    rendered = (template or "").strip()
    if not rendered:
        raise ValueError(f"{field_name} template is empty")
    for key, value in values.items():
        rendered = rendered.replace("{" + key + "}", value)
    leftovers = re.findall(r"\{[^{}]+\}", rendered)
    if leftovers:
        raise ValueError(
            f"{field_name} template has unsupported placeholders: {', '.join(leftovers)}. "
            "Supported: {channelId}, {userId}, {uuid}, {timestamp}"
        )
    return rendered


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
        decoded = json.loads(raw)
        if isinstance(decoded, dict):
            return decoded
        return {"decodedInput": decoded}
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
                elif lang in {"markdown", "md"} or material.startswith("#") or "\n## " in material or "\n- " in material:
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

    # Fallback: when the model adds a short preface before markdown, extract from first markdown-ish line.
    if "assistant-response-materialized.md" not in [a["name"] for a in artifacts]:
        lines = cleaned.splitlines()
        md_start = -1
        for i, line in enumerate(lines):
            s = line.lstrip()
            if re.match(r"^(#{1,6}\s+|[-*]\s+|\d+\.\s+)", s):
                md_start = i
                break
        if md_start >= 0:
            md_candidate = "\n".join(lines[md_start:]).strip()
            if md_candidate:
                try:
                    artifacts.append(
                        _write_artifact(
                            run_dir,
                            session_id,
                            user_id,
                            "assistant-response-materialized.md",
                            md_candidate,
                        )
                    )
                except Exception:  # noqa: BLE001
                    pass

    try:
        if lowered.startswith("<!doctype html") or (lowered.startswith("<html") and "</html>" in lowered):
            artifacts.append(_write_artifact(run_dir, session_id, user_id, "assistant-response-materialized.html", material))
        elif lowered.startswith("<svg") and "</svg>" in lowered:
            artifacts.append(_write_artifact(run_dir, session_id, user_id, "assistant-response-materialized.svg", material))
        elif material.startswith("#") or "\n# " in material or "\n## " in material or "\n- " in material:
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
    if stripped.startswith("#") or "\n## " in content or "\n- " in content:
        return f"materialized-{idx}.md"
    return f"materialized-{idx}.txt"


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
    memory_snapshot_cb: Any = None,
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
                if callable(memory_snapshot_cb):
                    memory_snapshot_cb(
                        "before_tool_execution",
                        {
                            "eventIdx": event_idx,
                            "messageIndex": current_message_idx,
                            "toolUseId": tool_id,
                            "toolName": tool_name,
                        },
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
                if callable(memory_snapshot_cb):
                    memory_snapshot_cb(
                        "after_tool_execution",
                        {
                            "eventIdx": event_idx,
                            "messageIndex": current_message_idx,
                            "toolUseId": current_tool_result,
                            "status": tr.get("status", "unknown"),
                        },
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
        parsed_input = tools[tool_id]["input"] if isinstance(tools[tool_id]["input"], dict) else {}
        tool_name = str(tools[tool_id].get("name", "")).strip().lower()

        # Materialize artifacts directly from file_operations "create" inputs.
        # Tool results for file_operations often only return a success string and no resource payload.
        if tool_name == "file_operations":
            cmd = str(parsed_input.get("command", "")).strip().lower()
            path = parsed_input.get("path", "")
            payload_text = parsed_input.get("file_text")
            if not isinstance(payload_text, str):
                payload_text = parsed_input.get("text")
            if not isinstance(payload_text, str):
                payload_text = parsed_input.get("content")
            if cmd == "create" and isinstance(path, str) and path and isinstance(payload_text, str) and payload_text:
                try:
                    artifacts.append(_write_artifact(run_dir, session_id, user_id, path, payload_text))
                except Exception:  # noqa: BLE001
                    pass

        ci_input = parsed_input.get("code_interpreter_input", {})
        if not isinstance(ci_input, dict):
            ci_input = {}
        action = ci_input.get("action", {})
        if not isinstance(action, dict):
            action = {}
        if action.get("type") == "writeFiles":
            content_items = action.get("content", [])
            if not isinstance(content_items, list):
                content_items = []
            for item in content_items:
                if not isinstance(item, dict):
                    continue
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
    ttl = max(0, HARNESS_CACHE_TTL_SECONDS)
    if ttl > 0:
        cached = _HARNESS_CACHE.get(cache_key)
        if cached:
            cached_at, cached_value = cached
            if (time.time() - cached_at) <= ttl:
                return cached_value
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
        "retrievalConfig": retrieval,
        "profile": normalized_profile or "(default-chain)",
        "region": normalized_region,
    }
    if ttl > 0:
        _HARNESS_CACHE[cache_key] = (time.time(), out)
    return out


def _normalize_namespace_path(path: str) -> str:
    cleaned = re.sub(r"/+", "/", (path or "").strip())
    if not cleaned.startswith("/"):
        cleaned = "/" + cleaned
    if cleaned != "/" and not cleaned.endswith("/"):
        cleaned += "/"
    return cleaned


def _namespace_prefix_from_template(template: str, actor_id: str, strategy_id: str = "") -> str:
    if not template:
        return "/"
    segments = []
    for segment in template.strip("/").split("/"):
        if not segment:
            continue
        if "{sessionId}" in segment:
            break
        value = segment.replace("{actorId}", actor_id)
        if "{memoryStrategyId}" in value:
            value = value.replace("{memoryStrategyId}", strategy_id or "")
        if "{" in value and "}" in value:
            value = ""
        if not value:
            continue
        segments.append(value)
    if not segments:
        return "/"
    return _normalize_namespace_path("/" + "/".join(segments))


def _memory_namespace_prefixes(info: dict[str, Any], actor_id: str) -> list[dict[str, str]]:
    retrieval_cfg = info.get("retrievalConfig") or {}
    resolved: list[dict[str, str]] = []
    seen: set[str] = set()
    for template, cfg in retrieval_cfg.items():
        strategy_id = (cfg or {}).get("strategyId", "")
        prefix = _namespace_prefix_from_template(template, actor_id, strategy_id=strategy_id)
        if prefix in seen:
            continue
        seen.add(prefix)
        resolved.append(
            {
                "template": template,
                "namespacePath": prefix,
                "strategyId": strategy_id,
            }
        )
    # Fallback compatibility for older harnesses that only use semantic namespace.
    semantic_prefix = _normalize_namespace_path(f"/semantic/{actor_id}/")
    if semantic_prefix not in seen:
        resolved.append(
            {
                "template": "/semantic/{actorId}/",
                "namespacePath": semantic_prefix,
                "strategyId": info.get("semanticStrategyId", ""),
            }
        )
    return resolved


def _list_memory_records_paginated(
    dp: Any,
    memory_id: str,
    namespace_path: str,
    max_results: int,
) -> list[dict[str, Any]]:
    per_call = max(1, min(100, max_results))
    out: list[dict[str, Any]] = []
    next_token: str | None = None
    while len(out) < max_results:
        req: dict[str, Any] = {
            "memoryId": memory_id,
            "namespacePath": namespace_path,
            "maxResults": per_call,
        }
        if next_token:
            req["nextToken"] = next_token
        resp = dp.list_memory_records(**req)
        out.extend(resp.get("memoryRecordSummaries", []))
        next_token = resp.get("nextToken")
        if not next_token:
            break
    return out[:max_results]


def _snapshot_memory_observability(
    dp: Any,
    memory_id: str,
    namespace_prefixes: list[dict[str, str]],
    sample_per_namespace: int = 20,
) -> dict[str, Any]:
    if not memory_id:
        return {"ok": False, "reason": "memory_not_attached"}
    sampled_total = 0
    by_namespace: list[dict[str, Any]] = []
    for ns in namespace_prefixes:
        ns_path = ns.get("namespacePath", "/")
        recs = _list_memory_records_paginated(
            dp=dp,
            memory_id=memory_id,
            namespace_path=ns_path,
            max_results=sample_per_namespace,
        )
        sampled_total += len(recs)
        by_namespace.append(
            {
                "template": ns.get("template", ""),
                "namespacePath": ns_path,
                "strategyId": ns.get("strategyId", ""),
                "sampledRecordsCount": len(recs),
                "sample": [
                    {
                        "memoryRecordId": rec.get("memoryRecordId"),
                        "createdAt": str(rec.get("createdAt", "")),
                        "strategyId": rec.get("memoryStrategyId", ""),
                        "textPreview": str((rec.get("content") or {}).get("text", ""))[:240],
                    }
                    for rec in recs[:5]
                ],
            }
        )
    return {
        "ok": True,
        "capturedAt": datetime.now(timezone.utc).isoformat(),
        "samplePerNamespace": sample_per_namespace,
        "sampledRecordsTotal": sampled_total,
        "namespaces": by_namespace,
    }


def _append_chat_record(
    dp: Any,
    memory_id: str,
    strategy_id: str,
    namespace: str,
    user_id: str,
    session_id: str,
    run_id: str,
    prompt: str,
    response: str,
) -> None:
    if not memory_id or not strategy_id:
        return
    text = (
        f"CHAT user={user_id} session={session_id} run={run_id} "
        f"prompt={prompt[:300]} response={response[:300]}"
    )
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


def _append_artifact_records(
    dp: Any,
    memory_id: str,
    strategy_id: str,
    namespace: str,
    user_id: str,
    session_id: str,
    run_id: str,
    artifacts: list[dict[str, Any]],
) -> None:
    if not memory_id or not strategy_id:
        return
    records: list[dict[str, Any]] = []
    for artifact in artifacts:
        name = artifact.get("name", "")
        path = artifact.get("path", "")
        url = artifact.get("url", "")
        if not name or not url:
            continue
        lower = str(name).lower()
        if lower.endswith(".html"):
            fmt = "html"
        elif lower.endswith(".md"):
            fmt = "markdown"
        elif lower.endswith(".svg"):
            fmt = "svg"
        else:
            continue
        text = (
            f"ARTIFACT user={user_id} session={session_id} run={run_id} "
            f"format={fmt} name={name} url={url} path={path}"
        )
        records.append(
            {
                "requestIdentifier": f"artifact-{uuid.uuid4().hex[:10]}",
                "namespaces": [namespace],
                "content": {"text": text},
                "timestamp": datetime.now(timezone.utc),
                "memoryStrategyId": strategy_id,
            }
        )
    if records:
        dp.batch_create_memory_records(memoryId=memory_id, records=records[:100])


def _is_transient_invoke_error(exc: Exception) -> bool:
    msg = str(exc or "").lower()
    transient_signals = [
        "serviceunavailableexception",
        "too many connections",
        "reached max retries",
        "throttl",
        "timeout",
        "temporar",
        "runtimeclienterror",
    ]
    return any(sig in msg for sig in transient_signals)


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
    actor_id_override: str | None = None,
    actor_template: str | None = None,
    session_template: str | None = None,
    expected_format: str | None = None,
    max_attempts: int = 1,
    max_tokens: int | None = None,
) -> dict[str, Any]:
    channel = _validate_channel_id(channel_id)
    if not prompt.strip():
        raise ValueError("prompt is required")
    info = _resolve_harness(harness_id, aws_profile, aws_region)
    identity_values = {
        "channelId": channel,
        "userId": user_id,
        "uuid": uuid.uuid4().hex,
        "timestamp": str(int(time.time())),
    }
    resolved_actor_template = (actor_template or DEFAULT_ACTOR_TEMPLATE).strip()
    resolved_session_template = (session_template or DEFAULT_SESSION_TEMPLATE).strip()
    if actor_id_override:
        actor_id = _validate_actor_id(actor_id_override)
    else:
        actor_id = _validate_actor_id(_render_identity_template(resolved_actor_template, identity_values, "actor"))
    if runtime_session_id:
        session_id = _validate_runtime_session_id(runtime_session_id)
    else:
        session_id = _validate_runtime_session_id(
            _render_identity_template(resolved_session_template, identity_values, "session")
        )
    effective_run_id = run_id or f"run-{int(time.time())}-{uuid.uuid4().hex[:8]}"
    run_dir = _ensure_run_dir(channel, effective_run_id)
    invoke_started_at = datetime.now(timezone.utc)

    dp = _dp_client(aws_profile, aws_region)
    normalized_expected = (expected_format or "auto").strip().lower()
    allowed_expected = set(SUPPORTED_EXPECTED_FORMATS)
    if normalized_expected not in allowed_expected:
        raise ValueError(f"expected_format must be one of {sorted(allowed_expected)}")
    attempts = max(1, min(int(max_attempts), 3))
    effective_max_tokens = max(1000, min(int(max_tokens or DEFAULT_MAX_TOKENS), 200000))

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
            required = {"svg", "html", "markdown"}
            missing = sorted(required - formats)
            if missing:
                return (
                    False,
                    f"svg_and_integrate requires {sorted(required)}; missing={missing}; found={sorted(formats)}",
                )
            return (True, f"svg_and_integrate satisfied with formats={sorted(formats)}")
        if expected in {"html", "markdown", "svg"}:
            if expected in formats:
                return (True, f"found artifact format={expected}")
            return (False, f"missing artifact format={expected}; found={sorted(formats)}")
        if expected == "text":
            return (bool(text_value.strip()), "text requires non-empty response")
        return (False, "unknown expected format")

    attempt_summaries: list[dict[str, Any]] = []
    last_parsed: dict[str, Any] | None = None
    last_text = ""
    merged_artifacts: list[dict[str, Any]] = []
    trace_path: Path | None = None
    final_valid = False
    validation_reason = ""
    current_prompt = prompt
    namespace_prefixes = _memory_namespace_prefixes(info, actor_id)
    attempt_memory_observability: list[dict[str, Any]] = []

    for attempt in range(1, attempts + 1):
        memory_observability_events: list[dict[str, Any]] = []

        def _capture_memory(stage: str, metadata: dict[str, Any] | None = None) -> None:
            try:
                snapshot = _snapshot_memory_observability(
                    dp=dp,
                    memory_id=info["memoryId"],
                    namespace_prefixes=namespace_prefixes,
                    sample_per_namespace=20,
                )
            except Exception as exc:  # noqa: BLE001
                # Observability is best-effort and must never fail invoke.
                snapshot = {
                    "ok": False,
                    "memoryId": info["memoryId"],
                    "namespacePrefixes": namespace_prefixes,
                    "recordsByNamespace": [],
                    "records": [],
                    "error": f"{type(exc).__name__}: {exc}",
                }
            memory_observability_events.append(
                {
                    "stage": stage,
                    "attempt": attempt,
                    "metadata": metadata or {},
                    "snapshot": snapshot,
                }
            )

        _capture_memory("before_invoke_attempt", {"attempt": attempt})
        response = None
        transport_error: Exception | None = None
        transport_retries = 4
        for transport_try in range(1, transport_retries + 1):
            try:
                response = dp.invoke_harness(
                    harnessArn=info["harnessArn"],
                    runtimeSessionId=session_id,
                    actorId=actor_id,
                    timeoutSeconds=timeout_seconds,
                    maxIterations=30,
                    maxTokens=effective_max_tokens,
                    messages=[{"role": "user", "content": [{"text": current_prompt}]}],
                )
                transport_error = None
                break
            except Exception as exc:  # noqa: BLE001
                transport_error = exc
                if transport_try >= transport_retries or not _is_transient_invoke_error(exc):
                    break
                wait_s = min(12.0, (1.5 ** (transport_try - 1)) + random.uniform(0.2, 0.9))
                time.sleep(wait_s)
        if transport_error is not None:
            raise RuntimeError(
                f"invoke_harness failed after transport retries ({transport_retries}): {transport_error}"
            ) from transport_error
        if response is None:
            raise RuntimeError("invoke_harness failed: empty response")
        parsed = _parse_stream(
            response,
            run_dir=run_dir,
            session_id=session_id,
            user_id=user_id,
            memory_snapshot_cb=_capture_memory,
        )
        _capture_memory("after_invoke_attempt", {"attempt": attempt})
        text = parsed["finalText"]
        attempt_memory_observability.append({"attempt": attempt, "events": memory_observability_events})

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
                    "memoryObservability": memory_observability_events,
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

        valid, reason = _is_valid_for_expected(text, attempt_artifacts, normalized_expected)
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
            retry_directive = (
                "Return ONLY the final deliverable in valid svg_and_integrate format, "
                "and use tools to create both integrated HTML and integrated Markdown artifacts in this same invoke."
                if normalized_expected == "svg_and_integrate"
                else f"Return ONLY the final deliverable in valid {normalized_expected} format."
            )
            current_prompt = (
                f"Original request:\n{prompt}\n\n"
                f"Your last output failed validation for required format '{normalized_expected}' ({reason}). "
                f"{retry_directive} "
                "No explanation, no preface, no extra text."
            )

    invoke_finished_at = datetime.now(timezone.utc)
    parsed = last_parsed or {"toolCalls": [], "usageSnapshots": [], "trace": []}
    text = last_text

    namespace = f"/semantic/{actor_id}/"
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
                "memoryObservability": attempt_memory_observability,
                "finalText": text,
                "validation": {"valid": final_valid, "reason": validation_reason},
            },
            ensure_ascii=False,
            indent=2,
            default=str,
        ),
        encoding="utf-8",
    )

    if not final_valid:
        raise InvokeValidationError(
            "invoke validation failed after max_attempts="
            f"{attempts} expected_format={normalized_expected} reason={validation_reason} "
            f"trace={trace_path.relative_to(BASE_DIR).as_posix()}"
        )

    _append_chat_record(
        dp=dp,
        memory_id=info["memoryId"],
        strategy_id=info["semanticStrategyId"],
        namespace=namespace,
        user_id=user_id,
        session_id=session_id,
        run_id=effective_run_id,
        prompt=prompt,
        response=text,
    )
    _append_artifact_records(
        dp=dp,
        memory_id=info["memoryId"],
        strategy_id=info["semanticStrategyId"],
        namespace=namespace,
        user_id=user_id,
        session_id=session_id,
        run_id=effective_run_id,
        artifacts=merged_artifacts,
    )

    return {
        "harnessId": info["harnessId"],
        "harnessName": info["harnessName"],
        "harnessArn": info["harnessArn"],
        "userId": user_id,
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
        "memoryObservability": attempt_memory_observability,
        "expectedFormat": normalized_expected,
        "maxTokens": effective_max_tokens,
        "actorTemplate": resolved_actor_template,
        "sessionTemplate": resolved_session_template,
        "attempts": attempt_summaries,
        "validation": {"valid": final_valid, "reason": validation_reason},
        "traceFile": {
            "path": str(trace_path),
            "url": f"/{trace_path.relative_to(BASE_DIR).as_posix()}",
        },
        "awsProfile": info["profile"],
        "awsRegion": info["region"],
    }


def _list_memory(
    harness_id: str,
    channel_id: str,
    max_results: int = 30,
    aws_profile: str | None = None,
    aws_region: str | None = None,
    actor_id_override: str | None = None,
) -> dict[str, Any]:
    channel = _validate_channel_id(channel_id)
    info = _resolve_harness(harness_id, aws_profile, aws_region)
    actor_id = _validate_actor_id(actor_id_override) if actor_id_override else f"channel-{channel}"
    max_results = max(1, min(int(max_results), 500))
    namespace = f"/semantic/{actor_id}/"
    if not info["memoryId"]:
        return {
            "actorId": actor_id,
            "namespace": namespace,
            "namespacePrefixes": [],
            "records": [],
            "recordsByNamespace": [],
            "awsProfile": info["profile"],
            "awsRegion": info["region"],
        }
    dp = _dp_client(aws_profile, aws_region)
    namespace_prefixes = _memory_namespace_prefixes(info, actor_id)
    all_records: list[dict[str, Any]] = []
    records_by_namespace: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for entry in namespace_prefixes:
        ns_path = entry["namespacePath"]
        raw_records = _list_memory_records_paginated(
            dp=dp,
            memory_id=info["memoryId"],
            namespace_path=ns_path,
            max_results=max_results,
        )
        scoped_records: list[dict[str, Any]] = []
        for rec in raw_records:
            item = {
                "memoryRecordId": rec.get("memoryRecordId"),
                "text": (rec.get("content") or {}).get("text", ""),
                "createdAt": str(rec.get("createdAt", "")),
                "strategy": rec.get("memoryStrategyId"),
                "score": rec.get("score"),
                "namespaces": rec.get("namespaces") or [],
                "namespaceMatchedBy": ns_path,
            }
            scoped_records.append(item)
            rid = item["memoryRecordId"] or f"{item['strategy']}|{item['createdAt']}|{item['text']}"
            if rid in seen_ids:
                continue
            seen_ids.add(rid)
            all_records.append(item)
        records_by_namespace.append(
            {
                "template": entry["template"],
                "namespacePath": ns_path,
                "strategyId": entry["strategyId"],
                "recordsCount": len(scoped_records),
                "records": scoped_records,
            }
        )

    all_records.sort(key=lambda r: str(r.get("createdAt", "")), reverse=True)
    return {
        "actorId": actor_id,
        "namespace": namespace,
        "namespacePrefixes": namespace_prefixes,
        "records": all_records[:max_results],
        "recordsByNamespace": records_by_namespace,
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
            identity = _aws_identity(aws_profile, aws_region)
            return _json_response(
                self,
                {
                    "ok": True,
                    "region": aws_region,
                    "profile": aws_profile or "(default-chain)",
                    "defaultHarnessId": DEFAULT_HARNESS_ID,
                    "serverBuild": SERVER_BUILD,
                    "supportedExpectedFormats": SUPPORTED_EXPECTED_FORMATS,
                    "defaultMaxTokens": DEFAULT_MAX_TOKENS,
                    "identityTemplates": {
                        "scope": "app_level_identity_templates",
                        "defaultActorTemplate": DEFAULT_ACTOR_TEMPLATE,
                        "defaultSessionTemplate": DEFAULT_SESSION_TEMPLATE,
                        "supportedPlaceholders": ["{channelId}", "{userId}", "{uuid}", "{timestamp}"],
                        "note": "These placeholders are resolved by this UI server before invoke_harness.",
                    },
                    "harnessMemoryNamespaceTemplates": {
                        "scope": "aws_harness_retrieval_config_templates",
                        "supportedPlaceholders": ["{actorId}", "{sessionId}", "{memoryStrategyId}"],
                        "note": "These placeholders are native to AgentCore Memory strategy namespace templates.",
                    },
                    "identity": identity,
                },
            )
        if parsed.path == "/api/memory":
            qs = parse_qs(parsed.query)
            harness_id = qs.get("harness_id", [DEFAULT_HARNESS_ID])[0]
            channel_id = qs.get("channel_id", ["demo-room"])[0]
            actor_id = qs.get("actor_id", [""])[0].strip() or None
            aws_profile = qs.get("aws_profile", [DEFAULT_PROFILE])[0]
            aws_region = qs.get("aws_region", [DEFAULT_REGION])[0]
            try:
                max_results = int(qs.get("max_results", ["30"])[0])
                data = _list_memory(
                    harness_id,
                    channel_id,
                    max_results=max_results,
                    aws_profile=aws_profile,
                    aws_region=aws_region,
                    actor_id_override=actor_id,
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
                out = _invoke(
                    harness_id=body.get("harness_id", DEFAULT_HARNESS_ID),
                    channel_id=body.get("channel_id", "demo-room"),
                    user_id=body.get("user_id", "user1"),
                    prompt=body.get("prompt", ""),
                    timeout_seconds=int(body.get("timeout_seconds", 40)),
                    aws_profile=body.get("aws_profile", DEFAULT_PROFILE),
                    aws_region=body.get("aws_region", DEFAULT_REGION),
                    runtime_session_id=body.get("runtime_session_id"),
                    actor_id_override=body.get("actor_id"),
                    actor_template=body.get("actor_template"),
                    session_template=body.get("session_template"),
                    run_id=body.get("run_id"),
                    expected_format=body.get("expected_format", "auto"),
                    max_attempts=int(body.get("max_attempts", 1)),
                    max_tokens=body.get("max_tokens"),
                )
                return _json_response(self, {"ok": True, **out})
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
        except InvokeValidationError as e:
            return _json_response(self, {"ok": False, "error": str(e)}, code=422)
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

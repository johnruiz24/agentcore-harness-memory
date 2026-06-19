#!/usr/bin/env python3
"""
Collaborative Multi-User Workflow over Bedrock AgentCore Harness.

This script demonstrates collaborative work between multiple users sharing one
communication channel, backed by one shared harness memory scope.

Flow:
1) User 1 asks for a website (HTML)
2) User 2 asks for a slide deck (Markdown)
3) User 3 asks for an image and cross-artifact integration
4) The orchestrator writes/reads shared memory records and applies integration

Notes:
- Collaboration is controlled by actorId + namespace design.
- sessionId stays per user request for isolation.
- Memory APIs provide deterministic proof of shared context.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import xml.etree.ElementTree as ET
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Make project helpers importable
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from shared.client import get_agentcore_client, get_agentcore_control_client


DEFAULT_HARNESS_ID = "Enterprise_ResearchOps_IAM-qdm88SEkO2"
DEFAULT_TOPIC_SITE = "Nordic Eco Tourism"
DEFAULT_TOPIC_DECK = "Autonomous AI Governance"
DEFAULT_IMAGE_BRIEF = "hero image with aurora sky and modern travel UI"
CHANNEL_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")


@dataclass
class HarnessContext:
    harness_id: str
    harness_name: str
    harness_arn: str
    memory_id: str
    semantic_strategy_id: str


def _extract_text(stream_response: dict[str, Any]) -> str:
    chunks: list[str] = []
    for event in stream_response.get("stream", []):
        if "contentBlockDelta" in event:
            delta = event["contentBlockDelta"].get("delta", {})
            if "text" in delta:
                chunks.append(delta["text"])
    return "".join(chunks).strip()


def _strip_fence(text: str) -> str:
    stripped = text.strip()
    match = re.search(r"```(?:html|markdown|md|svg)?\n([\s\S]*?)\n```", stripped, re.IGNORECASE)
    if match:
        return match.group(1).strip()
    return stripped


def _validate_channel_id(channel_id: str) -> str:
    if not CHANNEL_ID_PATTERN.fullmatch(channel_id):
        raise ValueError(
            "Invalid --channel-id. Allowed pattern: ^[a-zA-Z0-9_-]{1,64}$ "
            "(letters, numbers, underscore, hyphen)."
        )
    return channel_id


def _is_valid_html(doc: str) -> bool:
    lowered = doc.lower()
    return "<html" in lowered and "</html>" in lowered and "<body" in lowered and "</body>" in lowered


def _is_valid_markdown_slides(doc: str) -> bool:
    headings = re.findall(r"^#{1,3}\s+\S+", doc, flags=re.MULTILINE)
    separators = doc.count("\n---\n")
    return len(headings) >= 3 and separators >= 1


def _is_valid_svg(doc: str) -> bool:
    lowered = doc.lower()
    if "<svg" not in lowered or "</svg>" not in lowered:
        return False
    try:
        ET.fromstring(doc)
        return True
    except ET.ParseError:
        return False


def _fallback_site_html(topic: str, image_file: str = "hero.svg") -> str:
    return f"""<!doctype html>
<html lang=\"en\">
<head>
  <meta charset=\"utf-8\" />
  <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\" />
  <title>{topic}</title>
  <style>
    :root {{ --bg:#0b1220; --fg:#e6edf7; --accent:#66d9ef; --card:#121b2d; }}
    body {{ margin:0; font-family: ui-sans-serif, system-ui; background:linear-gradient(180deg,#0b1220,#101a2e); color:var(--fg); }}
    .wrap {{ max-width:960px; margin:0 auto; padding:32px 20px 64px; }}
    .hero {{ display:grid; grid-template-columns:1.1fr .9fr; gap:20px; align-items:center; }}
    .card {{ background:var(--card); border:1px solid #1e2a44; border-radius:16px; padding:20px; }}
    h1 {{ margin:0 0 10px; font-size:2rem; }}
    .muted {{ color:#a6b4d1; line-height:1.6; }}
    img {{ width:100%; border-radius:14px; border:1px solid #2b3b5e; }}
    @media (max-width: 860px) {{ .hero {{ grid-template-columns:1fr; }} }}
  </style>
</head>
<body>
  <div class=\"wrap\">
    <section class=\"hero\">
      <article class=\"card\">
        <h1>{topic}</h1>
        <p class=\"muted\">Explore low-impact routes, local stays, and community-led experiences with clear practical planning.</p>
      </article>
      <article class=\"card\">
        <img src=\"{image_file}\" alt=\"Aurora-themed travel hero illustration\" />
      </article>
    </section>
  </div>
</body>
</html>
"""


def _fallback_slide_markdown(topic: str, image_file: str = "hero.svg") -> str:
    return f"""# {topic}

## Why this matters
- Sustainable travel demand is accelerating
- Travelers want measurable impact and transparency

---

## Execution model
- Curated low-impact itineraries
- Local partnerships and verified eco-stays
- Metrics-driven traveler feedback loops

---

## Visual concept
![Hero image]({image_file})

---

## Next actions
- Publish pilot destination package
- Measure engagement and conversion
- Iterate with user feedback
"""


def _fallback_svg(brief: str) -> str:
    safe = brief.replace("<", "").replace(">", "")
    return f"""<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"1400\" height=\"800\" viewBox=\"0 0 1400 800\">
  <defs>
    <linearGradient id=\"bg\" x1=\"0\" y1=\"0\" x2=\"1\" y2=\"1\">
      <stop offset=\"0%\" stop-color=\"#0b1020\" />
      <stop offset=\"100%\" stop-color=\"#152a4a\" />
    </linearGradient>
    <linearGradient id=\"aurora\" x1=\"0\" y1=\"0\" x2=\"1\" y2=\"0\">
      <stop offset=\"0%\" stop-color=\"#66d9ef\" stop-opacity=\"0.8\"/>
      <stop offset=\"50%\" stop-color=\"#88ffcc\" stop-opacity=\"0.5\"/>
      <stop offset=\"100%\" stop-color=\"#b18cff\" stop-opacity=\"0.75\"/>
    </linearGradient>
  </defs>
  <rect width=\"1400\" height=\"800\" fill=\"url(#bg)\" />
  <path d=\"M0,420 C220,280 360,520 590,390 C820,260 980,500 1400,330 L1400,560 L0,560 Z\" fill=\"url(#aurora)\" />
  <rect x=\"920\" y=\"110\" width=\"360\" height=\"560\" rx=\"28\" fill=\"#10182b\" stroke=\"#2b3b5e\"/>
  <rect x=\"960\" y=\"170\" width=\"280\" height=\"28\" rx=\"8\" fill=\"#1f2a44\"/>
  <rect x=\"960\" y=\"220\" width=\"240\" height=\"18\" rx=\"8\" fill=\"#26365a\"/>
  <rect x=\"960\" y=\"252\" width=\"210\" height=\"18\" rx=\"8\" fill=\"#26365a\"/>
  <text x=\"120\" y=\"700\" fill=\"#d9e6ff\" font-family=\"system-ui\" font-size=\"30\">{safe}</text>
</svg>
"""


def _invoke_task(
    dp_client: Any,
    harness_arn: str,
    actor_id: str,
    session_id: str,
    prompt: str,
    timeout_seconds: int,
) -> str:
    resp = dp_client.invoke_harness(
        harnessArn=harness_arn,
        runtimeSessionId=session_id,
        actorId=actor_id,
        timeoutSeconds=timeout_seconds,
        maxIterations=6,
        maxTokens=2500,
        messages=[{"role": "user", "content": [{"text": prompt}]}],
    )
    return _extract_text(resp)


def _resolve_harness_context(cp_client: Any, harness_id: str) -> HarnessContext:
    harness = cp_client.get_harness(harnessId=harness_id)["harness"]
    memory_cfg = harness.get("memory", {}).get("agentCoreMemoryConfiguration", {})
    memory_arn = memory_cfg.get("arn")
    if not memory_arn:
        raise RuntimeError(f"Harness {harness_id} has no attached memory configuration.")

    retrieval = memory_cfg.get("retrievalConfig", {})
    semantic_cfg = retrieval.get("/semantic/{actorId}/")
    if not semantic_cfg or not semantic_cfg.get("strategyId"):
        raise RuntimeError("Could not resolve semantic strategyId from retrievalConfig.")

    memory_id = memory_arn.split("/")[-1]
    return HarnessContext(
        harness_id=harness["harnessId"],
        harness_name=harness["harnessName"],
        harness_arn=harness["arn"],
        memory_id=memory_id,
        semantic_strategy_id=semantic_cfg["strategyId"],
    )


def _append_memory_records(
    dp_client: Any,
    memory_id: str,
    strategy_id: str,
    namespace: str,
    records: list[str],
) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    payload = []
    for text in records:
        payload.append(
            {
                "requestIdentifier": f"rec-{uuid.uuid4().hex[:12]}",
                "namespaces": [namespace],
                "content": {"text": text},
                "timestamp": now,
                "memoryStrategyId": strategy_id,
            }
        )

    response = dp_client.batch_create_memory_records(memoryId=memory_id, records=payload)
    failed = response.get("failedRecords", [])
    succeeded = response.get("successfulRecords", [])
    if failed:
        raise RuntimeError(f"Memory record write failed: {failed}")
    if len(succeeded) != len(records):
        raise RuntimeError(
            f"Memory record write incomplete: expected {len(records)} success, got {len(succeeded)}"
        )
    return response


def _retrieve_shared(
    dp_client: Any,
    memory_id: str,
    strategy_id: str,
    namespace: str,
    query: str,
    top_k: int = 10,
) -> list[dict[str, Any]]:
    resp = dp_client.retrieve_memory_records(
        memoryId=memory_id,
        namespacePath=namespace,
        searchCriteria={
            "searchQuery": query,
            "topK": top_k,
            "memoryStrategyId": strategy_id,
        },
    )
    return resp.get("memoryRecordSummaries", [])


def _list_namespace_records(
    dp_client: Any,
    memory_id: str,
    namespace: str,
    max_pages: int = 10,
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    next_token: str | None = None
    pages = 0
    while pages < max_pages:
        req: dict[str, Any] = {
            "memoryId": memory_id,
            "namespacePath": namespace,
            "maxResults": 100,
        }
        if next_token:
            req["nextToken"] = next_token
        resp = dp_client.list_memory_records(**req)
        records.extend(resp.get("memoryRecordSummaries", []))
        next_token = resp.get("nextToken")
        if not next_token:
            break
        pages += 1
    return records


def _wait_for_required_markers(
    dp_client: Any,
    memory_id: str,
    namespace: str,
    required_markers: list[str],
    attempts: int = 15,
    sleep_seconds: int = 2,
) -> tuple[list[dict[str, Any]], list[str]]:
    last_records: list[dict[str, Any]] = []
    missing = required_markers[:]
    for _ in range(attempts):
        last_records = _list_namespace_records(dp_client=dp_client, memory_id=memory_id, namespace=namespace)
        texts = [(r.get("content") or {}).get("text", "") for r in last_records]
        missing = [m for m in required_markers if not any(m in t for t in texts)]
        if not missing:
            return last_records, missing
        time.sleep(sleep_seconds)
    return last_records, missing


def _retrieve_shared_with_retry(
    dp_client: Any,
    memory_id: str,
    strategy_id: str,
    namespace: str,
    query: str,
    top_k: int = 10,
    attempts: int = 5,
    sleep_seconds: int = 2,
) -> list[dict[str, Any]]:
    last: list[dict[str, Any]] = []
    for _ in range(attempts):
        last = _retrieve_shared(
            dp_client=dp_client,
            memory_id=memory_id,
            strategy_id=strategy_id,
            namespace=namespace,
            query=query,
            top_k=top_k,
        )
        if last:
            return last
        time.sleep(sleep_seconds)
    return last


def _integrate_into_site(site_html: str, image_name: str) -> str:
    if image_name in site_html:
        return site_html
    block = (
        "\n<section class=\"card\" style=\"margin-top:20px\">\n"
        "  <h2>Shared Visual Asset</h2>\n"
        f"  <img src=\"{image_name}\" alt=\"Collaborative generated hero image\" style=\"max-width:100%;border-radius:12px\"/>\n"
        "</section>\n"
    )
    if "</body>" in site_html:
        head, tail = site_html.rsplit("</body>", 1)
        return head + block + "</body>" + tail
    return site_html + block


def _integrate_into_deck(deck_md: str, image_name: str) -> str:
    if image_name in deck_md:
        return deck_md
    return (
        deck_md.strip()
        + "\n\n---\n\n## Shared Image from User 3\n"
        + f"![Collaborative image]({image_name})\n"
        + "\n- This visual is shared with the website artifact from User 1.\n"
    )


def run(args: argparse.Namespace) -> dict[str, Any]:
    artifact_dir = Path(args.artifact_dir)
    artifact_dir.mkdir(parents=True, exist_ok=True)

    cp = get_agentcore_control_client()
    dp = get_agentcore_client()

    ctx = _resolve_harness_context(cp, args.harness_id)

    channel_id = _validate_channel_id(args.channel_id)
    shared_actor = f"channel-{channel_id}"
    shared_ns = f"/semantic/{shared_actor}/"

    user1_session = f"u1-{uuid.uuid4().hex}"
    user2_session = f"u2-{uuid.uuid4().hex}"
    user3_session = f"u3-{uuid.uuid4().hex}"

    site_prompt = (
        "You are USER_1 in a collaborative workspace. "
        f"Create a complete single-file HTML landing page about '{args.site_topic}'. "
        "Output ONLY valid HTML, no markdown fences, no extra commentary."
    )
    deck_prompt = (
        "You are USER_2 in a collaborative workspace. "
        f"Create a markdown slide deck about '{args.deck_topic}'. "
        "Output ONLY markdown content, no markdown fences, no extra commentary."
    )

    site_response = _invoke_task(dp, ctx.harness_arn, shared_actor, user1_session, site_prompt, args.timeout_seconds)
    site_html = _strip_fence(site_response)
    if not _is_valid_html(site_html):
        site_html = _fallback_site_html(args.site_topic)

    deck_response = _invoke_task(dp, ctx.harness_arn, shared_actor, user2_session, deck_prompt, args.timeout_seconds)
    deck_md = _strip_fence(deck_response)
    if not _is_valid_markdown_slides(deck_md):
        deck_md = _fallback_slide_markdown(args.deck_topic)

    site_path = artifact_dir / "site.html"
    deck_path = artifact_dir / "deck.md"
    image_path = artifact_dir / "hero.svg"
    site_path.write_text(site_html, encoding="utf-8")
    deck_path.write_text(deck_md, encoding="utf-8")

    write_user12 = _append_memory_records(
        dp_client=dp,
        memory_id=ctx.memory_id,
        strategy_id=ctx.semantic_strategy_id,
        namespace=shared_ns,
        records=[
            f"USER1_OUTPUT path={site_path.name} topic={args.site_topic}",
            f"USER2_OUTPUT path={deck_path.name} topic={args.deck_topic}",
        ],
    )

    memory_hits = _retrieve_shared_with_retry(
        dp_client=dp,
        memory_id=ctx.memory_id,
        strategy_id=ctx.semantic_strategy_id,
        namespace=shared_ns,
        query="site html slide deck integration image",
        top_k=10,
        attempts=6,
        sleep_seconds=2,
    )
    memory_snippets = [
        (m.get("content") or {}).get("text", "")
        for m in memory_hits
        if (m.get("content") or {}).get("text")
    ]

    user3_prompt = (
        "You are USER_3 in a collaborative workspace. "
        "You must generate a hero SVG image that can be shared by both a website and a slide deck. "
        f"Image brief: {args.image_brief}. "
        "Context from shared memory: "
        + " | ".join(memory_snippets[:5])
        + "\nOutput ONLY SVG markup, no markdown fences, no commentary."
    )

    image_response = _invoke_task(dp, ctx.harness_arn, shared_actor, user3_session, user3_prompt, args.timeout_seconds)
    hero_svg = _strip_fence(image_response)
    if not _is_valid_svg(hero_svg):
        hero_svg = _fallback_svg(args.image_brief)
    image_path.write_text(hero_svg, encoding="utf-8")

    # Integrate USER_3 image into USER_1 and USER_2 artifacts
    integrated_site = _integrate_into_site(site_path.read_text(encoding="utf-8"), image_path.name)
    integrated_deck = _integrate_into_deck(deck_path.read_text(encoding="utf-8"), image_path.name)
    site_path.write_text(integrated_site, encoding="utf-8")
    deck_path.write_text(integrated_deck, encoding="utf-8")

    write_user3 = _append_memory_records(
        dp_client=dp,
        memory_id=ctx.memory_id,
        strategy_id=ctx.semantic_strategy_id,
        namespace=shared_ns,
        records=[
            f"USER3_OUTPUT path={image_path.name} brief={args.image_brief}",
            f"INTEGRATION_DONE site={site_path.name} deck={deck_path.name} image={image_path.name}",
        ],
    )

    verification_hits = _retrieve_shared_with_retry(
        dp_client=dp,
        memory_id=ctx.memory_id,
        strategy_id=ctx.semantic_strategy_id,
        namespace=shared_ns,
        query="USER1_OUTPUT USER2_OUTPUT USER3_OUTPUT INTEGRATION_DONE",
        top_k=12,
        attempts=6,
        sleep_seconds=2,
    )
    required_markers = ["USER1_OUTPUT", "USER2_OUTPUT", "USER3_OUTPUT", "INTEGRATION_DONE"]
    namespace_records, missing_markers = _wait_for_required_markers(
        dp_client=dp,
        memory_id=ctx.memory_id,
        namespace=shared_ns,
        required_markers=required_markers,
        attempts=20,
        sleep_seconds=2,
    )
    if missing_markers:
        raise RuntimeError(
            "Collaboration proof incomplete in shared memory namespace. "
            f"Missing markers: {missing_markers}"
        )

    report = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "harness": {
            "id": ctx.harness_id,
            "name": ctx.harness_name,
            "arn": ctx.harness_arn,
        },
        "collaboration": {
            "channel_actor": shared_actor,
            "shared_namespace": shared_ns,
            "sessions": {
                "user1": user1_session,
                "user2": user2_session,
                "user3": user3_session,
            },
        },
        "memory": {
            "memoryId": ctx.memory_id,
            "semanticStrategyId": ctx.semantic_strategy_id,
            "write_user12": write_user12,
            "write_user3": write_user3,
            "retrieval_before_user3": [
                {
                    "memoryRecordId": x.get("memoryRecordId"),
                    "score": x.get("score"),
                    "text": (x.get("content") or {}).get("text"),
                    "namespaces": x.get("namespaces"),
                }
                for x in memory_hits
            ],
            "retrieval_final": [
                {
                    "memoryRecordId": x.get("memoryRecordId"),
                    "score": x.get("score"),
                    "text": (x.get("content") or {}).get("text"),
                    "namespaces": x.get("namespaces"),
                }
                for x in verification_hits
            ],
            "namespace_records_count": len(namespace_records),
            "missing_markers": missing_markers,
        },
        "artifacts": {
            "site": str(site_path),
            "deck": str(deck_path),
            "image": str(image_path),
        },
        "raw_model_outputs": {
            "user1": site_response[:1600],
            "user2": deck_response[:1600],
            "user3": image_response[:1600],
        },
    }

    report_path = artifact_dir / "run_report.json"
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Collaborative multi-user workflow using Bedrock AgentCore Harness + shared memory",
    )
    parser.add_argument("--harness-id", default=DEFAULT_HARNESS_ID, help="Harness ID to invoke")
    parser.add_argument("--channel-id", default="demo-room", help="Logical shared channel identifier")
    parser.add_argument("--site-topic", default=DEFAULT_TOPIC_SITE, help="Topic for user1 website")
    parser.add_argument("--deck-topic", default=DEFAULT_TOPIC_DECK, help="Topic for user2 deck")
    parser.add_argument("--image-brief", default=DEFAULT_IMAGE_BRIEF, help="Brief for user3 image")
    parser.add_argument(
        "--artifact-dir",
        default="02-use-cases/04-collaborative-multi-user/artifacts",
        help="Directory where generated artifacts/report are saved",
    )
    parser.add_argument("--timeout-seconds", type=int, default=45, help="Invoke timeout per user task")
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    report = run(args)

    print("\n=== Collaborative Run Complete ===")
    print(f"Harness: {report['harness']['name']} ({report['harness']['id']})")
    print(f"Shared actor: {report['collaboration']['channel_actor']}")
    print(f"Shared namespace: {report['collaboration']['shared_namespace']}")
    print("Artifacts:")
    print(f"  - site : {report['artifacts']['site']}")
    print(f"  - deck : {report['artifacts']['deck']}")
    print(f"  - image: {report['artifacts']['image']}")
    print("Report:")
    print(f"  - {Path(report['artifacts']['site']).parent / 'run_report.json'}")


if __name__ == "__main__":
    main()

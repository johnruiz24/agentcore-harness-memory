# Examples

This repository contains two runnable collaboration examples plus one registry lane.

## Example 1: Local Collaboration UI

Path:

- `examples/collab-chat-ui/`

Run:

```bash
cd examples/collab-chat-ui
python3 app.py
```

Open `http://127.0.0.1:8787`.

Recommended batch contract:

```json
{
  "users": {
    "user1": "user1",
    "user2": "user2",
    "user3": "user3"
  },
  "expected": {
    "user1": "html",
    "user2": "markdown",
    "user3": "svg_and_integrate"
  },
  "prompts": {
    "user1": "Create a single-file HTML site about Nordic Eco Tourism. Output only HTML.",
    "user2": "Create a markdown slide deck about Autonomous AI Governance. Output only markdown.",
    "user3": "Generate an SVG hero image and mention that it must be integrated into both site and deck. Output only SVG."
  }
}
```

Pass conditions:

- three distinct runtime session IDs
- one shared channel-derived actor ID
- artifacts generated for HTML, Markdown, and SVG
- integration stage produces combined site and deck outputs

## Example 2: Scripted 3-User Flow

Path:

- `examples/collaborative-multi-user/run.py`

Run:

```bash
python3 examples/collaborative-multi-user/run.py \
  --harness-id <HARNESS_ID> \
  --channel-id demo-room \
  --site-topic "Nordic Eco Tourism" \
  --deck-topic "Autonomous AI Governance" \
  --image-brief "hero image with aurora sky and modern travel UI"
```

Review:

- `examples/collaborative-multi-user/artifacts/run_report.json`

## Example 3: Registry / Custom Container

Path:

- `infra/registry/custom_container_cli.py`

This example covers:

- public ECR
- private ECR
- generic OCI registries

## Debug Checklist

- if credentials fail: verify `AWS_PROFILE` and region
- if Markdown output drifts: keep `expected = markdown`
- if SVG is returned but not integrated: inspect the integration stage separately
- if memory looks empty: confirm all users share one `channel_id`

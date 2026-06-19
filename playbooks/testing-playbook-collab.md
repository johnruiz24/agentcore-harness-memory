# Collaborative Harness Testing Playbook

This playbook is the canonical test procedure for the 3-user collaborative scenario.

## Goal

Validate the end-to-end contract:

- `user1` -> HTML site
- `user2` -> Markdown deck
- `user3` -> SVG hero
- Integration stage merges SVG into both site and deck

## Preconditions

- Deployed AgentCore Harness ID
- AWS credentials available (`aws sso login` or equivalent)
- Region selected (example: `eu-central-1`)

## Run (UI)

```bash
cd 02-use-cases/05-collab-chat-ui
python3 app.py
```

Open `http://127.0.0.1:8787`.

## Recommended Batch Contract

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

Implementation detail:

- low-level invoke supports only `auto|html|markdown|svg|text`
- for `svg_and_integrate`, runtime call uses `svg`, then integration is validated in a separate stage

## Pass Conditions

- Three session IDs are different.
- Shared actor ID is the same channel-derived value.
- User artifacts are generated and linked under `/runs/...`.
- Integration stage returns success and integrated files are present.
- Shared memory records reflect user1/user2/user3 flow.

## Scripted Alternative

```bash
python 02-use-cases/04-collaborative-multi-user/04_collaborative_multi_user.py \
  --harness-id <HARNESS_ID> \
  --channel-id demo-room \
  --site-topic "Nordic Eco Tourism" \
  --deck-topic "Autonomous AI Governance" \
  --image-brief "hero image with aurora sky and modern travel UI"
```

Review:

- `02-use-cases/04-collaborative-multi-user/artifacts/run_report.json`

## Debug Checklist

- If credentials fail: verify `AWS_PROFILE`/region.
- If user2 is not markdown: ensure expected format = `markdown` and retries >= 2.
- If user3 is SVG only: verify integration stage execution logs.
- If memory is empty: confirm all users share exactly one channel ID.

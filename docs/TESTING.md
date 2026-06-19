# Testing

This repository ships two ways to validate the collaboration pattern.

## Goal

Prove that one Harness can support:

- multiple users
- isolated runtime sessions
- one shared channel memory scope
- explicit output contracts
- evidence that can be reviewed after the run

## Test Path 1: Local UI

Run:

```bash
cd examples/collab-chat-ui
python3 app.py
```

Open `http://127.0.0.1:8787`.

Use a 3-user batch with this contract:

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
  }
}
```

Pass conditions:

- `user1` produces HTML
- `user2` produces Markdown
- `user3` produces SVG
- integration produces combined outputs
- artifacts are written under `examples/collab-chat-ui/runs/`

## Test Path 2: Scripted Flow

Run:

```bash
python3 examples/collaborative-multi-user/run.py \
  --harness-id <HARNESS_ID> \
  --channel-id demo-room \
  --site-topic "Nordic Eco Tourism" \
  --deck-topic "Autonomous AI Governance" \
  --image-brief "hero image with aurora sky and modern travel UI"
```

Pass conditions:

- HTML, Markdown, and SVG files are generated
- `run_report.json` is generated
- shared-memory behavior can be inspected from the report and artifacts

## Stored Evidence Included In The Repo

- `examples/collab-chat-ui/sample-run/`
- `examples/collaborative-multi-user/sample-artifacts/`
- `examples/collaborative-multi-user/cloud-sample/`
- `docs/evidence/harness-tests/`
- `docs/evidence/reports/`

## Common Failure Checks

- credentials fail:
  verify `AWS_PROFILE`, region, and `aws sts get-caller-identity`
- wrong output format:
  keep `expected` aligned to `html`, `markdown`, or `svg`
- empty collaboration memory:
  confirm all users share the same `channel_id`
- integration missing:
  inspect the explicit integration stage rather than only the initial SVG response

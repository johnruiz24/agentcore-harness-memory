# AgentCore Harness Memory Continuity

![Harness continuity hero](./docs/article/assets/01-hero-continuity-bridge.png)

> Reference repository for the article on multi-user Bedrock AgentCore Harness orchestration with shared channel memory, per-user session isolation, and evidence-first validation.

![Status](https://img.shields.io/badge/status-reference%20repo-brightgreen.svg)
![Article](https://img.shields.io/badge/article-included-blue.svg)
![Examples](https://img.shields.io/badge/examples-runnable-orange.svg)

## Problem & Scope

Most Harness demos prove only that one prompt can return one answer.

This repository focuses on the harder production question:

- how do multiple users collaborate through one Harness,
- keep isolated runtime sessions,
- share one channel memory timeline,
- and leave behind enough evidence to verify that the collaboration was actually correct?

The repository packages the article, the runnable examples behind it, and the supporting infrastructure used in the tests.

## What This Repo Contains

### Shared-Memory Collaboration Examples

- `examples/collab-chat-ui/`
  Local operational console for the 3-user flow used in the article.
- `examples/collaborative-multi-user/`
  Scripted deterministic version of the same pattern.

### Documentation & Evidence

- `docs/article/`
  Published article bundle and image assets.
- `docs/evidence/`
  Harness test reports and work reports.
- `docs/SETUP.md`
  Minimal environment and run instructions.
- `docs/EXAMPLES.md`
  Runnable example guide.
- `docs/ARCHITECTURE.md`
  High-level repository and runtime model.

### Deployment & Registry Support

- `infra/cdk/`
  AWS CDK deployment lane.
- `infra/docker/`
  Deployable container version of the collaboration UI.
- `infra/registry/`
  Custom container / registry integration example.

### Shared Helpers

- `lib/`
  Shared AWS helper code used across the examples.

## Quick Start

### Prerequisites

- Python 3.11+
- AWS credentials
- An existing Bedrock AgentCore Harness ID

### Install

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### Run The Local UI

```bash
cd examples/collab-chat-ui
python3 app.py
```

Open `http://127.0.0.1:8787`.

### Run The Scripted Flow

```bash
python3 examples/collaborative-multi-user/run.py \
  --harness-id <HARNESS_ID> \
  --channel-id demo-room \
  --site-topic "Nordic Eco Tourism" \
  --deck-topic "Autonomous AI Governance" \
  --image-brief "hero image with aurora sky and modern travel UI"
```

## Repository Structure

```text
agentcore-harness-memory-continuity/
├── docs/
│   ├── article/
│   ├── evidence/
│   ├── ARCHITECTURE.md
│   ├── EXAMPLES.md
│   ├── IMAGE_GENERATION.md
│   └── SETUP.md
├── examples/
│   ├── collab-chat-ui/
│   └── collaborative-multi-user/
├── infra/
│   ├── cdk/
│   ├── docker/
│   └── registry/
├── lib/
├── requirements.txt
└── README.md
```

## System Architecture

The collaboration model has three key scopes:

1. `channel_id`
   Shared collaboration room.
2. `actor_id`
   Shared semantic memory identity derived from the channel.
3. `runtimeSessionId`
   Per-user isolated execution thread.

That split is the core of the repository:

- collaboration is shared at the memory level
- execution is isolated at the runtime-session level
- evidence is written per run so the result can be inspected after the fact

For a fuller walkthrough, see [docs/ARCHITECTURE.md](./docs/ARCHITECTURE.md).

## Documentation Map

| Document | Purpose |
| --- | --- |
| [docs/article/index.html](./docs/article/index.html) | Published article bundle |
| [docs/article/source.md](./docs/article/source.md) | Article source |
| [docs/ARCHITECTURE.md](./docs/ARCHITECTURE.md) | Runtime model and repo map |
| [docs/SETUP.md](./docs/SETUP.md) | Installation and execution |
| [docs/EXAMPLES.md](./docs/EXAMPLES.md) | Example entry points |
| [docs/IMAGE_GENERATION.md](./docs/IMAGE_GENERATION.md) | Image workflow using `gpt-image-2` |

## Important Note On The Two UI Lanes

This repository intentionally keeps both collaboration UI variants:

- `examples/collab-chat-ui/`
  Local evidence-first version used to analyze runs.
- `infra/docker/`
  Deploy-oriented version used in the AWS packaging lane.

They are related, but not identical. The drift is real and is exposed rather than hidden.

## Evidence

If you want proof before code reading, start here:

- `examples/collab-chat-ui/sample-run/`
- `examples/collaborative-multi-user/sample-artifacts/`
- `examples/collaborative-multi-user/cloud-sample/`
- `docs/evidence/harness-tests/`
- `docs/evidence/reports/`

## Image Notes

The article image set is stored under `docs/article/assets/`.

For future revisions, this repo standardizes on:

- `gpt-image-2`

Prompts and generation logs live beside the image assets.

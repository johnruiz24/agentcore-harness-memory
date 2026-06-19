# AgentCore Harness Memory Continuity

Support repo for the article `Harness Message Orchestration and Shared Memory Continuity`.

This repo is organized around the actual things you need:

- `article/`
  Published article bundle: [index.html](/Users/john.ruiz/.claude/worktrees/agentcore-samples/feat-agentcore-harness/github-agentcore-harness-memory-continuity/article/index.html), [source.md](/Users/john.ruiz/.claude/worktrees/agentcore-samples/feat-agentcore-harness/github-agentcore-harness-memory-continuity/article/source.md), and all image assets.
- `app/`
  Two versions of the collaborative UI.
  `app/local/` is the local evidence-first version.
  `app/deploy/` is the AWS deployable version with CDK + Docker.
- `script/`
  Deterministic 3-user shared-memory flow without the UI.
- `registry/`
  Custom-container example covering public ECR, private ECR, and OCI registries.
- `evidence/`
  Work reports, harness test reports, and sample run outputs.
- `playbooks/`
  Minimal validation instructions.
- `shared/`
  Shared boto3 client helper.

## Start here

If you want to understand the article, read these in order:

1. [article/index.html](/Users/john.ruiz/.claude/worktrees/agentcore-samples/feat-agentcore-harness/github-agentcore-harness-memory-continuity/article/index.html)
2. [app/local/app.py](/Users/john.ruiz/.claude/worktrees/agentcore-samples/feat-agentcore-harness/github-agentcore-harness-memory-continuity/app/local/app.py)
3. [app/local/static/index.html](/Users/john.ruiz/.claude/worktrees/agentcore-samples/feat-agentcore-harness/github-agentcore-harness-memory-continuity/app/local/static/index.html)
4. [app/local/sample-run](/Users/john.ruiz/.claude/worktrees/agentcore-samples/feat-agentcore-harness/github-agentcore-harness-memory-continuity/app/local/sample-run)
5. [script/run.py](/Users/john.ruiz/.claude/worktrees/agentcore-samples/feat-agentcore-harness/github-agentcore-harness-memory-continuity/script/run.py)
6. [evidence/reports](/Users/john.ruiz/.claude/worktrees/agentcore-samples/feat-agentcore-harness/github-agentcore-harness-memory-continuity/evidence/reports)

## What each area is for

### `article/`

The article bundle with local images. This is the cleanest shareable artifact.

### `app/local/`

The main local implementation behind the article:

- shared actor memory by channel
- isolated runtime session per user
- typed artifacts under the sample run
- UI-driven 3-user orchestration

### `app/deploy/`

The AWS lane:

- `cdk/` provisions the deploy stack
- `docker/` is the container build context
- `docker/app.py` and `docker/static/index.html` are the deploy copy of the UI

This is also the part that supports registry and container publishing workflows.

### `script/`

Compact CLI-style implementation of the same shared-memory collaboration pattern.

### `registry/`

The concrete registry-related example in this codebase:

- [custom_container_cli.py](/Users/john.ruiz/.claude/worktrees/agentcore-samples/feat-agentcore-harness/github-agentcore-harness-memory-continuity/registry/custom_container_cli.py)

It demonstrates harness execution with:

- public ECR
- private ECR
- any OCI-compliant registry

### `evidence/`

Contains only the proof we actually need:

- `reports/` for work reports tied to the article
- `harness-tests/` for broader harness validation summaries

## Quick run

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Run local UI:

```bash
cd app/local
python3 app.py
```

Open `http://127.0.0.1:8787`.

Run deterministic script:

```bash
python3 script/run.py \
  --harness-id <HARNESS_ID> \
  --channel-id demo-room \
  --site-topic "Nordic Eco Tourism" \
  --deck-topic "Autonomous AI Governance" \
  --image-brief "hero image with aurora sky and modern travel UI"
```

## Important drift

There are still two collab UI variants in this repo:

- `app/local/` uses the newer local flow
- `app/deploy/docker/` still keeps the explicit deploy-oriented integration path

That drift is real. This repo makes it visible instead of hiding it.

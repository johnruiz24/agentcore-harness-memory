# Architecture

This repository documents one specific pattern:

- multiple users
- one Harness
- isolated runtime sessions
- one shared channel memory scope

## Repository Shape

- `docs/`
  Article, supporting evidence, setup notes, and reference material.
- `examples/`
  Runnable collaboration flows: one local UI and one scripted 3-user example.
- `infra/`
  Deployment and registry support: CDK, Docker, and custom-container example.
- `lib/`
  Shared AWS helper code used by the examples.

## Runtime Model

The collaboration system has three important identities:

1. `channel_id`
   Shared collaboration room.
2. `actor_id`
   Shared memory identity derived from the channel.
3. `runtimeSessionId`
   Per-user isolated execution thread.

That gives the system shared semantic continuity without collapsing all users into one runtime session.

## Main Flows

### Local UI Flow

- `examples/collab-chat-ui/app.py`
- `examples/collab-chat-ui/static/index.html`

This is the evidence-first operational console used in the article. It orchestrates three users, validates output formats, writes artifacts, and exposes a local dashboard.

### Scripted Flow

- `examples/collaborative-multi-user/run.py`

This is the deterministic CLI version of the same collaboration pattern.

### Deploy / Registry Flow

- `infra/cdk/`
- `infra/docker/`
- `infra/registry/custom_container_cli.py`

These cover deployment packaging and the custom container runtime path referenced by the surrounding Harness work.

## Evidence Model

Operational proof lives under:

- `docs/evidence/harness-tests/`
- `docs/evidence/reports/`
- `examples/collab-chat-ui/sample-run/`
- `examples/collaborative-multi-user/sample-artifacts/`

The intention is simple: every important claim in the article should map back to either runnable code or a stored artifact.

# Setup

This repository is intentionally small. You only need Python plus AWS credentials
to run the collaboration examples behind the article.

## Prerequisites

- Python 3.11+
- AWS credentials with access to Bedrock AgentCore Harness
- One deployed Harness ID

## Install

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Validate AWS Access

```bash
aws sts get-caller-identity
```

Expected:

- AWS CLI returns account and ARN

## Run The Local Collaboration UI

```bash
cd examples/collab-chat-ui
AWS_PROFILE=<profile> AWS_DEFAULT_REGION=eu-central-1 python3 app.py
```

Open `http://127.0.0.1:8787`.

Expected startup lines:

- `Collab chat UI running at http://127.0.0.1:8787`
- `Region: eu-central-1`
- `Default harness: ...`

## Run The Scripted Example

```bash
python3 examples/collaborative-multi-user/run.py \
  --harness-id <HARNESS_ID> \
  --channel-id demo-room \
  --site-topic "Nordic Eco Tourism" \
  --deck-topic "Autonomous AI Governance" \
  --image-brief "hero image with aurora sky and modern travel UI"
```

Expected:

- HTML, Markdown, and SVG artifacts are written under the output folder
- `run_report.json` is generated

## Common Failures

### AWS authentication error

```bash
aws sso login --profile <profile>
export AWS_PROFILE=<profile>
```

### Missing Python dependency

Re-run:

```bash
pip install -r requirements.txt
```

### Harness lookup or invoke failure

- confirm the Harness ID is valid
- confirm region/profile point to the correct AWS account

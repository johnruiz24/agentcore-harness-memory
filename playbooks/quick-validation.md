# Quick Validation Playbook

This playbook gives a minimal, reproducible check that the repository is usable.

## 1) Environment Check

```bash
python --version
aws sts get-caller-identity
```

Expected:

- Python available
- AWS identity returns account/arn

## 2) Repository Discovery Check

```bash
ls 00-getting-started
ls 01-advanced-examples
ls 02-use-cases
ls docs
```

Expected:

- Folders exist and are populated

## 3) Sample Dependency Check

Choose one sample and install requirements:

```bash
cd 01-advanced-examples/07-oauth
pip install -r requirements.txt
```

Expected:

- dependencies install without resolver failure

## 4) Notebook Open Check

Open at least one notebook from each major area:

- `00-getting-started/01_getting_started_bedrock.ipynb`
- `01-advanced-examples/04-mcp-integration/04_mcp_integration.ipynb`
- `02-use-cases/01-travel-agent/01_travel_guide_agent.ipynb`

Expected:

- notebook loads with readable steps and referenced files present

## 5) Collaborative UI Smoke Check

```bash
cd 02-use-cases/05-collab-chat-ui
AWS_PROFILE=<profile> AWS_DEFAULT_REGION=eu-central-1 python3 app.py
```

Open `http://127.0.0.1:8787`.

Expected startup lines:

- `Collab chat UI running at http://127.0.0.1:8787`
- `Region: eu-central-1` (or chosen region)
- `Default harness: ...`

## 6) Basic Output Verification

For whichever tutorial/use case you run:

- setup commands complete
- harness/gateway identifiers are produced when expected
- no missing-file errors from relative paths

## Common Failures

### AWS authentication error

Run:

```bash
aws sso login --profile <profile>
export AWS_PROFILE=<profile>
```

### Missing python package

Re-run `pip install -r requirements.txt` in the selected folder.

### Notebook path/reference errors

Run notebooks from repository root or confirm current directory matches README instructions.

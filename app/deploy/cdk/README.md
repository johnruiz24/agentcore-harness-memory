# Collab Chat UI - AWS Deployment (CDK)

This CDK app deploys the local collaborative chat UI (`02-use-cases/05-collab-chat-ui`) to AWS with:

- ECS Fargate service in existing private subnets from an existing VPC
- Internal NLB
- API Gateway REST API + VPC Link to NLB (default: `REGIONAL`)
- Optional PRIVATE API mode (`-c apiEndpointType=PRIVATE`) with execute-api VPCE
- Cognito User Pool + Cognito Authorizer on `/api/*`

The runtime app code is copied under `infra/cdk/docker/collab-ui/app` to avoid changing the working local flow.

Required context:

- `existingVpcId` (the VPC to reuse; this stack does not create VPC/subnet/route table)

Optional context:

- `apiEndpointType` (`REGIONAL` default, or `PRIVATE`)

## Prerequisites

- Node.js 20+
- AWS CDK v2 CLI (`npm i -g aws-cdk`)
- Docker daemon running (CDK builds container image asset)
- AWS credentials with permissions for VPC, ECS, ELB, API Gateway, Cognito, IAM, CloudWatch Logs, ECR asset publish

## Deploy (headless)

```bash
cd infra/cdk
npm install
npx cdk bootstrap aws://$AWS_ACCOUNT_ID/$AWS_DEFAULT_REGION
npx cdk deploy CollabUiPrivateStack -c existingVpcId=vpc-xxxxxxxx --require-approval never
```

Example with your profile/region:

```bash
AWS_PROFILE=mll-sandbox AWS_DEFAULT_REGION=eu-central-1 \
cd infra/cdk && npm install && \
npx cdk bootstrap aws://$(aws sts get-caller-identity --query Account --output text)/eu-central-1 && \
npx cdk deploy CollabUiPrivateStack -c existingVpcId=vpc-05c2ff4fb41b0afb7 --require-approval never
```

Deploy in PRIVATE mode (only from VPCE path):

```bash
npx cdk deploy CollabUiPrivateStack \
  -c existingVpcId=vpc-xxxxxxxx \
  -c apiEndpointType=PRIVATE \
  --require-approval never
```

## Optional: tighten IAM scope for harness/memory

By default, IAM is scoped to account+region (`harness/*` and `memory/*`) instead of `*`.
For stricter scope, pass explicit ARNs:

```bash
cd infra/cdk
npx cdk deploy CollabUiPrivateStack \
  -c existingVpcId=vpc-xxxxxxxx \
  -c harnessArns='arn:aws:bedrock-agentcore:eu-central-1:<account-id>:harness/<harness-id>' \
  -c memoryArns='arn:aws:bedrock-agentcore:eu-central-1:<account-id>:memory/<memory-id>' \
  --require-approval never
```

## Create first Cognito user

After deploy, use the `CreateInitialUserCommands` stack output.

## Get token (headless) + call API

1) Create user/password.  
2) Get ID token:

```bash
STACK=CollabUiPrivateStack
REGION=eu-central-1
POOL_CLIENT_ID=$(aws cloudformation describe-stacks --stack-name "$STACK" --region "$REGION" \
  --query 'Stacks[0].Outputs[?OutputKey==`CognitoUserPoolClientId`].OutputValue' --output text)
POOL_ID=$(aws cloudformation describe-stacks --stack-name "$STACK" --region "$REGION" \
  --query 'Stacks[0].Outputs[?OutputKey==`CognitoUserPoolId`].OutputValue' --output text)

ID_TOKEN=$(aws cognito-idp admin-initiate-auth \
  --region "$REGION" \
  --user-pool-id "$POOL_ID" \
  --client-id "$POOL_CLIENT_ID" \
  --auth-flow ADMIN_USER_PASSWORD_AUTH \
  --auth-parameters USERNAME=<username>,PASSWORD='<StrongPasswordHere>' \
  --query 'AuthenticationResult.IdToken' \
  --output text)
```

3) Get API URL output:

```bash
API_URL=$(aws cloudformation describe-stacks \
  --stack-name CollabUiPrivateStack \
  --region eu-central-1 \
  --query 'Stacks[0].Outputs[?OutputKey==`ApiInvokeUrlDefault`].OutputValue' \
  --output text)
```

4) Call protected API route:

```bash
curl -H "Authorization: Bearer $ID_TOKEN" \
  "$API_URL/api/health?aws_region=eu-central-1"
```

5) Open UI:

```bash
open "$API_URL/"
```

## Login URL (Hosted UI)

```bash
aws cloudformation describe-stacks \
  --stack-name CollabUiPrivateStack \
  --region eu-central-1 \
  --query 'Stacks[0].Outputs[?OutputKey==`CognitoLoginUrl`].OutputValue' \
  --output text
```

## Notes on PRIVATE mode

- Set `-c apiEndpointType=PRIVATE` if you need VPCE-only access.
- In PRIVATE mode, `ApiInvokeUrlPrivate` and `ExecuteApiVpcEndpointId` outputs are emitted.

## Destroy

```bash
cd infra/cdk
npx cdk destroy CollabUiPrivateStack --force
```

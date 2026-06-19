#!/usr/bin/env node
import * as cdk from "aws-cdk-lib";
import { CollabUiStack } from "../lib/collab-ui-stack";

const app = new cdk.App();

new CollabUiStack(app, "CollabUiPrivateStack", {
  env: {
    account: process.env.CDK_DEFAULT_ACCOUNT,
    region: process.env.CDK_DEFAULT_REGION ?? process.env.AWS_DEFAULT_REGION ?? "eu-central-1",
  },
});

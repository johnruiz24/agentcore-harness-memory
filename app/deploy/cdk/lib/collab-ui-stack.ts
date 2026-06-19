import * as path from "node:path";
import { CfnOutput, Duration, Names, RemovalPolicy, Stack, StackProps } from "aws-cdk-lib";
import * as apigateway from "aws-cdk-lib/aws-apigateway";
import * as cognito from "aws-cdk-lib/aws-cognito";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as ecs from "aws-cdk-lib/aws-ecs";
import * as elbv2 from "aws-cdk-lib/aws-elasticloadbalancingv2";
import * as iam from "aws-cdk-lib/aws-iam";
import * as logs from "aws-cdk-lib/aws-logs";
import { Construct } from "constructs";

export class CollabUiStack extends Stack {
  constructor(scope: Construct, id: string, props?: StackProps) {
    super(scope, id, props);

    const containerPort = 8787;
    const desiredCount = 1;

    const existingVpcId = this.node.tryGetContext("existingVpcId") as string | undefined;
    if (!existingVpcId) {
      throw new Error("Missing required context: existingVpcId. Example: cdk deploy -c existingVpcId=vpc-xxxxxxxx");
    }
    const apiEndpointTypeRaw =
      (this.node.tryGetContext("apiEndpointType") as string | undefined) ?? "REGIONAL";
    const apiEndpointType = apiEndpointTypeRaw.toUpperCase();
    if (apiEndpointType !== "REGIONAL" && apiEndpointType !== "PRIVATE") {
      throw new Error("Invalid apiEndpointType context. Allowed values: REGIONAL | PRIVATE");
    }
    const usePrivateApi = apiEndpointType === "PRIVATE";

    const vpc = ec2.Vpc.fromLookup(this, "CollabVpc", {
      vpcId: existingVpcId,
    });

    const privateSubnets =
      vpc.privateSubnets.length > 0 ? vpc.privateSubnets : vpc.isolatedSubnets;
    if (privateSubnets.length === 0) {
      throw new Error("No private/isolated subnets found in existingVpcId. Provide a VPC with private subnets.");
    }
    const subnetsByAz = new Map<string, ec2.ISubnet>();
    for (const subnet of privateSubnets) {
      if (!subnetsByAz.has(subnet.availabilityZone)) {
        subnetsByAz.set(subnet.availabilityZone, subnet);
      }
    }
    const oneSubnetPerAz = [...subnetsByAz.values()];

    const executeApiVpce = usePrivateApi
      ? vpc.addInterfaceEndpoint("ExecuteApiVpce", {
          service: ec2.InterfaceVpcEndpointAwsService.APIGATEWAY,
          subnets: { subnets: oneSubnetPerAz },
          privateDnsEnabled: true,
        })
      : undefined;
    vpc.addInterfaceEndpoint("EcrApiVpce", {
      service: ec2.InterfaceVpcEndpointAwsService.ECR,
      subnets: { subnets: oneSubnetPerAz },
      privateDnsEnabled: true,
    });
    vpc.addInterfaceEndpoint("EcrDockerVpce", {
      service: ec2.InterfaceVpcEndpointAwsService.ECR_DOCKER,
      subnets: { subnets: oneSubnetPerAz },
      privateDnsEnabled: true,
    });
    vpc.addInterfaceEndpoint("CloudWatchLogsVpce", {
      service: ec2.InterfaceVpcEndpointAwsService.CLOUDWATCH_LOGS,
      subnets: { subnets: oneSubnetPerAz },
      privateDnsEnabled: true,
    });
    vpc.addInterfaceEndpoint("StsVpce", {
      service: ec2.InterfaceVpcEndpointAwsService.STS,
      subnets: { subnets: oneSubnetPerAz },
      privateDnsEnabled: true,
    });

    const cluster = new ecs.Cluster(this, "CollabCluster", { vpc });

    const logGroup = new logs.LogGroup(this, "CollabAppLogGroup", {
      retention: logs.RetentionDays.ONE_MONTH,
      removalPolicy: RemovalPolicy.DESTROY,
    });

    const stackUnique = Names.uniqueId(this).toLowerCase().replace(/[^a-z0-9-]/g, "");
    const harnessArnsRaw = this.node.tryGetContext("harnessArns") as string | undefined;
    const memoryArnsRaw = this.node.tryGetContext("memoryArns") as string | undefined;
    const parseArnList = (raw: string | undefined): string[] =>
      (raw || "")
        .split(",")
        .map((v) => v.trim())
        .filter(Boolean);

    const harnessArns = parseArnList(harnessArnsRaw);
    const memoryArns = parseArnList(memoryArnsRaw);

    const harnessResourceArns = harnessArns.length
      ? harnessArns
      : [`arn:aws:bedrock-agentcore:${this.region}:${this.account}:harness/*`];
    const memoryResourceArns = memoryArns.length
      ? memoryArns
      : [`arn:aws:bedrock-agentcore:${this.region}:${this.account}:memory/*`];

    const taskRole = new iam.Role(this, "CollabTaskRole", {
      assumedBy: new iam.ServicePrincipal("ecs-tasks.amazonaws.com"),
      description: "Runtime permissions for the collab chat UI container",
    });

    taskRole.addToPolicy(
      new iam.PolicyStatement({
        effect: iam.Effect.ALLOW,
        actions: [
          "bedrock-agentcore:InvokeHarness",
          "bedrock-agentcore:InvokeAgentRuntime",
          "bedrock-agentcore:GetHarness",
          "bedrock-agentcore-control:GetHarness",
        ],
        resources: harnessResourceArns,
      }),
    );

    taskRole.addToPolicy(
      new iam.PolicyStatement({
        effect: iam.Effect.ALLOW,
        actions: [
          "bedrock-agentcore:BatchCreateMemoryRecords",
          "bedrock-agentcore:ListMemoryRecords",
        ],
        resources: memoryResourceArns,
      }),
    );

    taskRole.addToPolicy(
      new iam.PolicyStatement({
        effect: iam.Effect.ALLOW,
        actions: ["sts:GetCallerIdentity"],
        resources: ["*"],
      }),
    );

    const taskDefinition = new ecs.FargateTaskDefinition(this, "CollabTaskDefinition", {
      cpu: 1024,
      memoryLimitMiB: 2048,
      taskRole,
    });

    const appContainer = taskDefinition.addContainer("CollabContainer", {
      image: ecs.ContainerImage.fromAsset(path.join(__dirname, "../docker/collab-ui")),
      logging: ecs.LogDriver.awsLogs({ streamPrefix: "collab-ui", logGroup }),
      environment: {
        COLLAB_CHAT_HOST: "0.0.0.0",
        COLLAB_CHAT_PORT: containerPort.toString(),
        AWS_DEFAULT_REGION: this.region,
      },
    });

    appContainer.addPortMappings({
      containerPort,
      protocol: ecs.Protocol.TCP,
    });

    const serviceSecurityGroup = new ec2.SecurityGroup(this, "CollabServiceSg", {
      vpc,
      description: "Allow ingress only from within VPC to ECS service",
      allowAllOutbound: true,
    });

    serviceSecurityGroup.addIngressRule(
      ec2.Peer.ipv4(vpc.vpcCidrBlock),
      ec2.Port.tcp(containerPort),
      "Allow NLB/API Gateway traffic inside the VPC",
    );

    const service = new ecs.FargateService(this, "CollabService", {
      cluster,
      taskDefinition,
      desiredCount,
      assignPublicIp: false,
      securityGroups: [serviceSecurityGroup],
      vpcSubnets: { subnets: oneSubnetPerAz },
      minHealthyPercent: 100,
      maxHealthyPercent: 200,
      circuitBreaker: { rollback: true },
    });
    const nlb = new elbv2.NetworkLoadBalancer(this, "CollabNlb", {
      vpc,
      internetFacing: false,
      vpcSubnets: { subnets: oneSubnetPerAz },
      crossZoneEnabled: true,
    });

    const listener = nlb.addListener("CollabNlbListener", {
      port: 80,
      protocol: elbv2.Protocol.TCP,
    });

    listener.addTargets("CollabEcsTargets", {
      port: containerPort,
      protocol: elbv2.Protocol.TCP,
      healthCheck: {
        enabled: true,
        protocol: elbv2.Protocol.HTTP,
        path: "/api/health",
        healthyHttpCodes: "200",
        interval: Duration.seconds(30),
      },
      targets: [
        service.loadBalancerTarget({
          containerName: appContainer.containerName,
          containerPort,
        }),
      ],
    });

    const apiVpcLink = new apigateway.VpcLink(this, "CollabApiVpcLink", {
      targets: [nlb],
      vpcLinkName: "collab-ui-vpc-link",
    });

    const rootIntegration = new apigateway.Integration({
      type: apigateway.IntegrationType.HTTP_PROXY,
      integrationHttpMethod: "ANY",
      uri: `http://${nlb.loadBalancerDnsName}`,
      options: {
        connectionType: apigateway.ConnectionType.VPC_LINK,
        vpcLink: apiVpcLink,
      },
    });

    const proxyIntegration = new apigateway.Integration({
      type: apigateway.IntegrationType.HTTP_PROXY,
      integrationHttpMethod: "ANY",
      uri: `http://${nlb.loadBalancerDnsName}/{proxy}`,
      options: {
        connectionType: apigateway.ConnectionType.VPC_LINK,
        vpcLink: apiVpcLink,
        requestParameters: {
          "integration.request.path.proxy": "method.request.path.proxy",
        },
      },
    });

    const apiProxyIntegration = new apigateway.Integration({
      type: apigateway.IntegrationType.HTTP_PROXY,
      integrationHttpMethod: "ANY",
      uri: `http://${nlb.loadBalancerDnsName}/api/{proxy}`,
      options: {
        connectionType: apigateway.ConnectionType.VPC_LINK,
        vpcLink: apiVpcLink,
        requestParameters: {
          "integration.request.path.proxy": "method.request.path.proxy",
        },
      },
    });

    const restApi = new apigateway.RestApi(this, "CollabPrivateApi", {
      restApiName: "collab-ui-private-api",
      endpointConfiguration: usePrivateApi
        ? {
            types: [apigateway.EndpointType.PRIVATE],
            vpcEndpoints: executeApiVpce ? [executeApiVpce] : undefined,
          }
        : {
            types: [apigateway.EndpointType.REGIONAL],
          },
      deployOptions: {
        stageName: "prod",
      },
      cloudWatchRole: true,
    });

    if (executeApiVpce) {
      restApi.grantInvokeFromVpcEndpointsOnly([executeApiVpce]);
    } else {
      const cfnRestApi = restApi.node.defaultChild as apigateway.CfnRestApi;
      cfnRestApi.policy = {
        Version: "2012-10-17",
        Statement: [
          {
            Effect: "Allow",
            Principal: { AWS: "*" },
            Action: "execute-api:Invoke",
            Resource: "*",
          },
        ],
      };
    }

    const userPool = new cognito.UserPool(this, "CollabUserPool", {
      selfSignUpEnabled: false,
      signInAliases: { username: true, email: true },
      passwordPolicy: {
        minLength: 12,
        requireLowercase: true,
        requireUppercase: true,
        requireDigits: true,
        requireSymbols: true,
      },
      accountRecovery: cognito.AccountRecovery.EMAIL_ONLY,
      removalPolicy: RemovalPolicy.DESTROY,
    });

    const userPoolClient = userPool.addClient("CollabUserPoolClient", {
      authFlows: {
        adminUserPassword: true,
        userPassword: true,
        userSrp: true,
      },
      oAuth: {
        flows: {
          implicitCodeGrant: true,
        },
        scopes: [
          cognito.OAuthScope.OPENID,
          cognito.OAuthScope.EMAIL,
          cognito.OAuthScope.PROFILE,
        ],
        callbackUrls: [restApi.url],
        logoutUrls: [restApi.url],
      },
      generateSecret: false,
    });
    const domainPrefix = `collabui-${this.account}-${this.region}-${stackUnique.slice(0, 6)}`.slice(0, 63);
    const userPoolDomain = userPool.addDomain("CollabUserPoolDomain", {
      cognitoDomain: {
        domainPrefix,
      },
    });
    const hostedUiBaseUrl = userPoolDomain.baseUrl();
    const hostedUiLoginUrl = userPoolDomain.signInUrl(userPoolClient, {
      redirectUri: restApi.url,
    });
    appContainer.addEnvironment("COGNITO_AUTH_BASE_URL", hostedUiBaseUrl);
    appContainer.addEnvironment("COGNITO_CLIENT_ID", userPoolClient.userPoolClientId);
    appContainer.addEnvironment("COGNITO_REDIRECT_URI", restApi.url);
    appContainer.addEnvironment("COGNITO_OAUTH_SCOPE", "openid email profile");

    const cognitoAuthorizer = new apigateway.CognitoUserPoolsAuthorizer(this, "CollabAuthorizer", {
      cognitoUserPools: [userPool],
      authorizerName: "collab-cognito-authorizer",
    });

    restApi.root.addMethod("ANY", rootIntegration);

    const publicProxy = restApi.root.addResource("{proxy+}");
    publicProxy.addMethod("ANY", proxyIntegration, {
      requestParameters: {
        "method.request.path.proxy": true,
      },
    });

    const apiRoot = restApi.root.addResource("api");
    const apiRootIntegration = new apigateway.Integration({
      type: apigateway.IntegrationType.HTTP_PROXY,
      integrationHttpMethod: "ANY",
      uri: `http://${nlb.loadBalancerDnsName}/api`,
      options: {
        connectionType: apigateway.ConnectionType.VPC_LINK,
        vpcLink: apiVpcLink,
      },
    });
    apiRoot.addMethod("ANY", apiRootIntegration, {
      authorizer: cognitoAuthorizer,
      authorizationType: apigateway.AuthorizationType.COGNITO,
    });
    const apiProxy = apiRoot.addResource("{proxy+}");
    apiProxy.addMethod("ANY", apiProxyIntegration, {
      authorizer: cognitoAuthorizer,
      authorizationType: apigateway.AuthorizationType.COGNITO,
      requestParameters: {
        "method.request.path.proxy": true,
      },
    });

    const createUserSnippet = [
      "aws cognito-idp admin-create-user",
      `  --user-pool-id ${userPool.userPoolId}`,
      "  --username <username>",
      "  --user-attributes Name=email,Value=<email>",
      `  --region ${this.region}`,
      "",
      "aws cognito-idp admin-set-user-password",
      `  --user-pool-id ${userPool.userPoolId}`,
      "  --username <username>",
      "  --password '<StrongPasswordHere>'",
      "  --permanent",
      `  --region ${this.region}`,
    ].join("\n");

    if (executeApiVpce) {
      new CfnOutput(this, "ApiInvokeUrlPrivate", {
        value: `https://${restApi.restApiId}-${executeApiVpce.vpcEndpointId}.execute-api.${this.region}.${this.urlSuffix}/${restApi.deploymentStage.stageName}`,
        description: "Private API URL (resolves/access works only via the configured VPC endpoint)",
      });
      new CfnOutput(this, "ExecuteApiVpcEndpointId", {
        value: executeApiVpce.vpcEndpointId,
      });
    }

    new CfnOutput(this, "ApiInvokeUrlDefault", {
      value: restApi.url,
      description: "Default private REST API URL (requires VPC endpoint path access)",
    });

    new CfnOutput(this, "CognitoUserPoolId", {
      value: userPool.userPoolId,
    });

    new CfnOutput(this, "CognitoUserPoolClientId", {
      value: userPoolClient.userPoolClientId,
    });

    new CfnOutput(this, "CognitoIssuer", {
      value: `https://cognito-idp.${this.region}.${this.urlSuffix}/${userPool.userPoolId}`,
    });

    new CfnOutput(this, "CognitoHostedUiDomain", {
      value: hostedUiBaseUrl,
      description: "Cognito hosted UI base URL",
    });

    new CfnOutput(this, "CognitoLoginUrl", {
      value: hostedUiLoginUrl,
      description: "Hosted UI login URL",
    });

    new CfnOutput(this, "SuggestedChannelId", {
      value: `cloud-demo-${stackUnique}`.slice(0, 64),
      description: "Suggested unique channel id for first tests",
    });

    new CfnOutput(this, "CreateInitialUserCommands", {
      value: createUserSnippet,
      description: "Run these commands to create the first Cognito user",
    });

    new CfnOutput(this, "RecommendedScopedDeployContexts", {
      value:
        "cdk deploy -c harnessArns='arn:aws:bedrock-agentcore:<region>:<account>:harness/<id>' -c memoryArns='arn:aws:bedrock-agentcore:<region>:<account>:memory/<id>'",
      description: "Use explicit harness/memory ARNs to minimize IAM scope for ECS task role",
    });
  }
}

/**
 * The role that a customer makes so that MigrateIQ can read their AWS account (docs/aws-connect-design.md),
 * as a CloudFormation template and as the two policies to paste by hand. Fixed text and exactly two values,
 * each checked here again right before use: nothing else can become part of a policy.
 */

import { ACCOUNT_READER_ROLE_ARN } from "../config";
import READ_ACTIONS from "./readActions.json";

/** Fixed: the service builds the ARN of the customer's role from the account ID and this name. */
export const ROLE_NAME = "MigrateIQReadOnly";
export const TEMPLATE_FILE = "migrateiq-read-only-role.json";
export const DEPLOY_COMMAND = `aws cloudformation deploy --template-file ${TEMPLATE_FILE} --stack-name ${ROLE_NAME} --capabilities CAPABILITY_NAMED_IAM`;

/** A random UUID (version 4), made by the service for each connection. */
export const EXTERNAL_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

const WARNING = "Only use it if you downloaded it yourself from your own MigrateIQ account.";

const json = (value: unknown): string => JSON.stringify(value, null, 2);

function trust(readerRoleArn: string, externalId: string) {
  if (!ACCOUNT_READER_ROLE_ARN.test(readerRoleArn)) throw new Error("invalid reader role");
  if (!EXTERNAL_ID.test(externalId)) throw new Error("invalid external id");
  return {
    Version: "2012-10-17",
    Statement: [
      {
        Effect: "Allow",
        Principal: { AWS: readerRoleArn },
        Action: "sts:AssumeRole",
        Condition: { StringEquals: { "sts:ExternalId": externalId } },
      },
    ],
  };
}

const PERMISSIONS = {
  Version: "2012-10-17",
  Statement: [
    { Effect: "Allow", Action: READ_ACTIONS, Resource: "*" },
    // Also when somebody attaches a wider policy to the role later.
    { Effect: "Deny", NotAction: READ_ACTIONS, Resource: "*" },
  ],
};

export const trustPolicy = (readerRoleArn: string, externalId: string): string => json(trust(readerRoleArn, externalId));

export const permissionsPolicy = (): string => json(PERMISSIONS);

export const roleTemplate = (readerRoleArn: string, externalId: string): string =>
  json({
    AWSTemplateFormatVersion: "2010-09-09",
    Description: `Lets MigrateIQ read what is in this AWS account and what it costs. It makes one read-only role. ${WARNING}`,
    Resources: {
      MigrateIQReadOnlyRole: {
        Type: "AWS::IAM::Role",
        Properties: {
          RoleName: ROLE_NAME,
          Description: "Read-only access for MigrateIQ. Delete this role to end the access.",
          MaxSessionDuration: 3600,
          AssumeRolePolicyDocument: trust(readerRoleArn, externalId),
          Policies: [{ PolicyName: ROLE_NAME, PolicyDocument: PERMISSIONS }],
        },
      },
    },
  });

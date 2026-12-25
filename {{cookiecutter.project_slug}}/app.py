#!/usr/bin/env python3
import aws_cdk as cdk
from aws_cdk import aws_iam

from infrastructure.config import LAMBDA_ROLE_BOUNDARY_NAME, {{ cookiecutter.class_prefix }}Config
from infrastructure.{{ cookiecutter.module_name }}_stack import {{ cookiecutter.class_prefix }}Stack

config = {{ cookiecutter.class_prefix }}Config.from_env()
app = cdk.App()

stack = {{ cookiecutter.class_prefix }}Stack(
    app,
    config.stack_name(),
    config=config,
    env=cdk.Environment(account=config.account, region=config.region),
)

# Every role in every stack, including the ones CDK adds for its own custom resources.
aws_iam.PermissionsBoundary.of(app).apply(
    aws_iam.ManagedPolicy.from_managed_policy_arn(
        stack,
        "RoleBoundary",
        f"arn:aws:iam::{config.account}:policy/{LAMBDA_ROLE_BOUNDARY_NAME}",
    )
)

app.synth()

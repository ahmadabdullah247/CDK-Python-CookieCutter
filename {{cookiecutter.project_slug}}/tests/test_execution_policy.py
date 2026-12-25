"""The policies in iam/ must let the stacks deploy and run, and nothing more.

CDK only finds a missing permission halfway through a deploy, or when a function runs.
This synthesizes the real app and checks the policies against what its stacks need.

A resource type with no entry in REQUIRED fails the test: add the actions CloudFormation
needs for it (`aws cloudformation describe-type --type RESOURCE --type-name <type>` lists
them under handlers.create), then widen iam/cdkCFExecutionPolicy.json if this fails.
"""

import json
import os
import shutil
import subprocess
import sys
from fnmatch import fnmatchcase
from pathlib import Path

import pytest

from infrastructure.config import LAMBDA_ROLE_BOUNDARY_NAME, STACK_PREFIX, STAGES

ROOT = Path(__file__).resolve().parent.parent
POLICY = json.loads((ROOT / "iam" / "cdkCFExecutionPolicy.json").read_text())
BOUNDARY = json.loads((ROOT / "iam" / "lambdaRoleBoundary.json").read_text())
CONTEXT = json.loads((ROOT / "cdk.json").read_text())["context"]
QUALIFIER = CONTEXT["@aws-cdk/core:bootstrapQualifier"]
POLICY_NAME = "{{ cookiecutter.iam_policy_name }}"
ACCOUNT = "123456789012"
REGION = "{{ cookiecutter.aws_region }}"
ANY = "*"
IAM = f"arn:aws:iam::{ACCOUNT}"
BOUNDARY_ARN = f"{IAM}:policy/{LAMBDA_ROLE_BOUNDARY_NAME}"

# Nothing has an explicit physical name, so CloudFormation starts each with its stack's
# name (shortened if long, lowercased for buckets); the policies rely on that.
NAME = f"{STACK_PREFIX[:20]}-x"
ROLE = f"{IAM}:role/{NAME}"
FUNCTION = f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:{NAME}"
LAYER = f"arn:aws:lambda:{REGION}:{ACCOUNT}:layer:any"
ASSETS = f"arn:aws:s3:::cdk-{QUALIFIER}-assets-{ACCOUNT}-{REGION}"

pytestmark = [
    pytest.mark.skipif(
        shutil.which("node") is None, reason="CDK synth needs Node.js on PATH"
    ),
    pytest.mark.skipif(
        not (ROOT / "assets" / "layer").exists(),
        reason="run `task build` first: the stack bundles assets/",
    ),
]

# What CloudFormation calls to create each resource type: (action, resource ARN). Not every
# action of every handler, but every one the policy limits to certain resources.
REQUIRED: dict[str, list[tuple[str, str]]] = {
    "AWS::IAM::Policy": [
        ("iam:PutRolePolicy", ROLE),
        ("iam:GetRolePolicy", ROLE),
        ("iam:DeleteRolePolicy", ROLE),
    ],
    "AWS::IAM::Role": [
        ("iam:CreateRole", ROLE),
        ("iam:PutRolePermissionsBoundary", ROLE),
        ("iam:AttachRolePolicy", ROLE),
        ("iam:DetachRolePolicy", ROLE),
        ("iam:GetRole", ROLE),
        ("iam:TagRole", ROLE),
        ("iam:DeleteRole", ROLE),
        ("iam:PassRole", ROLE),
    ],
    "AWS::Lambda::Function": [
        ("lambda:CreateFunction", FUNCTION),
        ("lambda:UpdateFunctionCode", FUNCTION),
        ("lambda:GetLayerVersion", f"{LAYER}:1"),
        ("s3:GetObject", f"{ASSETS}/code.zip"),
    ],
    "AWS::Lambda::LayerVersion": [
        ("lambda:PublishLayerVersion", LAYER),
        ("lambda:DeleteLayerVersion", f"{LAYER}:1"),
        ("s3:GetObject", f"{ASSETS}/layer.zip"),
    ],
    "AWS::Logs::LogGroup": [("logs:CreateLogGroup", ANY)],
}
NEEDS_NOTHING = {"AWS::CDK::Metadata"}

# What a grant on one of the stack's own resources names, by the resource's type.
EXAMPLE_ARNS = {
    "AWS::DynamoDB::GlobalTable": f"arn:aws:dynamodb:{REGION}:{ACCOUNT}:table/{NAME}",
    "AWS::S3::Bucket": f"arn:aws:s3:::{NAME.lower()}",
}

# These APIs have no regions; AWS reports such requests as coming from us-east-1.
GLOBAL_SERVICES = {"iam", "cloudfront", "route53"}


def _as_list(value) -> list:
    return value if isinstance(value, list) else [value]


def _conditions_met(statement: dict, request: dict[str, str]) -> bool:
    condition = statement.get("Condition", {})
    unknown = set(condition) - {"StringEquals", "StringLike"}
    assert not unknown, f"teach this test {unknown}"
    # As in IAM, a key missing from the request doesn't match.
    return all(
        key in request
        and any(
            fnmatchcase(request[key], wanted)
            if operator == "StringLike"
            else request[key] == wanted
            for wanted in _as_list(values)
        )
        for operator, keys in condition.items()
        for key, values in keys.items()
    )


def _matches(resource: str, patterns) -> bool:
    # ANY stands for an action that takes no resource ARN: only "*" grants it.
    if resource == ANY:
        return "*" in _as_list(patterns)
    return any(fnmatchcase(resource, pattern) for pattern in _as_list(patterns))


def allowed(
    action: str, resource: str, policy: dict = POLICY, boundary: str | None = None
) -> bool:
    """A small IAM evaluator for these policies' shape: Allow statements only. `boundary`
    is the permissions boundary of the role in the request."""
    is_global = action.split(":")[0] in GLOBAL_SERVICES
    request = {
        "aws:RequestedRegion": "us-east-1" if is_global else REGION,
        "iam:PassedToService": "lambda.amazonaws.com",
    }
    if boundary:
        request["iam:PermissionsBoundary"] = boundary
    for statement in policy["Statement"]:
        assert statement["Effect"] == "Allow", "teach this test about Deny"
        assert "NotResource" not in statement, "list what is allowed instead"
        if (
            any(
                fnmatchcase(action.lower(), pattern.lower())
                for pattern in _as_list(statement["Action"])
            )
            and _matches(resource, statement["Resource"])
            and _conditions_met(statement, request)
        ):
            return True
    return False


@pytest.fixture(scope="module", params=STAGES)
def stacks(request, tmp_path_factory) -> dict[str, dict]:
    """Every stack's template by name, from running app.py the way `cdk synth` does."""
    out = tmp_path_factory.mktemp("cdk.out")
    env = {
        **os.environ,
        "AWS_ACCOUNT_ID": ACCOUNT,
        "AWS_REGION": REGION,
        "AWS_STAGE": request.param,
        "CDK_OUTDIR": str(out),
        # The CDK CLI passes cdk.json's context like this: the bootstrap qualifier and
        # the feature flags change what the templates contain.
        "CDK_CONTEXT_JSON": json.dumps(CONTEXT),
    }
    subprocess.run([sys.executable, "app.py"], cwd=ROOT, env=env, check=True)

    manifest = json.loads((out / "manifest.json").read_text())
    return {
        name: json.loads((out / artifact["properties"]["templateFile"]).read_text())
        for name, artifact in manifest["artifacts"].items()
        if artifact["type"] == "aws:cloudformation:stack"
    }


def test_every_stack_is_named_after_the_project_and_stage(stacks, request):
    stage = request.node.callspec.params["stacks"].capitalize()

    assert stacks
    for name in stacks:
        assert name.startswith(STACK_PREFIX) and name.endswith(f"Stack-{stage}")


def test_every_stack_can_read_the_bootstrap_version(stacks):
    for name, template in stacks.items():
        parameter = template["Parameters"]["BootstrapVersion"]["Default"]
        arn = f"arn:aws:ssm:{REGION}:{ACCOUNT}:parameter{parameter}"
        assert allowed("ssm:GetParameters", arn), name


def test_the_policy_allows_every_resource_type(stacks):
    missing = []
    for name, template in stacks.items():
        types = {r["Type"] for r in template["Resources"].values()}
        for resource_type in sorted(types - NEEDS_NOTHING):
            if resource_type.startswith("Custom::"):
                continue  # runs as a Lambda function the stack already declares
            assert resource_type in REQUIRED, f"add {resource_type} to REQUIRED"
            missing += [
                f"{name}: {action} on {resource}"
                for action, resource in REQUIRED[resource_type]
                if not allowed(action, resource, boundary=BOUNDARY_ARN)
            ]
    assert not missing, "add to iam/cdkCFExecutionPolicy.json:\n" + "\n".join(missing)


def test_every_role_carries_the_boundary(stacks):
    roles = [
        (f"{name}/{logical_id}", resource["Properties"])
        for name, template in stacks.items()
        for logical_id, resource in template["Resources"].items()
        if resource["Type"] == "AWS::IAM::Role"
    ]
    assert roles
    for role, properties in roles:
        assert properties.get("PermissionsBoundary") == BOUNDARY_ARN, role
        # A chosen name wouldn't start with the stack's, which the policy needs.
        assert "RoleName" not in properties, role


@pytest.mark.parametrize(
    "action",
    [
        "iam:CreateRole",
        "iam:PutRolePolicy",
        "iam:AttachRolePolicy",
        "iam:PutRolePermissionsBoundary",
    ],
)
def test_roles_gain_permissions_only_under_the_boundary(action):
    assert allowed(action, ROLE, boundary=BOUNDARY_ARN)
    assert not allowed(action, ROLE)
    assert not allowed(action, ROLE, boundary=f"{IAM}:policy/Other")


@pytest.mark.parametrize(
    ("action", "resource"),
    [
        # Take the boundary off, or rewrite it or another policy.
        ("iam:DeleteRolePermissionsBoundary", ROLE),
        ("iam:CreatePolicyVersion", BOUNDARY_ARN),
        ("iam:SetDefaultPolicyVersion", BOUNDARY_ARN),
        ("iam:DeletePolicy", BOUNDARY_ARN),
        ("iam:CreatePolicyVersion", f"{IAM}:policy/{POLICY_NAME}"),
        # Take over a role this app didn't create.
        ("iam:UpdateAssumeRolePolicy", f"{IAM}:role/Admin"),
        ("iam:PassRole", f"{IAM}:role/Admin"),
        ("iam:PutRolePolicy", f"{IAM}:role/Admin"),
        ("iam:AttachRolePolicy", f"{IAM}:role/cdk-{QUALIFIER}-cfn-exec-role-x"),
        # Create an identity that has no boundary.
        ("iam:CreateUser", f"{IAM}:user/x"),
        ("iam:CreateAccessKey", f"{IAM}:user/x"),
        # Run code as another project's function or server, or change what is deployed.
        (
            "lambda:UpdateFunctionCode",
            f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:other",
        ),
        ("ssm:SendCommand", ANY),
        ("s3:PutObject", f"{ASSETS}/template.json"),
    ],
)
def test_a_deployment_cannot_make_itself_an_admin(action, resource):
    assert not allowed(action, resource, boundary=BOUNDARY_ARN)


@pytest.mark.parametrize(
    "action", ["iam:CreateRole", "iam:PassRole", "sts:AssumeRole", "lambda:*", "*"]
)
def test_the_boundary_leaves_no_way_out(action):
    assert not allowed(action, ANY, policy=BOUNDARY)
    assert not allowed(action, ROLE, policy=BOUNDARY)


def _example_arn(node, resources: dict) -> str:
    """An ARN for what a policy statement names: a literal, a resource's Arn, or a
    resource's Arn with a suffix."""
    if isinstance(node, str):
        return node
    if "Fn::GetAtt" in node:
        resource_type = resources[node["Fn::GetAtt"][0]]["Type"]
        assert resource_type in EXAMPLE_ARNS, f"add {resource_type} to EXAMPLE_ARNS"
        return EXAMPLE_ARNS[resource_type]
    assert set(node) == {"Fn::Join"}, f"teach this test {node}"
    separator, parts = node["Fn::Join"]
    return separator.join(_example_arn(part, resources) for part in parts)


def test_the_boundary_allows_what_the_roles_are_granted(stacks):
    """A role gets only what both its policies and the boundary allow, so a grant missing
    from the boundary would deploy and then fail when the function runs."""
    # What the one managed policy the roles use, AWSLambdaBasicExecutionRole, allows.
    needed = {
        ("every role", f"logs:{action}", ANY)
        for action in ("CreateLogGroup", "CreateLogStream", "PutLogEvents")
    }
    for name, template in stacks.items():
        resources = template["Resources"]
        for logical_id, resource in resources.items():
            properties = resource.get("Properties", {})
            if resource["Type"] == "AWS::IAM::Role":
                assert "Policies" not in properties, "teach this test inline policies"
                for managed in properties.get("ManagedPolicyArns", []):
                    assert "service-role/AWSLambdaBasicExecutionRole" in str(managed)
            if resource["Type"] == "AWS::IAM::Policy":
                needed |= {
                    (f"{name}/{logical_id}", action, _example_arn(arn, resources))
                    for statement in properties["PolicyDocument"]["Statement"]
                    if statement["Effect"] == "Allow"
                    for action in _as_list(statement["Action"])
                    for arn in _as_list(statement["Resource"])
                }
    missing = [n for n in sorted(needed) if not allowed(n[1], n[2], policy=BOUNDARY)]
    assert not missing, "add to iam/lambdaRoleBoundary.json:\n" + "\n".join(
        " ".join(n) for n in missing
    )

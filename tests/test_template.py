"""Tests for the cookiecutter template itself.

These assert the *generated* project is coherent — that identifiers were substituted
everywhere, that no Jinja syntax leaked through, and that validation rejects values AWS
would reject later. Baking is cheap; the expensive end-to-end check (task build && task
synth) is marked slow and skipped by default.
"""

import json
import re
import subprocess
import sys

import pytest


def test_bakes_with_defaults(cookies):
    result = cookies.bake()
    assert result.exception is None
    assert result.exit_code == 0
    assert result.project_path.is_dir()


def test_names_are_substituted_from_project_name(cookies):
    result = cookies.bake(extra_context={"project_name": "Geo Locator"})
    project = result.project_path

    assert project.name == "geo-locator"
    assert (project / "infrastructure" / "geo_locator_stack.py").is_file()

    stack = (project / "infrastructure" / "geo_locator_stack.py").read_text()
    assert "class GeoLocatorStack(Stack):" in stack
    assert "GeoLocatorConfig" in stack

    app = (project / "app.py").read_text()
    assert "from infrastructure.geo_locator_stack import GeoLocatorStack" in app


def test_lambda_name_drives_zip_construct_and_service(cookies):
    result = cookies.bake(extra_context={"lambda_name": "geo_lookup"})
    project = result.project_path

    stack = (project / "infrastructure").glob("*_stack.py").__next__().read_text()
    assert '"geo_lookup.zip"' in stack
    assert "GeoLookupLambda" in stack
    assert "geo_lookup_lambda = aws_lambda.Function(" in stack

    # The powertools service name derives from the same value, so it can't drift.
    assert '"GeoLookup"' in (project / "src" / "lambdas" / "index.py").read_text()
    assert "ZIP_NAME: geo_lookup.zip" in (project / "Taskfile.yml").read_text()


@pytest.mark.parametrize(
    ("architecture", "pip_platform", "cdk_architecture"),
    [
        ("arm64", "manylinux2014_aarch64", "ARM_64"),
        ("x86_64", "manylinux2014_x86_64", "X86_64"),
    ],
)
def test_architecture_is_consistent_between_layer_and_runtime(
    cookies, architecture, pip_platform, cdk_architecture
):
    """A mismatch here installs fine locally and fails at import inside Lambda."""
    result = cookies.bake(extra_context={"lambda_architecture": architecture})
    project = result.project_path

    assert f"LAMBDA_PLATFORM: {pip_platform}" in (project / "Taskfile.yml").read_text()
    stack = (project / "infrastructure").glob("*_stack.py").__next__().read_text()
    assert stack.count(f"aws_lambda.Architecture.{cdk_architecture}") == 2


def test_python_version_drives_the_cdk_runtime_enum(cookies):
    result = cookies.bake(extra_context={"python_version": "3.13"})
    project = result.project_path

    assert (project / ".python-version").read_text().strip() == "3.13"
    stack = (project / "infrastructure").glob("*_stack.py").__next__().read_text()
    assert stack.count("aws_lambda.Runtime.PYTHON_3_13") == 2
    assert 'LAMBDA_PYTHON_VERSION: "3.13"' in (project / "Taskfile.yml").read_text()


def test_task_go_templating_survives_generation(cookies):
    """Cookiecutter must not eat Task's own {{.VAR}} syntax."""
    taskfile = (cookies.bake().project_path / "Taskfile.yml").read_text()

    assert "{{.PYTHON}} -m pip install" in taskfile
    assert "mkdir -p {{.PACKAGES_DESTINATION}}" in taskfile
    assert "--platform {{.LAMBDA_PLATFORM}}" in taskfile
    assert "assets/{{.ZIP_NAME}}" in taskfile
    # The fences themselves must be consumed.
    assert "{% raw %}" not in taskfile


def test_bash_parameter_expansion_survives_generation(cookies):
    """'${#' opens a Jinja comment; without a fence this line vanishes silently."""
    script = (
        cookies.bake().project_path / "scripts" / "update-cf-execution-policy.sh"
    ).read_text()

    assert '"${#VERSION_IDS[@]}" -ge "$MAX_NON_DEFAULT_VERSIONS"' in script
    assert "{% raw %}" not in script


def test_github_expressions_survive_generation(cookies):
    project = cookies.bake().project_path
    workflow = (project / ".github" / "workflows" / "deploy.yml").read_text()

    assert workflow.startswith("# Checks every pull request")
    assert "role-to-assume: ${{ env.AWS_DEPLOY_ROLE_ARN }}" in workflow
    assert "raw" not in workflow


def test_no_aws_keys_are_asked_for(cookies):
    project = cookies.bake().project_path
    assert "ACCESS_KEY" not in (project / ".env.example").read_text()


def test_deploy_role_cannot_be_edited_by_a_deployment(cookies):
    """The execution policy can edit roles with the project's prefix, so not this one."""
    project = cookies.bake(extra_context={"project_name": "Geo Locator"}).project_path
    script = project / "scripts" / "create-github-deploy-role.sh"

    completed = subprocess.run(
        ["bash", script, "-R", "org/repo", "-n", "GeoLocatorDeploy"],
        capture_output=True,
        text=True,
    )
    assert completed.returncode != 0
    assert "can't start with GeoLocator" in completed.stderr


def test_no_unrendered_jinja_anywhere(cookies):
    """Catch leftover template syntax, not the word 'cookiecutter' in prose."""
    project = cookies.bake().project_path
    # '{{.VAR}}' is Task's syntax and legitimate, so match only a cookiecutter
    # reference or a Jinja statement/comment delimiter. '${#' is bash parameter
    # expansion, not a Jinja comment, so exclude it via the lookbehind.
    leftover = re.compile(r"\{\{\s*cookiecutter\.|\{%|(?<!\$)\{#")
    offenders = [
        path.relative_to(project)
        for path in project.rglob("*")
        # .git exists because the post-gen hook inits a repo; its blobs are copies.
        if path.is_file()
        and ".git" not in path.parts
        and leftover.search(path.read_text(errors="ignore"))
    ]
    assert not offenders, f"unrendered template syntax in: {offenders}"


def test_policy_names_match_between_scripts_app_and_policies(cookies):
    result = cookies.bake(extra_context={"project_name": "Geo Locator"})
    project = result.project_path

    policy = (project / "iam" / "cdkCFExecutionPolicy.json").read_text()
    bootstrap = (project / "scripts" / "cdk-bootstrap.sh").read_text()
    update = (project / "scripts" / "update-cf-execution-policy.sh").read_text()
    config = (project / "infrastructure" / "config.py").read_text()

    assert 'POLICY_NAME="cdkCFExecutionPolicyGeoLocator"' in bootstrap
    assert 'POLICY_NAME="cdkCFExecutionPolicyGeoLocator"' in update
    boundary = "GeoLocatorLambdaRoleBoundary"
    assert f'"arn:aws:iam::*:policy/{boundary}"' in policy
    assert f'BOUNDARY_NAME="{boundary}"' in bootstrap
    assert f'LAMBDA_ROLE_BOUNDARY_NAME = "{boundary}"' in config


def test_execution_policy_grants_iam_only_to_bounded_project_roles(cookies):
    """Otherwise a deployment could create an admin role and use it."""
    project = cookies.bake(extra_context={"project_name": "Geo Locator"}).project_path
    policy = json.loads((project / "iam" / "cdkCFExecutionPolicy.json").read_text())

    granting = {
        "iam:AttachRolePolicy",
        "iam:CreateRole",
        "iam:PutRolePermissionsBoundary",
        "iam:PutRolePolicy",
    }
    for statement in policy["Statement"]:
        assert "NotResource" not in statement and "NotAction" not in statement
        iam = {a for a in statement["Action"] if a.startswith(("iam:", "sts:", "*"))}
        if not iam:
            continue
        assert not any("*" in action for action in iam)
        assert not any("Policy" in a and "Role" not in a for a in iam)
        assert "iam:DeleteRolePermissionsBoundary" not in iam
        if iam != {"iam:CreateServiceLinkedRole"}:
            assert statement["Resource"] == "arn:aws:iam::*:role/GeoLocator*"
        if iam & granting:
            assert "iam:PermissionsBoundary" in statement["Condition"]["StringLike"]


def test_long_names_still_match_the_policies(cookies):
    """CloudFormation shortens the stack name in the names it generates."""
    context = {"project_name": "Customer Notification Preferences"}
    project = cookies.bake(extra_context=context).project_path

    policy = (project / "iam" / "cdkCFExecutionPolicy.json").read_text()
    assert '"arn:aws:iam::*:role/CustomerNotification*"' in policy
    assert '"arn:aws:s3:::customernotification*"' in policy


def test_scripts_are_executable(cookies):
    project = cookies.bake().project_path
    for script in (
        "cdk-bootstrap.sh",
        "create-github-deploy-role.sh",
        "update-cf-execution-policy.sh",
    ):
        import os

        assert os.access(project / "scripts" / script, os.X_OK), script


def test_env_is_seeded_but_not_committed(cookies):
    project = cookies.bake().project_path
    assert (project / ".env").is_file(), "Task's dotenv: directive needs .env to exist"
    assert ".env" in (project / ".gitignore").read_text()


@pytest.mark.parametrize(
    ("context", "reason"),
    [
        ({"project_name": "9 Lives"}, "module_name would start with a digit"),
        ({"bootstrap_qualifier": "waytoolongqualifier"}, "AWS caps this at 10 chars"),
        ({"aws_account_id": "123"}, "account IDs are 12 digits"),
        ({"class_prefix": "Cdk"}, "would cover the cdk-* bootstrap resources"),
        ({"class_prefix": "Geo_Locator"}, "stack names can't have underscores"),
        ({"python_version": "3"}, "needs a minor version to build PYTHON_3_x"),
    ],
)
def test_invalid_input_is_rejected(cookies, context, reason):
    result = cookies.bake(extra_context=context)
    assert result.exit_code != 0, f"should have been rejected: {reason}"


def _stack_name(project, stage):
    """The generated config's stack name; a stub dotenv keeps this free of installs."""
    code = (
        "import sys, types; "
        "sys.modules['dotenv'] = types.SimpleNamespace(load_dotenv=lambda: None); "
        "from infrastructure.config import GeoLocatorConfig as C; "
        "print(C.from_env().stack_name())"
    )
    env = {"AWS_STAGE": stage, "AWS_ACCOUNT_ID": "123456789012", "AWS_REGION": "x"}
    return subprocess.run(
        [sys.executable, "-c", code], cwd=project, env=env, capture_output=True, text=True
    )


def test_each_stage_has_its_own_stack(cookies):
    project = cookies.bake(extra_context={"project_name": "Geo Locator"}).project_path

    assert _stack_name(project, "").stdout.strip() == "GeoLocatorStack-Dev"
    assert _stack_name(project, "dev").stdout.strip() == "GeoLocatorStack-Dev"
    assert _stack_name(project, "prod").stdout.strip() == "GeoLocatorStack-Prod"
    assert "AWS_STAGE must be one of" in _stack_name(project, "Prod").stderr


@pytest.mark.slow
def test_generated_project_builds_and_synths(cookies):
    """The real check. Requires network, node, and the cdk CLI; opt in with -m slow."""
    project = cookies.bake(extra_context={"project_name": "Geo Locator"}).project_path

    # Linting and building only share the install, which Task runs once for both.
    for command in (
        ["task", "--parallel", "lint", "build"],
        ["task", "test"],
        ["task", "synth"],
    ):
        completed = subprocess.run(command, cwd=project, capture_output=True, text=True)
        output = completed.stdout + completed.stderr
        assert completed.returncode == 0, f"{command} failed:\n{output}"
        assert "skipped" not in output, f"{command} skipped tests:\n{output}"

    assert (project / "cdk.out" / "GeoLocatorStack-Dev.template.json").is_file()

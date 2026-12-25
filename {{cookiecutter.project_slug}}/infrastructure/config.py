import os
from dataclasses import dataclass

from dotenv import load_dotenv

# Import-time side effect: .env must be loaded before any from_env() call,
# including when this module is imported only for the type.
load_dotenv()

# Every stack's name starts with this, and so do the names CloudFormation generates for the
# stack's resources. The policies in iam/ rely on it to tell this project's apart.
STACK_PREFIX = "{{ cookiecutter.class_prefix }}"

# The most any role in the app can do, whatever its own policies say. An administrator
# publishes it from iam/lambdaRoleBoundary.json, and iam/cdkCFExecutionPolicy.json refuses
# to create a role without it.
LAMBDA_ROLE_BOUNDARY_NAME = "{{ cookiecutter.__role_boundary_name }}"

# Each stage is its own set of stacks: "dev" is deployed from a developer's machine,
# "prod" by CI.
STAGES = ("dev", "prod")


@dataclass(frozen=True)
class {{ cookiecutter.class_prefix }}Config:
    stage: str
    log_level: str
    account: str
    region: str

    def stack_name(self, name: str = "") -> str:
        """The stage's own name for a stack, e.g. {{ cookiecutter.class_prefix }}Stack-Prod.

        Pass a name to tell a second stack apart: "Auth" gives <prefix>AuthStack-Prod.
        """
        return f"{STACK_PREFIX}{name}Stack-{self.stage.capitalize()}"

    @classmethod
    def from_env(cls) -> "{{ cookiecutter.class_prefix }}Config":
        stage = os.environ.get("AWS_STAGE") or "dev"
        # A typo would otherwise deploy a whole new set of stacks.
        if stage not in STAGES:
            raise ValueError(f"AWS_STAGE must be one of {STAGES}, got {stage!r}")
        return cls(
            stage=stage,
            log_level=os.environ.get("LOG_LEVEL", "INFO"),
            account=os.environ["AWS_ACCOUNT_ID"],
            region=os.environ["AWS_REGION"],
        )

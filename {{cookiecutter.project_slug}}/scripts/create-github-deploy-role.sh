#!/usr/bin/env bash
#
# create-github-deploy-role.sh
#
# Creates, or updates, the IAM role GitHub Actions deploys the CDK app with, so no AWS key
# has to be stored in GitHub.
#
# Each workflow run gets a short-lived token from GitHub saying which repository and branch
# it is for. AWS trusts GitHub's tokens through an OIDC provider, and this role accepts
# only the ones for one branch of one repository. Pull requests and other branches carry a
# different subject and are refused.
#
# The role's only permission is assuming the project's CDK bootstrap roles.
#
# Run this with administrator credentials, after cdk-bootstrap.sh has run with the same
# qualifier. It also needs the GitHub CLI, signed in, to read the repository's token
# format. It is safe to re-run.
#
# Usage:
#   ./create-github-deploy-role.sh -R OWNER/REPO [options]      (run with bash, not sh)
#
# Options:
#   -q QUALIFIER    CDK bootstrap qualifier of the project (default: {{ cookiecutter.bootstrap_qualifier }})
#   -R OWNER/REPO   GitHub repository that deploys (required)
#   -b BRANCH       The only branch that may deploy (default: main)
#   -n ROLE_NAME    Name of the IAM role (default: github-deploy-<REPO>)
#   -P PROFILE      AWS CLI profile to use (optional)
#   -h              Show this help
#
# Example:
#   ./create-github-deploy-role.sh -R your-org/{{ cookiecutter.project_slug }} -P <admin-profile>
#
set -euo pipefail

if [ -z "${BASH_VERSION:-}" ]; then
  exec bash "$0" "$@"
fi

QUALIFIER="{{ cookiecutter.bootstrap_qualifier }}"
REPO=""
BRANCH="main"
ROLE_NAME=""
PROFILE=""
RESOURCE_PREFIX="{{ cookiecutter.__resource_prefix }}"
INLINE_POLICY_NAME="AssumeCdkBootstrapRoles"
ISSUER="token.actions.githubusercontent.com"
AUDIENCE="sts.amazonaws.com"

usage() {
  sed -n '/^# Usage:/,/^set -euo/p' "$0" | sed 's/^# \{0,1\}//' | sed '$d'
  exit 0
}

log()  { printf '\033[1;34m[github-role]\033[0m %s\n' "$*"; }
err()  { printf '\033[1;31m[error]\033[0m %s\n' "$*" >&2; }
die()  { err "$*"; exit 1; }

while getopts "q:R:b:n:P:h" opt; do
  case "$opt" in
    q) QUALIFIER="$OPTARG" ;;
    R) REPO="$OPTARG" ;;
    b) BRANCH="$OPTARG" ;;
    n) ROLE_NAME="$OPTARG" ;;
    P) PROFILE="$OPTARG" ;;
    h) usage ;;
    *) die "Unknown option. Use -h for help." ;;
  esac
done

# Avoids empty-array expansion, which breaks under `set -u` on bash < 4.4.
awscli() {
  if [[ -n "$PROFILE" ]]; then
    command aws "$@" --profile "$PROFILE"
  else
    command aws "$@"
  fi
}

# ------------------------------------------------------------------
# Preflight checks
# ------------------------------------------------------------------
[[ "$REPO" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || die "Pass the repository as -R OWNER/REPO."
# IAM compares the subject exactly here, but a wildcard would still be a mistake.
[[ "$BRANCH" =~ ^[A-Za-z0-9_./-]+$ ]] || die "'$BRANCH' isn't a single branch name."
ROLE_NAME="${ROLE_NAME:-github-deploy-${REPO#*/}}"
[[ "$ROLE_NAME" =~ ^[A-Za-z0-9_+=,.@-]{1,64}$ ]] \
  || die "'$ROLE_NAME' isn't a valid role name (at most 64 characters). Pass a shorter one with -n."
# The CloudFormation execution role can edit roles with this prefix, and must not be able
# to edit the one that deploys it.
[[ "$ROLE_NAME" != "$RESOURCE_PREFIX"* ]] \
  || die "The role's name can't start with $RESOURCE_PREFIX. Pass another one with -n."

command aws --version >/dev/null 2>&1 \
  || die "AWS CLI not found, or found but not executable. Check 'aws --version'."
command gh --version >/dev/null 2>&1 || die "GitHub CLI not found. Install it, then run 'gh auth login'."

ACCOUNT_ID="$(awscli sts get-caller-identity --query "Account" --output text)" \
  || die "Could not determine the AWS account. Are your credentials configured?"

# Asked for rather than built from OWNER/REPO: newer repositories have numeric ids in it
# (repo:owner@123/repo@456), and one without them would never match.
SUBJECT_PREFIX="$(gh api "repos/${REPO}/actions/oidc/customization/sub" \
  --jq 'if .use_default then .sub_claim_prefix // "" else "" end')" \
  || die "Could not read $REPO's OIDC settings. Is 'gh' signed in to an account that administers it?"
[[ "$SUBJECT_PREFIX" == repo:* ]] \
  || die "$REPO uses a customized OIDC subject, which this script doesn't support."
SUBJECT="${SUBJECT_PREFIX}:ref:refs/heads/${BRANCH}"

PROVIDER_ARN="arn:aws:iam::${ACCOUNT_ID}:oidc-provider/${ISSUER}"
ROLE_ARN="arn:aws:iam::${ACCOUNT_ID}:role/${ROLE_NAME}"

log "Account:      $ACCOUNT_ID"
log "Qualifier:    $QUALIFIER"
log "Role name:    $ROLE_NAME"
log "Trusts:       $SUBJECT"

# ------------------------------------------------------------------
# GitHub's OIDC provider: one per account, shared by every project
# ------------------------------------------------------------------
# stderr is captured rather than discarded so a missing provider can be told apart from an
# unreadable one.
if CLIENT_IDS="$(awscli iam get-open-id-connect-provider \
     --open-id-connect-provider-arn "$PROVIDER_ARN" \
     --query "ClientIDList" --output text 2>&1)"; then
  log "GitHub's OIDC provider exists."
  if ! grep -qwF "$AUDIENCE" <<<"$CLIENT_IDS"; then
    log "Adding the audience $AUDIENCE to it..."
    awscli iam add-client-id-to-open-id-connect-provider \
      --open-id-connect-provider-arn "$PROVIDER_ARN" --client-id "$AUDIENCE"
  fi
elif [[ "$CLIENT_IDS" == *NoSuchEntity* ]]; then
  log "Creating GitHub's OIDC provider..."
  awscli iam create-open-id-connect-provider \
    --url "https://${ISSUER}" --client-id-list "$AUDIENCE" >/dev/null
else
  die "Could not read $PROVIDER_ARN:
$CLIENT_IDS"
fi

# ------------------------------------------------------------------
# The role: who may use it
# ------------------------------------------------------------------
TRUST_POLICY="$(cat <<JSON
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Principal": { "Federated": "${PROVIDER_ARN}" },
      "Action": "sts:AssumeRoleWithWebIdentity",
      "Condition": {
        "StringEquals": {
          "${ISSUER}:aud": "${AUDIENCE}",
          "${ISSUER}:sub": "${SUBJECT}"
        }
      }
    }
  ]
}
JSON
)"

if GET_ROLE_OUTPUT="$(awscli iam get-role --role-name "$ROLE_NAME" 2>&1)"; then
  log "Role exists - updating who can assume it."
  awscli iam update-assume-role-policy \
    --role-name "$ROLE_NAME" --policy-document "$TRUST_POLICY"
elif [[ "$GET_ROLE_OUTPUT" == *NoSuchEntity* ]]; then
  log "Creating IAM role $ROLE_NAME..."
  awscli iam create-role \
    --role-name "$ROLE_NAME" \
    --description "Deploys ${REPO} (${BRANCH}) from GitHub Actions" \
    --assume-role-policy-document "$TRUST_POLICY" \
    --tags "Key=cdk-qualifier,Value=$QUALIFIER" >/dev/null
else
  die "Could not read role $ROLE_NAME:
$GET_ROLE_OUTPUT"
fi

# ------------------------------------------------------------------
# The role: what it may do
# ------------------------------------------------------------------
# The hyphen after the qualifier keeps `{{ cookiecutter.bootstrap_qualifier }}` from also matching a `{{ cookiecutter.bootstrap_qualifier }}2` project.
awscli iam put-role-policy \
  --role-name "$ROLE_NAME" \
  --policy-name "$INLINE_POLICY_NAME" \
  --policy-document "$(cat <<JSON
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "AssumeCdkBootstrapRoles",
      "Effect": "Allow",
      "Action": "sts:AssumeRole",
      "Resource": "arn:aws:iam::${ACCOUNT_ID}:role/cdk-${QUALIFIER}-*"
    }
  ]
}
JSON
)"

log "Done. Tell the workflow which role to use:"
printf '\n  gh variable set AWS_DEPLOY_ROLE_ARN -R %s --body %s\n\n' "$REPO" "$ROLE_ARN"

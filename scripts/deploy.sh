#!/usr/bin/env bash
set -euo pipefail
export AWS_DEFAULT_REGION="${REGION:-us-east-1}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
echo "acting as: $(aws sts get-caller-identity --query Arn --output text)  region: $AWS_DEFAULT_REGION"
ROLE=(); [[ -n "${CFN_ROLE_ARN:-}" ]] && ROLE=(--role-arn "$CFN_ROLE_ARN")

fresh_stack() {
  local name="$1" st
  st=$(aws cloudformation describe-stacks --stack-name "$name" --query 'Stacks[0].StackStatus' --output text 2>/dev/null || true)
  if [[ "$st" == "ROLLBACK_COMPLETE" ]]; then
    echo "!! $name is ROLLBACK_COMPLETE (an earlier create failed). Failed events:"
    aws cloudformation describe-stack-events --stack-name "$name" \
      --query "StackEvents[?contains(ResourceStatus,'FAILED')].[LogicalResourceId,ResourceStatusReason]" --output text || true
    echo "!! deleting it before retrying"
    aws cloudformation delete-stack --stack-name "$name" ${ROLE[@]+"${ROLE[@]}"}
    aws cloudformation wait stack-delete-complete --stack-name "$name"
  fi
}

auth_secret() {
  local file="${KV_SECRET_FILE:-$HOME/.kv/auth-secret}"
  if [[ -n "${AUTH_SECRET:-}" ]]; then printf '%s' "$AUTH_SECRET"; return; fi
  if [[ -n "${CI:-}" ]]; then echo "set the AUTH_SECRET repository secret" >&2; exit 1; fi
  if [[ ! -s "$file" ]]; then
    mkdir -p "$(dirname "$file")"
    (umask 077; openssl rand -hex 32 > "$file")
  fi
  cat "$file"
}

case "${1:-network}" in
  network)
    fresh_stack kv-network-static
    aws cloudformation deploy --stack-name kv-network-static \
      --template-file "$ROOT/infra/cfn/network-static.yaml" \
      --parameter-overrides EnableNatGateway="${EnableNatGateway:-false}" \
      --no-fail-on-empty-changeset ${ROLE[@]+"${ROLE[@]}"} ;;
  iam)
    : "${TRUSTED_ACCOUNT_ID:?set TRUSTED_ACCOUNT_ID=<12 digits>}"
    fresh_stack kv-iam-readonly
    aws cloudformation deploy --stack-name kv-iam-readonly \
      --template-file "$ROOT/infra/cfn/iam-readonly.yaml" \
      --parameter-overrides TrustedAccountId="$TRUSTED_ACCOUNT_ID" \
      --capabilities CAPABILITY_NAMED_IAM --no-fail-on-empty-changeset ${ROLE[@]+"${ROLE[@]}"} ;;
  artifacts)
    fresh_stack kv-artifacts-static
    aws cloudformation deploy --stack-name kv-artifacts-static \
      --template-file "$ROOT/infra/cfn/artifacts-static.yaml" \
      --no-fail-on-empty-changeset ${ROLE[@]+"${ROLE[@]}"} ;;
  app)
    : "${ALLOWED_CIDR:?set ALLOWED_CIDR=<your public ip>/32}"
    command -v docker >/dev/null || { echo "docker is required to build the image (install Docker Desktop, or deploy through the pipeline)"; exit 1; }
    fresh_stack kv-app-dynamic
    BUCKET=$(aws cloudformation describe-stacks --stack-name kv-artifacts-static \
      --query "Stacks[0].Outputs[?OutputKey=='BucketName'].OutputValue" --output text)
    VERSION="$(git -C "$ROOT" rev-parse --short HEAD 2>/dev/null || date +%s)"
    # The instances are x86_64. --platform matters on an Apple Silicon Mac, which would build arm64 by default.
    docker build --platform linux/amd64 -t "kv-app:$VERSION" "$ROOT"
    TARBALL="$(mktemp -d)/kv-image-$VERSION.tgz"
    docker save "kv-app:$VERSION" | gzip > "$TARBALL"
    aws s3 cp "$TARBALL" "s3://$BUCKET/images/$VERSION.tgz" --only-show-errors
    # Instances have no IAM role (the sandbox forbids creating one) and no internet access to a registry,
    # so they download the image with a pre-signed S3 URL and run `docker load`.
    URL=$(aws s3 presign "s3://$BUCKET/images/$VERSION.tgz" --expires-in 43200)
    OVERRIDES=(ImageUrl="$URL" Version="$VERSION" AllowedCidr="$ALLOWED_CIDR" EnableLoadGen="${ENABLE_LOADGEN:-false}"
               ReadQuorum="${READ_QUORUM:-2}" WriteQuorum="${WRITE_QUORUM:-2}" CacheMaxEntries="${CACHE_MAX_ENTRIES:-0}" CacheTtlSeconds="${CACHE_TTL_SECONDS:-5}" RateLimitRps="${RATE_LIMIT_RPS:-0}" RateLimitBurst="${RATE_LIMIT_BURST:-0}" AuthSecret="$(auth_secret)")
    [[ -n "${KEY_NAME:-}" ]] && OVERRIDES+=(KeyName="$KEY_NAME")
    aws cloudformation deploy --stack-name kv-app-dynamic \
      --template-file "$ROOT/infra/cfn/app-dynamic.yaml" \
      --parameter-overrides "${OVERRIDES[@]}" \
      --no-fail-on-empty-changeset ${ROLE[@]+"${ROLE[@]}"}
    aws cloudformation describe-stacks --stack-name kv-app-dynamic \
      --query 'Stacks[0].Outputs[].[OutputKey,OutputValue]' --output text ;;
  token)
    shift
    AUTH_SECRET="$(auth_secret)" python3 "$ROOT/scripts/mint_token.py" "$@" ;;
  *) echo "usage: $0 [network|iam|artifacts|app|token --profile <name> [--tables t1,t2] [--ttl seconds] [--rps n] [--burst n]]"; exit 2 ;;
esac

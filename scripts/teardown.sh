#!/usr/bin/env bash
set -euo pipefail
export AWS_DEFAULT_REGION="${REGION:-us-east-1}"
echo "acting as: $(aws sts get-caller-identity --query Arn --output text)  region: $AWS_DEFAULT_REGION"
ROLE=(); [[ -n "${CFN_ROLE_ARN:-}" ]] && ROLE=(--role-arn "$CFN_ROLE_ARN")
delete(){ aws cloudformation delete-stack --stack-name "$1" ${ROLE[@]+"${ROLE[@]}"}
          aws cloudformation wait stack-delete-complete --stack-name "$1"; echo "deleted $1"; }
# Order matters (ADR-0002): the dynamic stack first, the network last.
# The artifact bucket stack is kept on purpose (DeletionPolicy Retain, not safe to recreate).
case "${1:-all}" in
  app)     delete kv-app-dynamic ;;
  network) delete kv-network-static ;;
  all)     delete kv-app-dynamic; delete kv-network-static ;;
  *) echo "usage: $0 [app|network|all]"; exit 2 ;;
esac

#!/usr/bin/env bash
set -euo pipefail

# Sync static files to S3 with must-revalidate headers and optionally bust CloudFront cache.
# Usage: BEERCULATOR_BUCKET=my-bucket BEERCULATOR_DOMAIN=example.com ./deploy.sh

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BUCKET="${BEERCULATOR_BUCKET:?Set BEERCULATOR_BUCKET to the target S3 bucket}"
DOMAIN="${BEERCULATOR_DOMAIN:-${BUCKET}}"
DIST_ID="${BEERCULATOR_CF_ID:-}"

export AWS_PAGER=""

python3 "${SCRIPT_DIR}/../../scripts/check_tokens.py"

aws s3 sync "${SCRIPT_DIR}/" "s3://${BUCKET}/" \
  --delete \
  --exclude "deploy.sh" \
  --exclude ".DS_Store" \
  --cache-control "public, max-age=0, must-revalidate"

if [[ -z "${DIST_ID}" ]]; then
  DIST_ID="$(aws cloudfront list-distributions \
    --query "DistributionList.Items[?Aliases.Items && contains(Aliases.Items, '${DOMAIN}')].Id | [0]" \
    --output text)"
fi

if [[ -n "${DIST_ID}" && "${DIST_ID}" != "None" ]]; then
  INV_ID="$(aws cloudfront create-invalidation \
    --distribution-id "${DIST_ID}" \
    --paths "/*" \
    --query "Invalidation.Id" \
    --output text)"
  echo "Synced s3://${BUCKET}/ and invalidated CloudFront ${DIST_ID} (${INV_ID})"
else
  echo "Synced s3://${BUCKET}/ (no CloudFront distribution found for ${DOMAIN})"
fi

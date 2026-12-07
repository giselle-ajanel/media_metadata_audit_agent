#!/usr/bin/env bash
# Build the image, push it to ECR, store the Gemini key, and apply the Terraform.
# Run from anywhere:  ./cloud/deploy.sh        Tear down:  ./cloud/deploy.sh destroy
set -euo pipefail
cd "$(dirname "$0")/.."
TF="terraform -chdir=cloud/terraform"
REGION="${AWS_REGION:-us-east-2}"
PROJECT="media-audit-agent"
PARAM="/media-audit-agent/gemini-api-key"

# Sign in once with:  aws login --profile media-audit --region us-east-2
# Terraform and Docker get that sign-in as short-lived environment credentials.
export AWS_PROFILE="${AWS_PROFILE:-media-audit}" AWS_REGION="$REGION"
eval "$(aws configure export-credentials --format env)"

$TF init -input=false -upgrade >/dev/null

if [[ "${1:-}" == "destroy" ]]; then
  $TF destroy -auto-approve -var image_digest=none
  aws ssm delete-parameter --region "$REGION" --name "$PARAM" 2>/dev/null || true
  exit 0
fi

# 1. The Gemini key goes to Parameter Store as an encrypted SecureString, read from .env without printing it.
KEY="$(grep -E '^GEMINI_API_KEY=' .env | cut -d= -f2- | tr -d '"'"'"'')"
[[ -n "$KEY" ]] || { echo "GEMINI_API_KEY missing from .env"; exit 1; }
aws ssm put-parameter --region "$REGION" --name "$PARAM" --type SecureString \
  --value "$KEY" --overwrite >/dev/null
unset KEY

# 2. The container registry first, so there's somewhere to push.
$TF apply -auto-approve -input=false -target=aws_ecr_repository.agent -var image_digest=none >/dev/null
ACCOUNT="$(aws sts get-caller-identity --query Account --output text)"
REPO="$ACCOUNT.dkr.ecr.$REGION.amazonaws.com/$PROJECT"

# 3. Build for Lambda's arm64 and push.
aws ecr get-login-password --region "$REGION" | docker login --username AWS --password-stdin "$ACCOUNT.dkr.ecr.$REGION.amazonaws.com" >/dev/null
docker build --platform linux/arm64 --provenance=false -f cloud/Dockerfile -t "$REPO:latest" .
docker push "$REPO:latest" >/dev/null
DIGEST="$(aws ecr describe-images --region "$REGION" --repository-name "$PROJECT" \
  --image-ids imageTag=latest --query 'imageDetails[0].imageDigest' --output text)"

# 4. Everything else.
$TF apply -auto-approve -input=false -var image_digest="$DIGEST"

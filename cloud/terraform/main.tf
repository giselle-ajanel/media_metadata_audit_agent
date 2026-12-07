terraform {
  required_version = ">= 1.6"
  required_providers {
    aws = { source = "hashicorp/aws", version = "~> 6.0" }
  }
}

provider "aws" {
  region = var.region
  default_tags { tags = { project = var.project } }
}

data "aws_caller_identity" "me" {}
data "aws_region" "current" {}

locals {
  data_dir = "${path.module}/../../data"
  data_files = ["system_a_bands.csv", "system_a_memberships.csv", "system_a_provenance.csv",
  "system_b_bands.csv", "system_b_memberships.csv"]
  param_arn = "arn:aws:ssm:${var.region}:${data.aws_caller_identity.me.account_id}:parameter${var.gemini_key_param}"
}

# ---------- storage: data in, reports out ----------

resource "aws_s3_bucket" "data" {
  bucket        = "${var.project}-${data.aws_caller_identity.me.account_id}"
  force_destroy = true
}

resource "aws_s3_bucket_public_access_block" "data" {
  bucket                  = aws_s3_bucket.data.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# The two systems of record. The answer key never leaves the laptop.
resource "aws_s3_object" "data" {
  for_each = toset(local.data_files)
  bucket   = aws_s3_bucket.data.id
  key      = "data/${each.value}"
  source   = "${local.data_dir}/${each.value}"
  etag     = filemd5("${local.data_dir}/${each.value}")
}

resource "aws_dynamodb_table" "proposals" {
  name         = "${var.project}-proposals"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "issue_id"
  attribute {
    name = "issue_id"
    type = "S"
  }
}

resource "aws_dynamodb_table" "audit" {
  name         = "${var.project}-audit-log"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "issue_id"
  range_key    = "timestamp"
  attribute {
    name = "issue_id"
    type = "S"
  }
  attribute {
    name = "timestamp"
    type = "S"
  }
  point_in_time_recovery { enabled = true }
}

# ---------- the function ----------

resource "aws_ecr_repository" "agent" {
  name                 = var.project
  force_delete         = true
  image_tag_mutability = "MUTABLE"
}

resource "aws_ecr_lifecycle_policy" "agent" {
  repository = aws_ecr_repository.agent.name
  policy = jsonencode({ rules = [{
    rulePriority = 1, description = "keep the last 3 images"
    selection    = { tagStatus = "any", countType = "imageCountMoreThan", countNumber = 3 }
    action       = { type = "expire" }
  }] })
}

resource "aws_cloudwatch_log_group" "agent" {
  name              = "/aws/lambda/${var.project}"
  retention_in_days = 14
}

resource "aws_iam_role" "agent" {
  name = "${var.project}-lambda"
  assume_role_policy = jsonencode({ Version = "2012-10-17", Statement = [{
    Effect = "Allow", Action = "sts:AssumeRole", Principal = { Service = "lambda.amazonaws.com" }
  }] })
}

# Least privilege: read the data, write reports, add proposals, and only ever ADD audit entries.
resource "aws_iam_role_policy" "agent" {
  role = aws_iam_role.agent.id
  policy = jsonencode({ Version = "2012-10-17", Statement = [
    { Effect = "Allow", Action = ["logs:CreateLogStream", "logs:PutLogEvents"],
    Resource = "${aws_cloudwatch_log_group.agent.arn}:*" },
    { Effect = "Allow", Action = "s3:GetObject", Resource = "${aws_s3_bucket.data.arn}/data/*" },
    { Effect = "Allow", Action = "s3:PutObject", Resource = "${aws_s3_bucket.data.arn}/reports/*" },
    { Effect = "Allow", Action = ["dynamodb:Scan", "dynamodb:GetItem", "dynamodb:PutItem"],
    Resource = aws_dynamodb_table.proposals.arn },
    { Effect = "Allow", Action = "dynamodb:PutItem", Resource = aws_dynamodb_table.audit.arn },
    { Effect = "Allow", Action = "ssm:GetParameter", Resource = local.param_arn },
    { Effect = "Allow", Action = "kms:Decrypt", Resource = "*",
    Condition = { StringEquals = { "kms:ViaService" = "ssm.${var.region}.amazonaws.com" } } },
  ] })
}

resource "aws_lambda_function" "agent" {
  function_name                  = var.project
  role                           = aws_iam_role.agent.arn
  package_type                   = "Image"
  image_uri                      = "${aws_ecr_repository.agent.repository_url}@${var.image_digest}"
  architectures                  = ["arm64"]
  memory_size                    = 1024
  timeout                        = 900
  reserved_concurrent_executions = var.reserved_concurrency
  environment {
    variables = {
      DATA_BUCKET      = aws_s3_bucket.data.id
      PROPOSALS_TABLE  = aws_dynamodb_table.proposals.name
      AUDIT_TABLE      = aws_dynamodb_table.audit.name
      GEMINI_KEY_PARAM = var.gemini_key_param
      AUDIT_BATCH_SIZE = tostring(var.batch_size)
    }
  }
  depends_on = [aws_cloudwatch_log_group.agent, aws_iam_role_policy.agent]
}

# ---------- nightly schedule ----------

resource "aws_iam_role" "scheduler" {
  name = "${var.project}-scheduler"
  assume_role_policy = jsonencode({ Version = "2012-10-17", Statement = [{
    Effect = "Allow", Action = "sts:AssumeRole", Principal = { Service = "scheduler.amazonaws.com" }
  }] })
}

resource "aws_iam_role_policy" "scheduler" {
  role = aws_iam_role.scheduler.id
  policy = jsonencode({ Version = "2012-10-17", Statement = [{
    Effect = "Allow", Action = "lambda:InvokeFunction", Resource = aws_lambda_function.agent.arn
  }] })
}

resource "aws_scheduler_schedule" "nightly" {
  name                         = "${var.project}-nightly"
  schedule_expression          = var.schedule
  schedule_expression_timezone = "America/Los_Angeles"
  flexible_time_window { mode = "OFF" }
  target {
    arn      = aws_lambda_function.agent.arn
    role_arn = aws_iam_role.scheduler.arn
    input    = jsonencode({ source = "nightly-schedule" })
    retry_policy { maximum_retry_attempts = 0 }
  }
}

# ---------- HTTP API ----------

resource "aws_apigatewayv2_api" "api" {
  name          = var.project
  protocol_type = "HTTP"
}

resource "aws_apigatewayv2_integration" "agent" {
  api_id                 = aws_apigatewayv2_api.api.id
  integration_type       = "AWS_PROXY"
  integration_uri        = aws_lambda_function.agent.invoke_arn
  payload_format_version = "2.0"
  timeout_milliseconds   = 30000
}

resource "aws_apigatewayv2_route" "issues" {
  api_id             = aws_apigatewayv2_api.api.id
  route_key          = "GET /issues"
  target             = "integrations/${aws_apigatewayv2_integration.agent.id}"
  authorization_type = "NONE"
}

resource "aws_apigatewayv2_route" "decisions" {
  api_id             = aws_apigatewayv2_api.api.id
  route_key          = "POST /decisions"
  target             = "integrations/${aws_apigatewayv2_integration.agent.id}"
  authorization_type = "AWS_IAM"
}

resource "aws_apigatewayv2_stage" "default" {
  api_id      = aws_apigatewayv2_api.api.id
  name        = "$default"
  auto_deploy = true
  default_route_settings {
    throttling_burst_limit = 10
    throttling_rate_limit  = 5
  }
}

resource "aws_lambda_permission" "api" {
  statement_id  = "AllowApiGateway"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.agent.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.api.execution_arn}/*/*"
}

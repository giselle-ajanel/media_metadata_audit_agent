output "api_url" { value = aws_apigatewayv2_api.api.api_endpoint }
output "function_name" { value = aws_lambda_function.agent.function_name }
output "bucket" { value = aws_s3_bucket.data.id }
output "audit_table" { value = aws_dynamodb_table.audit.name }

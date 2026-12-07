variable "region" {
  type    = string
  default = "us-east-2"
}

variable "project" {
  type    = string
  default = "media-audit-agent"
}

variable "image_digest" {
  description = "sha256 digest of the image deploy.sh pushed to ECR"
  type        = string
}

variable "gemini_key_param" {
  description = "SSM Parameter Store name of the Gemini key (a SecureString deploy.sh writes; kept out of Terraform state)"
  type        = string
  default     = "/media-audit-agent/gemini-api-key"
}

variable "batch_size" {
  description = "Issues the agent investigates per nightly run (the Gemini free tier allows about 500 requests a day)"
  type        = number
  default     = 10
}

variable "schedule" {
  description = "When the nightly audit runs, Pacific time"
  type        = string
  default     = "cron(0 2 * * ? *)"
}

variable "reserved_concurrency" {
  description = "-1 for no limit; 1 keeps two audits from overlapping if the account's concurrency quota allows reserving it"
  type        = number
  default     = -1
}

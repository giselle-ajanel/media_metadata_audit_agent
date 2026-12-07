# Lambda container image for the audit agent. Build from the repo root:
#   docker build --platform linux/arm64 -f cloud/Dockerfile -t media-audit-agent .
FROM public.ecr.aws/lambda/python:3.13

COPY cloud/requirements.txt ${LAMBDA_TASK_ROOT}/
RUN pip install --no-cache-dir -r ${LAMBDA_TASK_ROOT}/requirements.txt

# Only the code the audit needs: no data, answer key, review app, or .env.
COPY config.py rules.py tools.py agent.py ${LAMBDA_TASK_ROOT}/
COPY cloud/handler.py ${LAMBDA_TASK_ROOT}/

# Logs reach CloudWatch as they happen, not when the run ends.
ENV PYTHONUNBUFFERED=1

CMD ["handler.lambda_handler"]

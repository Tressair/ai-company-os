# Sandbox image for running tests of code written by the Developer agent.
# Built once with network access; containers from it run with --network none.
#   docker build -t aico-testrunner:1 infra/testrunner
FROM python:3.12-slim
RUN pip install --no-cache-dir "pytest==8.*" \
 && useradd --create-home --uid 10001 runner
USER runner
WORKDIR /work
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

# Image for the Milestone 5 processes (api, worker, scheduler, health). Built from services/api.
# The code sits at the same place as in the repository (/srv/aico/services/api) so that
# app/config.py finds the project root (/srv/aico) exactly as it does on the PC.
#   docker compose -f docker-compose.yml -f infra/milestone5/compose.yml build
FROM python:3.12-slim
RUN pip install --no-cache-dir "uv==0.11.*" \
 && useradd --create-home --uid 10002 aico
WORKDIR /srv/aico/services/api
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project \
 && chown -R aico /srv/aico
COPY app ./app
COPY migrations ./migrations
COPY alembic.ini ./
USER aico
ENV PATH="/srv/aico/services/api/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
CMD ["python", "-m", "app.job_scheduler", "--check"]

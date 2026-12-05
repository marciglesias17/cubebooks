# Backend image: FastAPI API + arq worker (same image, different command).
FROM python:3.15-slim-trixie AS base

# WeasyPrint system libraries (pango/cairo) + build tools for native wheels
RUN apt-get update && apt-get install -y --no-install-recommends \
    libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 \
    libffi8 libjpeg62-turbo zlib1g fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /usr/local/bin/uv

WORKDIR /srv
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app
COPY scripts ./scripts

ENV PATH="/srv/.venv/bin:$PATH"
EXPOSE 8000

# API by default; the worker service overrides the command
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

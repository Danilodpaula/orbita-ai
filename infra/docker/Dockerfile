FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

RUN apt-get update \
    && apt-get install --no-install-recommends --yes ffmpeg fonts-dejavu-core fonts-montserrat \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir "uv>=0.11,<1"

COPY pyproject.toml README.md ./
COPY apps ./apps
COPY packages ./packages
COPY configs ./configs

RUN uv sync --no-dev

RUN useradd --create-home --uid 10001 orbita \
    && chown -R orbita:orbita /app

USER orbita

CMD ["python", "-m", "apps.api.main"]

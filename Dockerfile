FROM python:3.12-slim

WORKDIR /srv

ENV PIP_NO_CACHE_DIR=1 \
    PAPER_DB_PATH=/data/papers.db

COPY pyproject.toml README.md ./
COPY app ./app

RUN pip install --no-cache-dir .

RUN useradd --create-home appuser \
    && mkdir -p /data \
    && chown appuser /data

USER appuser

EXPOSE 8824

CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8824"]
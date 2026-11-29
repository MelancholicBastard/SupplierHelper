FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS builder

WORKDIR /build
ENV POETRY_NO_INTERACTION=1 \
    POETRY_VIRTUALENVS_IN_PROJECT=true \
    POETRY_CACHE_DIR=/tmp/poetry-cache

COPY pyproject.toml poetry.lock ./
RUN pip install --no-cache-dir --disable-pip-version-check poetry==2.5.2 \
    && poetry sync --only main --no-root \
    && rm -rf /root/.cache/pip /tmp/poetry-cache
RUN rm -rf /build/.venv/lib/python3.12/site-packages/pip \
    /build/.venv/lib/python3.12/site-packages/pip-*.dist-info \
    /build/.venv/lib/python3.12/site-packages/pip-*.virtualenv \
    /build/.venv/bin/pip*

FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SUPPLIER_DATA_DIR=/data \
    PATH=/opt/venv/bin:$PATH

WORKDIR /app

COPY --from=builder /build/.venv /opt/venv
RUN groupadd --system supplier \
    && useradd --system --gid supplier --home-dir /nonexistent --shell /usr/sbin/nologin supplier \
    && mkdir -p /data \
    && chown supplier:supplier /data

COPY --chown=supplier:supplier pyproject.toml README.md ./
COPY --chown=supplier:supplier supplier ./supplier
COPY --chown=supplier:supplier schemas ./schemas

USER supplier:supplier
EXPOSE 8000
STOPSIGNAL SIGTERM

CMD ["python", "-m", "uvicorn", "supplier.http.app:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]

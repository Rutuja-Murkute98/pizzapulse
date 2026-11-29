# PizzaPulse web app (Flask + LangGraph agent) served by gunicorn.
# Secrets are never baked in: everything comes from environment variables at run time.
#
# Two stages: dependencies are installed into a virtualenv from requirements.lock (every package
# pinned and hash-checked), then only that virtualenv and the app code go into the runtime image.
# Regenerate the lock after changing requirements.txt:
#   uv pip compile requirements.txt --generate-hashes --python-version 3.13 \
#     --python-platform x86_64-manylinux_2_28 --no-header -o requirements.lock

FROM python:3.13-slim-bookworm AS deps

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN python -m venv /opt/venv
COPY requirements.lock ./
RUN /opt/venv/bin/pip install --require-hashes --no-deps --only-binary=:all: -r requirements.lock


FROM python:3.13-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH \
    PYTHONPATH=/app/src:/app

WORKDIR /app

RUN groupadd --system app \
    && useradd --system --gid app --home-dir /app --shell /usr/sbin/nologin app

COPY --from=deps /opt/venv /opt/venv
COPY src ./src
COPY data ./data
COPY db ./db
COPY gunicorn.conf.py ./

USER app
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD python -c "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).status == 200 else 1)"

CMD ["gunicorn", "--config", "gunicorn.conf.py", "pizzapulse.wsgi:app"]

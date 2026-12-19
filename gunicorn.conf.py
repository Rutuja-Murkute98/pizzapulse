"""gunicorn settings for the container (all overridable through environment variables).

Sizing: each worker opens its own connection pools, so keep
WEB_CONCURRENCY x DB_POOL_MAX_SIZE <= 20 (the CONNECTION LIMIT of each app role in db/roles.sql).
Rate limits are stored in Postgres (app.rate_limit_events), so they hold across all workers.
"""

import os

bind = f"0.0.0.0:{os.getenv('PORT', '8000')}"
workers = int(os.getenv("WEB_CONCURRENCY", "2"))
worker_class = "gthread"
threads = int(os.getenv("GUNICORN_THREADS", "8"))  # requests mostly wait on the LLM and DB

# A question can take several LLM calls plus retries; keep this above LLM_TIMEOUT_S x calls.
timeout = int(os.getenv("GUNICORN_TIMEOUT", "180"))
graceful_timeout = 30
keepalive = 5

# Recycle workers now and then to cap any slow memory growth.
max_requests = 1000
max_requests_jitter = 100

# The container filesystem is read-only; /dev/shm is writable and fast.
worker_tmp_dir = "/dev/shm"

access_log_format = "%(m)s %(U)s %(s)s %(L)s"
accesslog = "-"
errorlog = "-"
loglevel = os.getenv("LOG_LEVEL", "info").lower()
# Proxy headers are handled by Flask's ProxyFix (TRUST_PROXY_HOPS), not by gunicorn.
forwarded_allow_ips = os.getenv("FORWARDED_ALLOW_IPS", "127.0.0.1")

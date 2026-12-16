"""Run the development server: ``python run.py`` (reads .env; http://127.0.0.1:5000).

Production uses gunicorn instead (Phase 10): ``gunicorn "pizzapulse.web:create_app()"``.
"""

import logging
import os
import re
import sys
from io import StringIO
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
os.chdir(ROOT)

from dotenv import dotenv_values  # noqa: E402

# Keep the schema-owner credential out of the app process. It is for setup and backup commands;
# the web app only connects with the app and read-only roles.
for admin_key in ("POSTGRES_USER", "POSTGRES_PASSWORD", "PGUSER", "PGPASSWORD", "PGDATABASE"):
    os.environ.pop(admin_key, None)
env_lines = []
with (ROOT / ".env").open(encoding="utf-8") as env_file:
    for line in env_file:
        if re.match(
            r"^\s*(?:export\s+)?(?:POSTGRES_USER|POSTGRES_PASSWORD|PGUSER|PGPASSWORD|PGDATABASE)\s*=",
            line,
        ) or re.match(r"^\s*(?:export\s+)?(?:TEST_|PHASE2_)", line):
            continue
        env_lines.append(line)
for key, value in dotenv_values(stream=StringIO("".join(env_lines))).items():
    if value is not None:
        os.environ.setdefault(key, value)

from pizzapulse.config import load_settings  # noqa: E402
from pizzapulse.web import create_app  # noqa: E402

if __name__ == "__main__":
    settings = load_settings()
    logging.basicConfig(
        level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    port = int(os.getenv("FLASK_PORT", "5000"))
    create_app(settings).run(host="127.0.0.1", port=port, debug=False, threaded=True)

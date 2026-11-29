"""Run the development server: ``python run.py`` (reads .env; http://127.0.0.1:5000).

Production uses gunicorn instead (Phase 10): ``gunicorn "pizzapulse.web:create_app()"``.
"""

import logging
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
os.chdir(ROOT)

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

from pizzapulse.config import load_settings  # noqa: E402
from pizzapulse.web import create_app  # noqa: E402

if __name__ == "__main__":
    settings = load_settings()
    logging.basicConfig(
        level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    port = int(os.getenv("FLASK_PORT", "5000"))
    create_app(settings).run(host="127.0.0.1", port=port, debug=False, threaded=True)

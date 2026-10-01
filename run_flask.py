"""
Flask application entry point.

Run (development):
    python run_flask.py

Or via the Flask CLI:
    flask --app run_flask run --port 5000 --debug

The FastAPI backend (uvicorn backend.app.main:app --port 8000) is kept
running separately — see the note in the Phase 1 report about its role.
"""
from __future__ import annotations

import sys
from pathlib import Path

# Ensure the project root is on sys.path so that backend.* imports resolve
_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from flask_app import create_app  # noqa: E402

app = create_app()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=app.config.get("DEBUG", False))

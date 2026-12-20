"""Run with uvicorn scripts.mock_partner:app --host 127.0.0.1 --port 8011."""

import os

from app.integrations.sandbox import create_partner

_outcomes = os.getenv("MOCK_PARTNER_OUTCOMES", "").strip()
app = create_partner(tuple(map(int, _outcomes.split(","))) if _outcomes else ())

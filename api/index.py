"""Vercel serverless entrypoint.

Vercel's Python runtime serves the ASGI `app` exported from this file; the
rewrite in vercel.json sends every path here, and FastAPI routes it as usual.
"""

from app.main import app  # noqa: F401

"""Vercel entrypoint. Vercel looks for `app` in index.py before main.py, which is the old unprotected API."""
from customer_app import app

__all__ = ["app"]

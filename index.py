"""Vercel deployment entry point. Use the canonical deployment host for MCP checks."""

import os

from app.core.settings import Settings
from app.main import create_app

config = {"internal_mcp": True}
if os.getenv("VERCEL_ENV") == "preview":
    config["public_origin"] = "https://" + os.environ["VERCEL_URL"]
    # Never silently fall back to the production database in a preview.
    config["database_url"] = os.environ["PREVIEW_DATABASE_URL"]
elif os.getenv("VERCEL_ENV") == "production" and not os.getenv("PUBLIC_ORIGIN"):
    config["public_origin"] = "https://" + os.environ["VERCEL_PROJECT_PRODUCTION_URL"]

app = create_app(Settings(**config))

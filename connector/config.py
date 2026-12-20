"""Settings from environment variables. See .env.example."""

import os


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, "").strip() or default


PUBLIC_URL = env("PUBLIC_URL", "http://localhost:8000").rstrip("/")
PORT = int(env("PORT", "8000"))
COMPANY = env("COMPANY", "Pellmere Supply")
DATABASE_URL = env("DATABASE_URL")
ERP_DATABASE_URL = env("ERP_DATABASE_URL")

# Which web addresses may finish a sign-in. Claude uses the first two, Claude Code uses localhost.
REDIRECTS = env("ALLOWED_REDIRECTS", "https://claude.ai/api/mcp/auth_callback https://claude.com/api/mcp/auth_callback").split()

CALLS_PER_MINUTE = int(env("CALLS_PER_MINUTE", "60"))
CHANGES_PER_DAY = int(env("CHANGES_PER_DAY", "30"))
MAX_ROWS = 50
CHANGE_HOURS = 24
ACCESS_SECONDS = 3600
REFRESH_DAYS = 30

GOOGLE_KEY_FILE = env("GOOGLE_KEY_FILE")
SHEET_ID = env("SHEET_ID")
GOOGLE_API = env("GOOGLE_API", "https://sheets.googleapis.com")

IMAP_HOST = env("IMAP_HOST")
IMAP_PORT = int(env("IMAP_PORT", "993"))
IMAP_USER = env("IMAP_USER")
IMAP_PASSWORD = env("IMAP_PASSWORD")
IMAP_DRAFTS = env("IMAP_DRAFTS")
IMAP_PLAIN = env("IMAP_PLAIN") == "1"  # only for tests

# Public demo: sign-in buttons instead of passwords, and a private copy of the CRM for every visitor.
DEMO = env("DEMO") == "1"
DEMO_ORIGIN = env("DEMO_ORIGIN", "https://aarseniev.github.io")
DEMO_ASKS_PER_HOUR = int(env("DEMO_ASKS_PER_HOUR", "6"))
DEMO_BUDGET_USD = float(env("DEMO_BUDGET_USD", "0.20"))
MODEL = env("MODEL", "claude-haiku-5-5")

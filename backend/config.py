import os
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")
PRODUCTION = os.getenv("EDA_ENV", "development") == "production"
STORAGE_DIR = Path(os.getenv("EDA_STORAGE_DIR", str(ROOT / "storage" / "datasets"))).resolve()
FRONTEND_DIR = Path(os.getenv("EDA_FRONTEND_DIR", str(ROOT.parent / "frontend" / "dist"))).resolve()
USERNAME = os.getenv("EDA_USERNAME", "analyst")
PASSWORD = os.getenv("EDA_PASSWORD", "")
SECURE_COOKIES = os.getenv("EDA_COOKIE_SECURE", "true" if PRODUCTION else "false").lower() == "true"


def parse_allowed_origins(raw):
    origins = set()
    for value in raw.split(','):
        value = value.strip().rstrip('/')
        if not value:
            continue
        parsed = urlsplit(value)
        if (parsed.scheme != 'https' or not parsed.hostname or parsed.username
                or parsed.password or parsed.path or parsed.query or parsed.fragment
                or '*' in value):
            raise RuntimeError('EDA_ALLOWED_ORIGINS requires exact HTTPS origins separated by commas.')
        origins.add(value)
    return frozenset(origins)


ALLOWED_ORIGINS = parse_allowed_origins(os.getenv('EDA_ALLOWED_ORIGINS', ''))
if PRODUCTION and not PASSWORD:
    raise RuntimeError("Set EDA_PASSWORD before starting in production.")
if PRODUCTION and not 12 <= len(PASSWORD) <= 1024:
    raise RuntimeError("EDA_PASSWORD must contain 12–1024 characters.")
if PRODUCTION and not (FRONTEND_DIR / "index.html").is_file():
    raise RuntimeError("Build the frontend before starting in production.")
if PRODUCTION:
    STORAGE_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryFile(dir=STORAGE_DIR) as probe:
        probe.write(b"storage check")
        probe.flush()

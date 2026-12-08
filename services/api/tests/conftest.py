"""Points the app at a dedicated test database before any app module loads,
so tests never touch the real dev data file."""
import os
import sys
from pathlib import Path

os.environ["SUPPLIER_DB_FILE"] = "test_db.json"
os.environ.setdefault("SECRET_KEY", "test-only-secret-key-not-used-anywhere-else")
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

sys.path.insert(0, str(Path(__file__).parent.parent))
# data/ lives at the repository root; appended so it can never shadow this service's modules.
sys.path.append(str(Path(__file__).resolve().parents[3]))

"""Run with: python -m safemob_backend.migrate"""
import os
import sys

from .db import migrate

if __name__ == "__main__":
    if not os.environ.get("DATABASE_URL"):
        sys.exit("Set DATABASE_URL first")
    print("Applied:", ", ".join(migrate(os.environ["DATABASE_URL"])) or "nothing, already up to date")

"""Repository root, which is /app inside the Linux container and the checkout directory on a host."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

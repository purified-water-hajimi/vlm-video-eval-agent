"""File logging for the local video evaluation tools."""

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG = Path(__file__).resolve().parents[1] / "runs" / "bench.log"


def configure_logging():
    root = logging.getLogger("video_eval")
    if not root.handlers:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(LOG, maxBytes=5 * 1024 * 1024, backupCount=2, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        root.addHandler(handler)
        root.setLevel(logging.INFO)
        root.propagate = False

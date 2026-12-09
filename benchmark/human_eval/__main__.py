import argparse
import logging
import os
import secrets
import sys
import time
from pathlib import Path

import uvicorn

from ..activity import configure_logging
from ..common import DEFAULT_DB, SPLITS
from .app import create_app


def main():
    parser = argparse.ArgumentParser(description="运行本地视频盲评")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--port", type=int, choices=range(1, 65536), metavar="PORT", default=8787)
    parser.add_argument("--split", choices=SPLITS, default="public")
    args = parser.parse_args()
    configured_key = os.environ.get("BENCHMARK_ADMIN_KEY")
    private_key = os.environ.get("BENCHMARK_PRIVATE_KEY")
    if args.split == "private" and (not configured_key or not private_key or private_key == configured_key):
        parser.error("运行保留集需要分别设置 BENCHMARK_ADMIN_KEY 和 BENCHMARK_PRIVATE_KEY")
    admin_key = configured_key or secrets.token_urlsafe(18)
    if not configured_key:
        sys.stderr.write(f"本次后台访问码 {admin_key}\n")
    configure_logging()
    log = logging.getLogger("video_eval.benchmark.human_eval")
    started = time.perf_counter()
    log.info("start server split=%s port=%s", args.split, args.port)
    try:
        uvicorn.run(create_app(args.db, admin_key, args.split, private_key=private_key),
                    host="127.0.0.1", port=args.port, proxy_headers=False)
    except (Exception, SystemExit):
        log.exception("server failed elapsed=%.3fs", time.perf_counter() - started)
        raise
    else:
        log.info("complete server elapsed=%.3fs", time.perf_counter() - started)


if __name__ == "__main__":
    main()

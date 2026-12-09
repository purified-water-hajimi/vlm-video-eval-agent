import argparse
import os
import secrets
from pathlib import Path

import uvicorn

from ..common import DEFAULT_DB
from .app import create_app


def main():
    parser = argparse.ArgumentParser(description="运行本地视频盲评")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    args = parser.parse_args()
    admin_key = os.environ.get("BENCHMARK_ADMIN_KEY") or secrets.token_urlsafe(18)
    if not os.environ.get("BENCHMARK_ADMIN_KEY"):
        print(f"本次后台访问码 {admin_key}", flush=True)
    uvicorn.run(create_app(args.db, admin_key), host="127.0.0.1", port=8787, proxy_headers=False)


if __name__ == "__main__":
    main()

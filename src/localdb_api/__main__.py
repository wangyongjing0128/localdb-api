import argparse
from pathlib import Path

import uvicorn

from localdb_api.app import create_app
from localdb_api.config import load_validated_settings


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Serve configured SQLite queries over HTTP"
    )
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    settings = load_validated_settings(args.config)
    uvicorn.run(
        create_app(settings),
        host=args.host,
        port=args.port,
        proxy_headers=True,
        forwarded_allow_ips="127.0.0.1,::1",
    )


if __name__ == "__main__":
    main()

"""Run the hub:  python -m hub   (from the polarplot folder)."""
import logging

import uvicorn

from .config import Settings


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    http = Settings()["http"]
    uvicorn.run("hub.app:app", host=http["host"], port=int(http["port"]), log_level="info",
                proxy_headers=False, ws_ping_interval=20)


if __name__ == "__main__":
    main()

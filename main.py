from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import threading

import config
from bot import build_application
from storage import SettingsStore

logging.basicConfig(
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)


class _HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        body = json.dumps({"status": "ok", "service": "anihome-channel-poster"}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_HEAD(self) -> None:  # noqa: N802
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return


def start_health_server(port: int) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("0.0.0.0", port), _HealthHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    logger.info("Health check HTTP server listening on 0.0.0.0:%d", port)
    return server


def main() -> None:
    store = SettingsStore()
    health_server = start_health_server(config.PORT)
    try:
        app = build_application(store)
        logger.info("Starting AniHome Channel Poster Bot (owners=%s)...", config.OWNER_IDS)
        app.run_polling(drop_pending_updates=True)
    finally:
        health_server.shutdown()


if __name__ == "__main__":
    main()

"""Entry point: starts the autonomous Hotel Ops runner and live Web Dashboard."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from typing import Any, Dict
import webbrowser

from api_client import HotelAPIClient, HotelAPIError
from config import Settings
from hotel_runner import HotelOperationsRunner

DASHBOARD_PATH = Path(__file__).resolve().parent / "dashboard.html"


def make_handler(runner: HotelOperationsRunner):
    class DashboardHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return  # Keep console clean

        def _send_json(self, code: int, payload: Dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> Dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
            return json.loads(raw)

        def do_GET(self) -> None:
            if self.path in ("/", "/index.html"):
                html = DASHBOARD_PATH.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                return

            if self.path == "/api/state":
                self._send_json(200, runner.get_snapshot())
                return

            self._send_json(404, {"error": "Not found"})

        def do_POST(self) -> None:
            try:
                body = self._read_json()
                if self.path == "/api/auto":
                    runner.set_auto_mode(bool(body.get("enabled", True)))
                    self._send_json(200, {"ok": True})
                elif self.path == "/api/reset":
                    runner.reset_state()
                    self._send_json(200, {"ok": True})
                elif self.path == "/api/notice/ack":
                    runner.acknowledge_notice(str(body["event_id"]))
                    self._send_json(200, {"ok": True})
                elif self.path == "/api/manual/assign":
                    res = runner.manual_assign(str(body["booking_id"]), int(body["room"]))
                    self._send_json(200, res)
                elif self.path == "/api/manual/clean":
                    res = runner.manual_clean(int(body["room"]))
                    self._send_json(200, res)
                elif self.path == "/api/manual/repair":
                    res = runner.manual_repair(int(body["room"]))
                    self._send_json(200, res)
                elif self.path == "/api/manual/reply":
                    res = runner.manual_reply(
                        str(body["message_id"]),
                        str(body["text"]),
                        list(body.get("topics", ["question"])),
                        bool(body.get("escalate", False)),
                    )
                    self._send_json(200, res)
                else:
                    self._send_json(404, {"error": "Unknown endpoint"})
            except (HotelAPIError, ValueError, KeyError) as exc:
                self._send_json(400, {"error": str(exc)})

    return DashboardHandler


def main() -> None:
    settings = Settings.load()
    if not settings.api_key:
        print("ERROR: HOTEL_API_KEY is missing. Set it in .env or environment variables.")
        raise SystemExit(1)

    client = HotelAPIClient(
        base_url=settings.api_base,
        api_key=settings.api_key,
        max_rps=settings.max_rps,
    )
    runner = HotelOperationsRunner(client=client, settings=settings)
    runner.start()

    server = ThreadingHTTPServer(("127.0.0.1", settings.port), make_handler(runner))
    url = f"http://127.0.0.1:{settings.port}"
    print(f"Azzurro Hotel Command Center running at {url}")
    print("Press Ctrl+C to stop.")
    try:
        webbrowser.open(url)
    except Exception:
        pass

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...")
    finally:
        runner.stop()
        server.server_close()


if __name__ == "__main__":
    main()

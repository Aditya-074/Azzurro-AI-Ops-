"""Thread-safe, rate-limited HTTP client for the Hotel API."""

from collections import deque
import json
import threading
import time
from typing import Any, Deque, Dict, List, Optional
import urllib.error
import urllib.request


class HotelAPIError(Exception):
    """Raised when the Hotel API returns an unrecoverable error."""

    def __init__(self, status_code: int, message: str, body: str = ""):
        super().__init__(f"HTTP {status_code}: {message}")
        self.status_code = status_code
        self.body = body


class RateLimiter:
    """Sliding-window rate limiter (strictly under 5 req/sec)."""

    def __init__(self, max_per_second: float = 4.0):
        self.max_calls = max(1, int(max_per_second))
        self.min_spacing = 1.0 / max_per_second
        self._lock = threading.Lock()
        self._timestamps: Deque[float] = deque()
        self._last_call: float = 0.0

    def acquire(self) -> None:
        while True:
            with self._lock:
                now = time.monotonic()
                while self._timestamps and now - self._timestamps[0] >= 1.0:
                    self._timestamps.popleft()

                wait_window = 0.0
                if len(self._timestamps) >= self.max_calls:
                    wait_window = 1.0 - (now - self._timestamps[0]) + 0.02

                wait_spacing = max(0.0, self.min_spacing - (now - self._last_call))
                wait_for = max(wait_window, wait_spacing)
                if wait_for <= 0.001:
                    self._timestamps.append(now)
                    self._last_call = now
                    return
            time.sleep(wait_for)


class HotelAPIClient:
    """Client for https://ai-interview.azzurrohotels.com/api/hotel/v1."""

    def __init__(self, base_url: str, api_key: str, max_rps: float = 4.0, timeout: float = 10.0):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self.limiter = RateLimiter(max_per_second=max_rps)
        self.request_count = 0
        self._stats_lock = threading.Lock()

    def _request(self, method: str, path: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        url = f"{self.base_url}{path}"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "application/json",
        }
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"

        last_exc: Optional[Exception] = None
        for attempt in range(3):
            self.limiter.acquire()
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with self._stats_lock:
                    self.request_count += 1
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    raw = resp.read().decode("utf-8")
                    return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
                if exc.code in (429, 500, 502, 503, 504) and attempt < 2:
                    time.sleep(0.5 * (2 ** attempt))
                    last_exc = HotelAPIError(exc.code, exc.reason, body)
                    continue
                raise HotelAPIError(exc.code, exc.reason, body) from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_exc = exc
                if attempt < 2:
                    time.sleep(0.5 * (2 ** attempt))
                    continue
                raise HotelAPIError(0, str(exc)) from exc

        raise HotelAPIError(0, str(last_exc) if last_exc else "Unknown request failure")

    def get_status(self) -> Dict[str, Any]:
        return self._request("GET", "/status")

    def get_rooms(self) -> Dict[str, Any]:
        return self._request("GET", "/rooms")

    def get_bookings(self) -> Dict[str, Any]:
        return self._request("GET", "/bookings")

    def get_events(self, after: Any = 0) -> Dict[str, Any]:
        return self._request("GET", f"/events?after={after}")

    def assign_room(self, booking_id: str, room: int) -> Dict[str, Any]:
        return self._request("POST", "/assign", {"booking_id": booking_id, "room": room})

    def clean_room(self, room: int) -> Dict[str, Any]:
        return self._request("POST", "/clean", {"room": room})

    def repair_room(self, room: int) -> Dict[str, Any]:
        return self._request("POST", "/repair", {"room": room})

    def reply_message(
        self, message_id: str, text: str, topics: List[str], escalate: bool
    ) -> Dict[str, Any]:
        return self._request(
            "POST",
            "/reply",
            {
                "message_id": message_id,
                "text": text,
                "topics": topics,
                "escalate": escalate,
            },
        )

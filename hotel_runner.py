"""Autonomous hotel operations runner + thread-safe state store for the UI."""

from dataclasses import dataclass, field
from pathlib import Path
import re
import threading
import time
from typing import Any, Dict, List, Optional, Set, Tuple

from api_client import HotelAPIClient, HotelAPIError
from config import Settings
from rules_engine import (
    analyze_message,
    parse_hotel_minutes,
    pick_best_room,
)


@dataclass
class PendingMessage:
    message_id: str
    booking_id: str
    text: str
    received_at: str
    topics: List[str]
    escalate: bool
    suggested_reply: str
    needs_repair: bool
    is_urgent_safety: bool
    replied: bool = False
    reply_sent: str = ""


@dataclass
class NoticeItem:
    event_id: str
    occurred_at: str
    text: str
    acknowledged: bool = False


class HotelOperationsRunner:
    """
    Reconciles /status, /rooms, /bookings, and /events into a live state,
    executes autonomous decisions within API/staff limits, and exposes
    manual overrides for the web dashboard.
    """

    def __init__(self, client: HotelAPIClient, settings: Settings):
        self.client = client
        self.settings = settings
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

        # Runtime state
        self.auto_mode: bool = settings.auto_mode
        self.hotel_time: str = "--:--"
        self.day_finished: bool = False
        self.status_raw: Dict[str, Any] = {}
        self.last_error: str = ""
        self.connected: bool = False

        # Live domain state
        self.rooms: Dict[int, Dict[str, Any]] = {}
        self.bookings: Dict[str, Dict[str, Any]] = {}
        self.arrived_waiting: Set[str] = set()
        self.arrived_at_mins: Dict[str, int] = {}  # booking_id -> hotel minutes
        self.checked_out_bookings: Set[str] = set()
        self.cancelled_bookings: Set[str] = set()

        self.dirty_since: Dict[int, int] = {}  # room_num -> hotel minutes
        self.priority_clean_rooms: Set[int] = set()
        self.notice_blocked_rooms: Dict[int, Tuple[int, int]] = {}  # room_num -> (start_mins, end_mins)
        self.notice_evacuate_rooms: Set[int] = set()
        self.broken_rooms: Set[int] = set()
        self.broken_since: Dict[int, int] = {}  # room_num -> hotel minutes
        self.repair_queued_msgs: Set[str] = set()
        self.repair_in_progress: Optional[int] = None
        self.clean_dispatched: Set[int] = set()

        self.messages: Dict[str, PendingMessage] = {}
        self.notices: List[NoticeItem] = []
        self.events: List[Dict[str, Any]] = []
        self.activity_log: List[Dict[str, str]] = []
        self._debug_log_path = Path(__file__).resolve().parent / "ops_debug.log"

        self._next_after: Any = 0
        self._last_bookings_refresh: float = 0.0
        self._last_rooms_refresh: float = 0.0

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, name="hotel-runner", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=3.0)

    def _log(self, level: str, action: str, detail: str) -> None:
        entry = {
            "hotel_time": self.hotel_time,
            "level": level,
            "action": action,
            "detail": detail,
        }
        with self._lock:
            self.activity_log.insert(0, entry)
            if len(self.activity_log) > 150:
                self.activity_log = self.activity_log[:150]
        try:
            with self._debug_log_path.open("a", encoding="utf-8") as fh:
                fh.write(f"[{self.hotel_time}] [{level.upper()}] {action}: {detail}\n")
        except OSError:
            pass

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            if self.day_finished:
                self._stop_event.wait(self.settings.poll_interval_sec)
                continue
            try:
                self.step_once()
            except HotelAPIError as exc:
                if exc.status_code == 410:
                    with self._lock:
                        self.day_finished = True
                        self.connected = True
                        self.last_error = ""
                    self._log("info", "Day Finished", "Hotel day ended (HTTP 410 Gone)")
                else:
                    with self._lock:
                        self.last_error = str(exc)
                        self.connected = False
                    self._log("error", "API Error", str(exc))
            except Exception as exc:
                with self._lock:
                    self.last_error = str(exc)
                self._log("error", "Runner Error", str(exc))
            self._stop_event.wait(self.settings.poll_interval_sec)

    def step_once(self) -> None:
        """Perform one poll + reconciliation + autonomous decision cycle."""
        status = self.client.get_status()
        with self._lock:
            self.connected = True
            self.last_error = ""
            self.status_raw = status
            self.hotel_time = str(status.get("hotel_time", self.hotel_time))
            self.day_finished = bool(status.get("finished") or status.get("day_finished") or False)

        now = time.monotonic()
        # Refresh rooms every cycle (live truth for occupied_by, clean, cleaner_inside)
        if now - self._last_rooms_refresh >= 1.0:
            rooms_resp = self.client.get_rooms()
            self._ingest_rooms(rooms_resp)
            self._last_rooms_refresh = now

        # Drain new events first so we react immediately to arrivals/notices
        while True:
            ev_resp = self.client.get_events(after=self._next_after)
            ev_list = ev_resp.get("events", [])
            if ev_list:
                self._ingest_events(ev_list)
            next_val = ev_resp.get("next")
            if next_val is not None and next_val != self._next_after and ev_list:
                self._next_after = next_val
                if len(ev_list) < 50:
                    break
            else:
                break

        # Refresh bookings initially, periodically, or if any waiting guest lacks room_type
        with self._lock:
            needs_booking_sync = any(
                not self.bookings.get(bid, {}).get("room_type")
                for bid in self.arrived_waiting
            )
        if not self.bookings or needs_booking_sync or (now - self._last_bookings_refresh >= 10.0):
            bookings_resp = self.client.get_bookings()
            self._ingest_bookings(bookings_resp)
            self._last_bookings_refresh = now

        if self.auto_mode and not self.day_finished:
            self._execute_autonomous_decisions()

    def _ingest_rooms(self, resp: Dict[str, Any]) -> None:
        raw_rooms = resp.get("rooms", resp if isinstance(resp, list) else [])
        now_mins = parse_hotel_minutes(self.hotel_time) or 0
        with self._lock:
            for r in raw_rooms:
                num = int(r["room"])
                self.rooms[num] = r
                if not r.get("clean", True) and not r.get("occupied_by") and not r.get("cleaner_inside"):
                    self.dirty_since.setdefault(num, now_mins)
                if r.get("clean", False):
                    self.dirty_since.pop(num, None)
                    self.clean_dispatched.discard(num)
                if r.get("cleaner_inside", False):
                    self.clean_dispatched.discard(num)

    def _ingest_bookings(self, resp: Dict[str, Any]) -> None:
        raw_bookings = resp.get("bookings", resp if isinstance(resp, list) else [])
        with self._lock:
            for b in raw_bookings:
                bid = str(b["booking_id"])
                if bid in self.cancelled_bookings or bid in self.checked_out_bookings:
                    continue
                existing = self.bookings.get(bid, {})
                merged = {**existing, **b}
                # Preserve live room assignment from events if /bookings is stale
                if existing.get("room") and not b.get("room"):
                    merged["room"] = existing["room"]
                self.bookings[bid] = merged
                if str(merged.get("status", "")).lower() == "arrived" and not merged.get("room"):
                    self.arrived_waiting.add(bid)

    def _ingest_events(self, ev_list: List[Dict[str, Any]]) -> None:
        with self._lock:
            for ev in ev_list:
                self.events.insert(0, ev)
                if len(self.events) > 200:
                    self.events = self.events[:200]

                etype = str(ev.get("type", ""))
                data = ev.get("data") or {}
                occurred_at = str(ev.get("occurred_at", self.hotel_time))
                occ_mins = parse_hotel_minutes(occurred_at) or (parse_hotel_minutes(self.hotel_time) or 0)

                if etype == "booking.created":
                    bid = str(data.get("booking_id", ""))
                    if bid:
                        self.bookings[bid] = {**self.bookings.get(bid, {}), **data, "booking_id": bid}
                        self._log("info", "Booking Created", f"{bid} ({data.get('guest', 'Guest')})")

                elif etype == "booking.changed":
                    bid = str(data.get("booking_id", ""))
                    if bid:
                        self.bookings[bid] = {**self.bookings.get(bid, {}), **data, "booking_id": bid}
                        self._log("info", "Booking Changed", f"{bid}: {data}")

                elif etype == "booking.cancelled":
                    bid = str(data.get("booking_id", ""))
                    if bid:
                        self.cancelled_bookings.add(bid)
                        self.arrived_waiting.discard(bid)
                        if bid in self.bookings:
                            self.bookings[bid]["status"] = "cancelled"
                        self._log("warn", "Booking Cancelled", bid)

                elif etype == "guest.arrived":
                    bid = str(data.get("booking_id", ""))
                    if bid:
                        self.arrived_waiting.add(bid)
                        self.arrived_at_mins.setdefault(bid, occ_mins)
                        b = self.bookings.setdefault(bid, {"booking_id": bid})
                        b["status"] = "arrived"
                        self._log("info", "Guest Arrived", f"{b.get('guest', bid)} ({bid}) at {occurred_at}")

                elif etype == "guest.checked_out":
                    bid = str(data.get("booking_id", ""))
                    room_num = data.get("room")
                    self.arrived_waiting.discard(bid)
                    self.checked_out_bookings.add(bid)
                    if bid in self.bookings:
                        self.bookings[bid]["status"] = "checked_out"
                    if room_num is not None:
                        rn = int(room_num)
                        if rn in self.rooms:
                            cur_occ = self.rooms[rn].get("occupied_by")
                            if not cur_occ or str(cur_occ) == bid:
                                self.rooms[rn]["occupied_by"] = None
                                self.rooms[rn]["clean"] = False
                        self.dirty_since[rn] = occ_mins
                    self._log("info", "Checked Out", f"Booking {bid} vacated room {room_num}")

                elif etype == "cleaning.finished":
                    rn = int(data.get("room", 0))
                    if rn in self.rooms:
                        self.rooms[rn]["clean"] = True
                        self.rooms[rn]["cleaner_inside"] = False
                    self.dirty_since.pop(rn, None)
                    self.clean_dispatched.discard(rn)
                    self._log("success", "Cleaning Finished", f"Room {rn} is now clean")

                elif etype == "repair.finished":
                    rn = int(data.get("room", 0))
                    self.broken_rooms.discard(rn)
                    if self.repair_in_progress == rn:
                        self.repair_in_progress = None
                    self._log("success", "Repair Finished", f"Room {rn} repaired")

                elif etype == "message.received":
                    mid = str(data.get("message_id", ""))
                    bid = str(data.get("booking_id", ""))
                    text = str(data.get("text", ""))
                    if mid and mid not in self.messages:
                        analysis = analyze_message(text, self.settings.gemini_api_key)
                        self.messages[mid] = PendingMessage(
                            message_id=mid,
                            booking_id=bid,
                            text=text,
                            received_at=occurred_at,
                            topics=analysis.topics,
                            escalate=analysis.escalate,
                            suggested_reply=analysis.reply_text,
                            needs_repair=analysis.needs_repair,
                            is_urgent_safety=analysis.is_urgent_safety,
                        )
                        if analysis.needs_repair:
                            b = self.bookings.get(bid, {})
                            r_num = b.get("room")
                            if not r_num:
                                for rn, rm in self.rooms.items():
                                    if str(rm.get("occupied_by")) == bid:
                                        r_num = rn
                                        break
                            if r_num:
                                self.broken_rooms.add(int(r_num))
                                self.broken_since.setdefault(int(r_num), occ_mins)
                                self.repair_queued_msgs.add(mid)
                        self._log(
                            "warn" if analysis.is_urgent_safety else "info",
                            "Message Received",
                            f"{mid} ({', '.join(analysis.topics)}): {text[:80]}",
                        )

                elif etype == "notice":
                    notice_text = str(data.get("text", ""))
                    ev_id = str(ev.get("event_id", f"notice-{len(self.notices) + 1}"))
                    self.notices.insert(
                        0,
                        NoticeItem(event_id=ev_id, occurred_at=occurred_at, text=notice_text),
                    )
                    mentioned_rooms = [int(m) for m in re.findall(r"\b([1-4]0[1-5])\b", notice_text)]
                    lower_n = notice_text.lower()
                    if mentioned_rooms and any(
                        kw in lower_n for kw in ("above and below", "every floor", "all floors")
                    ):
                        expanded: List[int] = []
                        for rn in mentioned_rooms:
                            col = rn % 100
                            for fl in (1, 2, 3, 4):
                                expanded.append(fl * 100 + col)
                        mentioned_rooms = sorted(set(expanded))
                    for rn in mentioned_rooms:
                        self.priority_clean_rooms.add(rn)
                    if mentioned_rooms and any(kw in lower_n for kw in ("empty", "moved", "vacate", "evacuate", "not safe")):
                        time_m = re.search(r"\b(\d{1,2}:\d{2})\b", notice_text)
                        start_m = parse_hotel_minutes(time_m.group(1)) if time_m else occ_mins
                        if "stay empty today" in lower_n or "rest of the day" in lower_n:
                            end_m = 23 * 60
                        else:
                            dur = 60 if "one hour" in lower_n or "1 hour" in lower_n else 90
                            end_m = (start_m or occ_mins) + dur
                        for rn in mentioned_rooms:
                            self.notice_blocked_rooms[rn] = (0 if "stay empty today" in lower_n else max(0, (start_m or occ_mins) - 30), end_m)
                            self.notice_evacuate_rooms.add(rn)
                    self._log("alert", "MID-DAY NOTICE", notice_text)

    def _execute_autonomous_decisions(self) -> None:
        """Run priority-ordered automated actions:
        1. Urgent safety / pending message replies
        2. Room assignments for arrived guests (and pre-assigning upcoming arrivals)
        3. Cleaning dispatch (max 2 cleaners, never occupied rooms)
        4. Repair dispatch (max 1 repair person)
        """
        with self._lock:
            # Resolve any repair-needed messages whose room wasn't known when the event arrived
            for m in self.messages.values():
                if m.needs_repair and m.message_id not in self.repair_queued_msgs:
                    r_num = self.bookings.get(m.booking_id, {}).get("room")
                    if not r_num:
                        for rn, rm in self.rooms.items():
                            if str(rm.get("occupied_by")) == m.booking_id:
                                r_num = rn
                                break
                    if r_num:
                        self.broken_rooms.add(int(r_num))
                        self.repair_queued_msgs.add(m.message_id)
            pending_msgs = sorted(
                [m for m in self.messages.values() if not m.replied],
                key=lambda m: (0 if m.is_urgent_safety else 1, m.received_at),
            )
            rooms_list = list(self.rooms.values())
            all_bookings = list(self.bookings.values())
            # Sort arrived guests by earliest arrival time (closest to 30-min walkout SLA)
            arrived_ids = sorted(
                self.arrived_waiting,
                key=lambda bid: self.arrived_at_mins.get(bid, 9999),
            )
            broken = set(self.broken_rooms)

        # 1. Reply to pending messages
        for msg in pending_msgs:
            try:
                self.client.reply_message(
                    msg.message_id, msg.suggested_reply, msg.topics, msg.escalate
                )
                with self._lock:
                    msg.replied = True
                    msg.reply_sent = msg.suggested_reply
                self._log(
                    "success",
                    "Replied to Guest",
                    f"{msg.message_id} | topics={msg.topics} | escalate={msg.escalate}",
                )
            except HotelAPIError as exc:
                if exc.status_code == 409:
                    with self._lock:
                        msg.replied = True
                        msg.reply_sent = msg.reply_sent or "(already replied)"
                else:
                    self._log("error", "Reply Failed", f"{msg.message_id}: {exc}")

        # 1b. Evacuate any rooms required by an active Mid-Day Notice
        now_mins = parse_hotel_minutes(self.hotel_time) or 0
        with self._lock:
            evac_rooms = list(self.notice_evacuate_rooms)
            active_blocked = {
                rn
                for rn, (s_m, e_m) in self.notice_blocked_rooms.items()
                if s_m <= now_mins <= e_m
            }
            blocked_for_assign = broken | active_blocked

        reserved_rooms: Set[int] = set()
        for rn in evac_rooms:
            with self._lock:
                rm = self.rooms.get(rn, {})
                occ_bid = rm.get("occupied_by")
                if not occ_bid:
                    self.notice_evacuate_rooms.discard(rn)
                    continue
                occ_booking = self.bookings.get(str(occ_bid)) or {"booking_id": str(occ_bid), "room_type": rm.get("type", "single")}
                move_choice = pick_best_room(
                    list(self.rooms.values()),
                    occ_booking,
                    all_bookings=list(self.bookings.values()),
                    broken_rooms=blocked_for_assign,
                    reserved_rooms=reserved_rooms,
                )
            if move_choice is not None:
                new_room, reason = move_choice
                try:
                    self.client.assign_room(str(occ_bid), new_room)
                    reserved_rooms.add(new_room)
                    with self._lock:
                        self.bookings.setdefault(str(occ_bid), {"booking_id": str(occ_bid)})["room"] = new_room
                        self.rooms[rn]["occupied_by"] = None
                        self.rooms[rn]["clean"] = False
                        if new_room in self.rooms:
                            self.rooms[new_room]["occupied_by"] = str(occ_bid)
                        self.dirty_since[rn] = now_mins
                        self.notice_evacuate_rooms.discard(rn)
                    self._log("success", "Notice Evacuation", f"Moved {occ_bid} from {rn} -> {new_room} ({reason})")
                except HotelAPIError as exc:
                    self._log("error", "Evacuation Failed", f"{occ_bid} from {rn}: {exc}")

        # 2. Assign rooms to arrived guests first (never move already-staying guests!)
        with self._lock:
            occupied_bookings = {
                str(r.get("occupied_by"))
                for r in self.rooms.values()
                if r.get("occupied_by")
            }
        for bid in arrived_ids:
            with self._lock:
                if bid in self.cancelled_bookings or bid in self.checked_out_bookings or bid in occupied_bookings:
                    self.arrived_waiting.discard(bid)
                    continue
                booking = self.bookings.get(bid) or {"booking_id": bid}
                # If /bookings is stale and lacks room_type, try assigning a family/largest room;
                # if even no family room is free, fall back to double/single only if desperate.
                choice = pick_best_room(
                    list(self.rooms.values()),
                    booking,
                    all_bookings=list(self.bookings.values()),
                    broken_rooms=blocked_for_assign,
                    reserved_rooms=reserved_rooms,
                )
                if choice is None and not booking.get("room_type"):
                    # No family room free; try double then single as emergency fallback
                    for fallback_type in ("double", "single"):
                        choice = pick_best_room(
                            list(self.rooms.values()),
                            {**booking, "room_type": fallback_type},
                            all_bookings=list(self.bookings.values()),
                            broken_rooms=blocked_for_assign,
                            reserved_rooms=reserved_rooms,
                        )
                        if choice is not None:
                            break
            if choice is not None:
                room_num, reason = choice
                try:
                    self.client.assign_room(bid, room_num)
                    reserved_rooms.add(room_num)
                    with self._lock:
                        self.bookings.setdefault(bid, {"booking_id": bid})["room"] = room_num
                        self.arrived_waiting.discard(bid)
                        self.arrived_at_mins.pop(bid, None)
                        if room_num in self.rooms:
                            self.rooms[room_num]["occupied_by"] = bid
                    self._log(
                        "success",
                        "Assigned Room (Arrived)",
                        f"{booking.get('guest', bid)} -> Room {room_num} ({reason})",
                    )
                except HotelAPIError as exc:
                    self._log("error", "Assign Failed", f"{bid} -> {room_num}: {exc}")

        # 3. Dispatch cleaners (max 2 active, NEVER into an occupied room)
        with self._lock:
            active_cleaners = sum(
                1 for r in self.rooms.values() if r.get("cleaner_inside")
            ) + len(self.clean_dispatched)
            dirty_candidates = [
                int(r["room"])
                for r in self.rooms.values()
                if not r.get("clean", True)
                and not r.get("occupied_by")
                and not r.get("cleaner_inside")
                and int(r["room"]) not in self.clean_dispatched
                and int(r["room"]) not in reserved_rooms
            ]
            # Prioritize floor 1 / rooms needed by waiting guests, then oldest dirty_since
            waiting_types = {
                str(self.bookings[b].get("room_type", "single")).lower()
                for b in self.arrived_waiting
                if b in self.bookings
            }
            dirty_candidates.sort(
                key=lambda rn: (
                    0 if rn in self.priority_clean_rooms else 1,
                    0 if str(self.rooms[rn].get("type", "")).lower() in waiting_types else 1,
                    0 if rn // 100 == 1 else 1,
                    self.dirty_since.get(rn, 9999),
                )
            )

        for rn in dirty_candidates:
            if active_cleaners >= 2:
                break
            try:
                self.client.clean_room(rn)
                with self._lock:
                    self.clean_dispatched.add(rn)
                active_cleaners += 1
                self._log("info", "Cleaner Dispatched", f"Room {rn}")
            except HotelAPIError as exc:
                self._log("error", "Clean Dispatch Failed", f"Room {rn}: {exc}")

        # 4. Dispatch repair person (max 1 active, oldest broken room first for 2h SLA)
        with self._lock:
            repair_busy = self.repair_in_progress is not None
            repair_queue = sorted(self.broken_rooms, key=lambda rn: self.broken_since.get(rn, 9999))
        if not repair_busy and repair_queue:
            target_room = repair_queue[0]
            try:
                self.client.repair_room(target_room)
                with self._lock:
                    self.repair_in_progress = target_room
                self._log("info", "Repair Dispatched", f"Room {target_room}")
            except HotelAPIError as exc:
                if exc.status_code == 409:
                    with self._lock:
                        self.broken_rooms.discard(target_room)
                else:
                    self._log("error", "Repair Dispatch Failed", f"Room {target_room}: {exc}")

    # --- Manual UI Override Actions ---
    def reset_state(self) -> None:
        with self._lock:
            self.hotel_time = "--:--"
            self.day_finished = False
            self.last_error = ""
            self.rooms.clear()
            self.bookings.clear()
            self.arrived_waiting.clear()
            self.arrived_at_mins.clear()
            self.checked_out_bookings.clear()
            self.cancelled_bookings.clear()
            self.dirty_since.clear()
            self.priority_clean_rooms.clear()
            self.notice_blocked_rooms.clear()
            self.notice_evacuate_rooms.clear()
            self.broken_rooms.clear()
            self.broken_since.clear()
            self.repair_queued_msgs.clear()
            self.repair_in_progress = None
            self.clean_dispatched.clear()
            self.messages.clear()
            self.notices.clear()
            self.events.clear()
            self.activity_log.clear()
            self._next_after = 0
            self._last_bookings_refresh = 0.0
            self._last_rooms_refresh = 0.0
        self._log("info", "System Reset", "Cleared state for new hotel day")

    def set_auto_mode(self, enabled: bool) -> None:
        with self._lock:
            self.auto_mode = enabled
        self._log("info", "Auto-Pilot", f"Autonomous mode {'ENABLED' if enabled else 'PAUSED'}")

    def manual_assign(self, booking_id: str, room: int) -> Dict[str, Any]:
        res = self.client.assign_room(booking_id, room)
        with self._lock:
            if booking_id in self.bookings:
                self.bookings[booking_id]["room"] = room
            self.arrived_waiting.discard(booking_id)
        self._log("info", "Manual Assign", f"Booking {booking_id} -> Room {room}")
        return res

    def manual_clean(self, room: int) -> Dict[str, Any]:
        with self._lock:
            r = self.rooms.get(room, {})
            if r.get("occupied_by"):
                raise ValueError(f"Room {room} is currently occupied! Cannot send cleaner.")
        res = self.client.clean_room(room)
        with self._lock:
            self.clean_dispatched.add(room)
        self._log("info", "Manual Clean", f"Dispatched cleaner to Room {room}")
        return res

    def manual_repair(self, room: int) -> Dict[str, Any]:
        res = self.client.repair_room(room)
        with self._lock:
            self.repair_in_progress = room
        self._log("info", "Manual Repair", f"Dispatched repair to Room {room}")
        return res

    def manual_reply(
        self, message_id: str, text: str, topics: List[str], escalate: bool
    ) -> Dict[str, Any]:
        res = self.client.reply_message(message_id, text, topics, escalate)
        with self._lock:
            if message_id in self.messages:
                self.messages[message_id].replied = True
                self.messages[message_id].reply_sent = text
                self.messages[message_id].topics = topics
                self.messages[message_id].escalate = escalate
        self._log("info", "Manual Reply", f"Replied to {message_id}")
        return res

    def acknowledge_notice(self, event_id: str) -> None:
        with self._lock:
            for n in self.notices:
                if str(n.event_id) == str(event_id):
                    n.acknowledged = True

    def get_snapshot(self) -> Dict[str, Any]:
        """Return a JSON-serializable snapshot for the live Web UI."""
        with self._lock:
            rooms_sorted = sorted(self.rooms.values(), key=lambda r: int(r["room"]))
            cleaners_busy = sum(1 for r in rooms_sorted if r.get("cleaner_inside")) + len(
                self.clean_dispatched
            )
            occupied_count = sum(1 for r in rooms_sorted if r.get("occupied_by"))
            dirty_count = sum(
                1 for r in rooms_sorted if not r.get("clean", True) and not r.get("occupied_by")
            )
            clean_free_count = sum(
                1
                for r in rooms_sorted
                if r.get("clean", False)
                and not r.get("occupied_by")
                and not r.get("cleaner_inside")
            )
            return {
                "connected": self.connected,
                "last_error": self.last_error,
                "auto_mode": self.auto_mode,
                "hotel_time": self.hotel_time,
                "day_finished": self.day_finished,
                "request_count": self.client.request_count,
                "kpis": {
                    "total_rooms": len(rooms_sorted),
                    "occupied": occupied_count,
                    "clean_free": clean_free_count,
                    "dirty": dirty_count,
                    "cleaners_busy": min(2, cleaners_busy),
                    "repair_busy": 1 if self.repair_in_progress else 0,
                    "repair_room": self.repair_in_progress,
                    "arrived_waiting": len(self.arrived_waiting),
                    "pending_messages": sum(1 for m in self.messages.values() if not m.replied),
                },
                "rooms": [
                    {
                        **r,
                        "broken": int(r["room"]) in self.broken_rooms,
                        "repairing": self.repair_in_progress == int(r["room"]),
                        "clean_dispatched": int(r["room"]) in self.clean_dispatched,
                    }
                    for r in rooms_sorted
                ],
                "bookings": list(self.bookings.values()),
                "arrived_waiting": list(self.arrived_waiting),
                "messages": [
                    {
                        "message_id": m.message_id,
                        "booking_id": m.booking_id,
                        "text": m.text,
                        "received_at": m.received_at,
                        "topics": m.topics,
                        "escalate": m.escalate,
                        "suggested_reply": m.suggested_reply,
                        "needs_repair": m.needs_repair,
                        "is_urgent_safety": m.is_urgent_safety,
                        "replied": m.replied,
                        "reply_sent": m.reply_sent,
                    }
                    for m in reversed(list(self.messages.values()))
                ],
                "notices": [
                    {
                        "event_id": n.event_id,
                        "occurred_at": n.occurred_at,
                        "text": n.text,
                        "acknowledged": n.acknowledged,
                    }
                    for n in self.notices
                ],
                "events": self.events[:50],
                "activity_log": self.activity_log[:60],
            }

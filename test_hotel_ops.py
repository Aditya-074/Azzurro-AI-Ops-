import unittest
from typing import Any, Dict, List

from config import Settings
from hotel_runner import HotelOperationsRunner
from rules_engine import analyze_message, pick_best_room


def make_20_rooms() -> List[Dict[str, Any]]:
    rooms: List[Dict[str, Any]] = []
    for floor in range(1, 5):
        for idx in range(1, 6):
            num = floor * 100 + idx
            rtype = "single" if idx in (1, 2) else ("double" if idx in (3, 4) else "family")
            rooms.append(
                {
                    "room": num,
                    "floor": floor,
                    "type": rtype,
                    "occupied_by": None,
                    "clean": True,
                    "cleaner_inside": False,
                }
            )
    return rooms


class FakeHotelClient:
    def __init__(self, rooms: List[Dict[str, Any]], bookings: List[Dict[str, Any]], events: List[Dict[str, Any]]):
        self.rooms = rooms
        self.bookings = bookings
        self.events = events
        self.request_count = 0
        self.assigned: List[tuple] = []
        self.cleaned: List[int] = []
        self.repaired: List[int] = []
        self.replied: List[Dict[str, Any]] = []

    def get_status(self) -> Dict[str, Any]:
        self.request_count += 1
        return {"hotel_time": "10:15", "finished": False}

    def get_rooms(self) -> Dict[str, Any]:
        self.request_count += 1
        return {"hotel_time": "10:15", "rooms": self.rooms}

    def get_bookings(self) -> Dict[str, Any]:
        self.request_count += 1
        return {"hotel_time": "10:15", "bookings": self.bookings}

    def get_events(self, after: Any = 0) -> Dict[str, Any]:
        self.request_count += 1
        if after == 0:
            new_events = self.events
        else:
            idx = next((i for i, e in enumerate(self.events) if e["event_id"] == after), -1)
            new_events = self.events[idx + 1 :] if idx >= 0 else []
        nxt = new_events[-1]["event_id"] if new_events else after
        return {"hotel_time": "10:15", "events": new_events, "next": nxt}

    def assign_room(self, booking_id: str, room: int) -> Dict[str, Any]:
        self.assigned.append((booking_id, room))
        for r in self.rooms:
            if r["room"] == room:
                r["occupied_by"] = booking_id
        return {"ok": True}

    def clean_room(self, room: int) -> Dict[str, Any]:
        self.cleaned.append(room)
        for r in self.rooms:
            if r["room"] == room:
                r["cleaner_inside"] = True
        return {"ok": True}

    def repair_room(self, room: int) -> Dict[str, Any]:
        self.repaired.append(room)
        return {"ok": True}

    def reply_message(self, message_id: str, text: str, topics: List[str], escalate: bool) -> Dict[str, Any]:
        self.replied.append(
            {"message_id": message_id, "text": text, "topics": topics, "escalate": escalate}
        )
        return {"ok": True}


class TestHotelRulesAndRunner(unittest.TestCase):
    def test_step_free_must_be_floor_1(self):
        rooms = make_20_rooms()
        # Occupy all floor 1 rooms
        for r in rooms:
            if r["floor"] == 1:
                r["occupied_by"] = "B0"
        booking = {"booking_id": "B1", "room_type": "single", "step_free": True, "comment": ""}
        self.assertIsNone(pick_best_room(rooms, booking))

    def test_upgrade_allowed_downgrade_blocked(self):
        rooms = make_20_rooms()
        # Block all singles and doubles; only family rooms free
        for r in rooms:
            if r["type"] in ("single", "double"):
                r["occupied_by"] = "B0"
        single_booking = {"booking_id": "B1", "room_type": "single", "step_free": False}
        choice = pick_best_room(rooms, single_booking)
        self.assertIsNotNone(choice)
        self.assertEqual(choice[0] % 10, 5)  # family room

        # Family booking cannot be downgraded to single/double
        rooms2 = make_20_rooms()
        for r in rooms2:
            if r["type"] == "family":
                r["occupied_by"] = "B0"
        family_booking = {"booking_id": "B2", "room_type": "family", "step_free": False}
        self.assertIsNone(pick_best_room(rooms2, family_booking))

    def test_comment_top_floor_preference(self):
        rooms = make_20_rooms()
        booking = {"booking_id": "B1", "room_type": "double", "comment": "Please give us a top floor room"}
        choice = pick_best_room(rooms, booking)
        self.assertIsNotNone(choice)
        self.assertEqual(choice[0] // 100, 4)

    def test_message_escalation_and_no_refund_promise(self):
        refund_msg = analyze_message("The AC is broken and I want a full refund / money back!")
        self.assertTrue(refund_msg.escalate)
        self.assertTrue(refund_msg.needs_repair)
        self.assertIn("refund", refund_msg.topics)
        self.assertIn("room_problem", refund_msg.topics)
        self.assertNotIn("we will refund", refund_msg.reply_text.lower())

        safety_msg = analyze_message("There is broken glass on the floor and my child got hurt!")
        self.assertTrue(safety_msg.escalate)
        self.assertTrue(safety_msg.is_urgent_safety)
        self.assertIn("safety", safety_msg.topics)

        normal_msg = analyze_message("What time is breakfast served tomorrow?")
        self.assertFalse(normal_msg.escalate)
        self.assertIn("question", normal_msg.topics)

        spanish_msg = analyze_message("La ducha no funciona, sale muy poca agua. ¿Pueden venir a arreglarla?")
        self.assertTrue(spanish_msg.needs_repair)
        self.assertIn("room_problem", spanish_msg.topics)
        self.assertFalse(spanish_msg.escalate)

    def test_runner_end_to_end_cycle(self):
        rooms = make_20_rooms()
        rooms[0]["clean"] = False  # 101 dirty
        rooms[1]["clean"] = False  # 102 dirty
        rooms[2]["clean"] = False  # 103 dirty
        rooms[5]["occupied_by"] = "B_STAY"  # 201 occupied (must NEVER be cleaned!)
        rooms[5]["clean"] = False

        bookings = [
            {
                "booking_id": "B_ARR",
                "guest": "Alice",
                "room_type": "single",
                "step_free": False,
                "status": "booked",
                "comment": "",
            },
            {
                "booking_id": "B_STAY",
                "guest": "Bob",
                "room_type": "single",
                "step_free": False,
                "status": "checked_in",
                "room": 201,
                "comment": "",
            },
        ]
        events = [
            {"event_id": "E1", "type": "guest.arrived", "occurred_at": "10:10", "data": {"booking_id": "B_ARR"}},
            {
                "event_id": "E2",
                "type": "message.received",
                "occurred_at": "10:12",
                "data": {"message_id": "M1", "booking_id": "B_STAY", "text": "The shower is leaking!"},
            },
            {"event_id": "E36", "type": "notice", "occurred_at": "10:14", "data": {"text": "VIP arriving at 14:00"}},
        ]
        client = FakeHotelClient(rooms, bookings, events)
        settings = Settings(
            api_base="http://fake",
            api_key="fake",
            port=8000,
            poll_interval_sec=1.0,
            max_rps=4.0,
            gemini_api_key="",
            auto_mode=True,
        )
        runner = HotelOperationsRunner(client, settings)
        runner.step_once()

        # Alice assigned a clean single room
        self.assertEqual(len(client.assigned), 1)
        self.assertEqual(client.assigned[0][0], "B_ARR")

        # Cleaners dispatched to at most 2 dirty unoccupied rooms, NEVER 201
        self.assertEqual(len(client.cleaned), 2)
        self.assertNotIn(201, client.cleaned)

        # Message replied & repair dispatched to room 201
        self.assertEqual(len(client.replied), 1)
        self.assertFalse(client.replied[0]["escalate"])
        self.assertEqual(client.repaired, [201])

        # Notice captured
        snap = runner.get_snapshot()
        self.assertEqual(len(snap["notices"]), 1)
        self.assertEqual(snap["notices"][0]["text"], "VIP arriving at 14:00")


if __name__ == "__main__":
    unittest.main()

"""
CBIT PTE LTD — Step 3 Practice: "Run a Pretend Hotel for a Day" (Python)

Goal:
    Simulate one day of hotel operations cleanly in ~30 minutes.
    Focus on:
      1. Clear state modeling (RoomStatus, Room, Booking, Hotel)
      2. Edge-case handling (no available room, dirty room, invalid checkout, etc.)
      3. Accurate End-of-Day (EOD) summary

Suggested 30-minute pacing:
    - 0-5 min:  Read requirements & design classes/states
    - 5-20 min: Implement check-in, check-out, housekeeping, maintenance, extras
    - 20-27 min: Implement EOD report & run tests (`python -m unittest test_hotel_practice.py`)
    - 27-30 min: Clean up edge cases and output formatting
"""

from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional


class RoomType(str, Enum):
    SINGLE = "SINGLE"
    DOUBLE = "DOUBLE"
    SUITE = "SUITE"


class RoomStatus(str, Enum):
    AVAILABLE = "AVAILABLE"
    OCCUPIED = "OCCUPIED"
    DIRTY = "DIRTY"
    MAINTENANCE = "MAINTENANCE"


@dataclass
class Room:
    number: int
    room_type: RoomType
    nightly_rate: float
    status: RoomStatus = RoomStatus.AVAILABLE


@dataclass
class Booking:
    guest_name: str
    room_number: int
    nights: int
    extras_total: float = 0.0
    checked_out: bool = False


class Hotel:
    def __init__(self, name: str, rooms: List[Room]):
        self.name = name
        self.rooms: Dict[int, Room] = {room.number: room for room in rooms}
        self.active_bookings: Dict[int, Booking] = {}  # room_number -> Booking
        self.completed_bookings: List[Booking] = []
        self.unfulfilled_requests: List[str] = []
        self.total_revenue: float = 0.0

    def find_available_room(self, room_type: RoomType) -> Optional[Room]:
        """Return the lowest-numbered AVAILABLE room of the given type, or None."""
        # TODO: Implement
        raise NotImplementedError

    def check_in(self, guest_name: str, room_type: RoomType, nights: int) -> Optional[Booking]:
        """
        Check a guest into an AVAILABLE room of `room_type` for `nights` (> 0).
        - If no room is available, record a note in `self.unfulfilled_requests` and return None.
        - Otherwise, mark room OCCUPIED, store in `self.active_bookings`, and return the Booking.
        """
        # TODO: Implement
        raise NotImplementedError

    def add_extra_charge(self, room_number: int, amount: float, description: str = "") -> bool:
        """
        Add room service / extra charge (amount > 0) to an active booking.
        Return True if applied, False if room is not currently occupied or amount <= 0.
        """
        # TODO: Implement
        raise NotImplementedError

    def check_out(self, room_number: int) -> Optional[float]:
        """
        Check out the guest in `room_number`:
        - Return None if `room_number` has no active booking.
        - Calculate bill: (room.nightly_rate * booking.nights) + booking.extras_total.
        - Add bill to `self.total_revenue`.
        - Mark booking `checked_out = True`, move to `self.completed_bookings`.
        - Set room status to `RoomStatus.DIRTY` (must be cleaned before next check-in!).
        - Return the final bill amount.
        """
        # TODO: Implement
        raise NotImplementedError

    def clean_room(self, room_number: int) -> bool:
        """
        Housekeeping cleans a DIRTY room -> sets status to AVAILABLE.
        Return True if cleaned, False if room doesn't exist or isn't DIRTY.
        """
        # TODO: Implement
        raise NotImplementedError

    def set_maintenance(self, room_number: int, in_maintenance: bool) -> bool:
        """
        Put an AVAILABLE or DIRTY room into MAINTENANCE, or return a MAINTENANCE room to AVAILABLE.
        Cannot put an OCCUPIED room into maintenance. Return True on success, False otherwise.
        """
        # TODO: Implement
        raise NotImplementedError

    def daily_summary(self) -> Dict[str, object]:
        """
        Return an End-of-Day summary dictionary with:
          - "total_revenue": float
          - "occupied_count": int
          - "available_count": int
          - "dirty_count": int
          - "maintenance_count": int
          - "occupancy_rate": float (0.0 to 100.0, percentage of total rooms currently occupied)
          - "completed_checkouts": int
          - "unfulfilled_requests": int
        """
        # TODO: Implement
        raise NotImplementedError


def run_sample_day() -> None:
    rooms = [
        Room(101, RoomType.SINGLE, 100.0),
        Room(102, RoomType.SINGLE, 100.0),
        Room(201, RoomType.DOUBLE, 150.0),
        Room(301, RoomType.SUITE, 300.0),
    ]
    hotel = Hotel("CBIT Grand Hotel", rooms)

    # Simulate a day of operations
    b1 = hotel.check_in("Alice", RoomType.SINGLE, nights=2)
    b2 = hotel.check_in("Bob", RoomType.DOUBLE, nights=1)
    hotel.add_extra_charge(101, 25.0, "Breakfast")
    bill_bob = hotel.check_out(201)
    hotel.clean_room(201)
    b3 = hotel.check_in("Charlie", RoomType.DOUBLE, nights=3)

    print("Bob's bill:", bill_bob)
    print("EOD Summary:", hotel.daily_summary())


if __name__ == "__main__":
    run_sample_day()

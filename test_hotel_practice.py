import unittest
from hotel_practice import Hotel, Room, RoomStatus, RoomType


def make_sample_hotel() -> Hotel:
    return Hotel(
        "Test Hotel",
        [
            Room(101, RoomType.SINGLE, 100.0),
            Room(102, RoomType.SINGLE, 100.0),
            Room(201, RoomType.DOUBLE, 150.0),
            Room(301, RoomType.SUITE, 300.0),
        ],
    )


class TestHotelPractice(unittest.TestCase):
    def test_check_in_and_overbooking(self):
        hotel = make_sample_hotel()
        b1 = hotel.check_in("Alice", RoomType.SUITE, 2)
        self.assertIsNotNone(b1)
        self.assertEqual(b1.room_number, 301)
        self.assertEqual(hotel.rooms[301].status, RoomStatus.OCCUPIED)

        # Second suite request should fail gracefully
        b2 = hotel.check_in("Bob", RoomType.SUITE, 1)
        self.assertIsNone(b2)
        self.assertEqual(len(hotel.unfulfilled_requests), 1)

    def test_checkout_marks_room_dirty_and_blocks_recheckin(self):
        hotel = make_sample_hotel()
        hotel.check_in("Alice", RoomType.DOUBLE, 2)
        hotel.add_extra_charge(201, 40.0, "Room service")

        bill = hotel.check_out(201)
        self.assertEqual(bill, 340.0)
        self.assertEqual(hotel.rooms[201].status, RoomStatus.DIRTY)

        # Cannot check in while DIRTY
        self.assertIsNone(hotel.check_in("Bob", RoomType.DOUBLE, 1))

        # Clean room -> now AVAILABLE
        self.assertTrue(hotel.clean_room(201))
        self.assertEqual(hotel.rooms[201].status, RoomStatus.AVAILABLE)
        self.assertIsNotNone(hotel.check_in("Bob", RoomType.DOUBLE, 1))

    def test_invalid_operations(self):
        hotel = make_sample_hotel()
        self.assertIsNone(hotel.check_out(101))  # Not occupied
        self.assertFalse(hotel.add_extra_charge(101, 20.0))  # Not occupied
        self.assertFalse(hotel.clean_room(101))  # Not dirty
        self.assertIsNone(hotel.check_in("BadNights", RoomType.SINGLE, 0))

    def test_maintenance_rules(self):
        hotel = make_sample_hotel()
        hotel.check_in("Alice", RoomType.SINGLE, 1)
        # Cannot put occupied room in maintenance
        self.assertFalse(hotel.set_maintenance(101, True))
        # Available room can go to maintenance and back
        self.assertTrue(hotel.set_maintenance(102, True))
        self.assertEqual(hotel.rooms[102].status, RoomStatus.MAINTENANCE)
        self.assertTrue(hotel.set_maintenance(102, False))
        self.assertEqual(hotel.rooms[102].status, RoomStatus.AVAILABLE)

    def test_daily_summary(self):
        hotel = make_sample_hotel()
        hotel.check_in("Alice", RoomType.SINGLE, 2)   # 101 occupied
        hotel.check_in("Bob", RoomType.DOUBLE, 1)     # 201 occupied
        hotel.check_out(201)                          # 201 dirty, +150 revenue
        hotel.set_maintenance(301, True)              # 301 maintenance

        summary = hotel.daily_summary()
        self.assertEqual(summary["total_revenue"], 150.0)
        self.assertEqual(summary["occupied_count"], 1)
        self.assertEqual(summary["available_count"], 1)
        self.assertEqual(summary["dirty_count"], 1)
        self.assertEqual(summary["maintenance_count"], 1)
        self.assertAlmostEqual(summary["occupancy_rate"], 25.0)
        self.assertEqual(summary["completed_checkouts"], 1)
        self.assertEqual(summary["unfulfilled_requests"], 0)


if __name__ == "__main__":
    unittest.main()

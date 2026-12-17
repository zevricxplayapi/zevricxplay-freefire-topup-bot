import tempfile
import unittest
from pathlib import Path

import bot


class OrderStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        bot.DB_PATH = Path(self.temp_dir.name) / "test.sqlite3"
        bot.init_db()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_order_status_requires_expected_current_state(self):
        order_id = bot.create_order(
            123, "tester", {"id": "diamonds_100", "name": "100 Diamonds", "price_inr": 80}, "12345678"
        )
        self.assertTrue(bot.transition_order(order_id, "awaiting_payment", "pending_review"))
        self.assertFalse(bot.transition_order(order_id, "awaiting_payment", "approved"))
        self.assertEqual(bot.get_order(order_id)["status"], "pending_review")

    def test_sessions_persist_until_cleared(self):
        bot.set_stage(123, "uid:diamonds_100")
        self.assertEqual(bot.get_stage(123), "uid:diamonds_100")
        bot.set_stage(123, None)
        self.assertEqual(bot.get_stage(123), "")

    def test_user_orders_are_scoped_to_owner(self):
        pack = {"id": "diamonds_100", "name": "100 Diamonds", "price_inr": 80}
        bot.create_order(123, "tester", pack, "12345678")
        self.assertEqual(len(bot.user_orders(123)), 1)
        self.assertEqual(bot.user_orders(456), [])


if __name__ == "__main__":
    unittest.main()

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import bot


class OrderStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        bot.DB_PATH = Path(self.temp_dir.name) / "test.sqlite3"
        self.original_catalog_path = bot.CATALOG_PATH
        self.original_admin_ids = bot.ADMIN_IDS
        bot.init_db()

    def tearDown(self):
        bot.CATALOG_PATH = self.original_catalog_path
        bot.ADMIN_IDS = self.original_admin_ids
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

    def test_paid_button_moves_owner_to_proof_step(self):
        order_id = bot.create_order(
            123, "tester", {"id": "diamonds_100", "name": "100 Diamonds", "price_inr": 80}, "12345678"
        )
        update = {
            "callback_query": {
                "id": "callback-1",
                "from": {"id": 123},
                "message": {"chat": {"id": 123}},
                "data": f"paid:{order_id}",
            }
        }
        with patch.object(bot, "send_message") as send_message, patch.object(bot, "telegram_api"):
            bot.process_callback(update)
        self.assertEqual(bot.get_stage(123), f"proof:{order_id}")
        send_message.assert_called_once()

    def test_uncaptioned_photo_does_not_crash(self):
        message = {
            "from": {"id": 123},
            "chat": {"id": 123},
            "photo": [{"file_id": "photo-id"}],
        }
        with patch.object(bot, "send_message") as send_message:
            bot.process_message(message)
        send_message.assert_called_once()

    def test_failed_admin_notification_reopens_payment_proof_step(self):
        order_id = bot.create_order(
            123, "tester", {"id": "diamonds_100", "name": "100 Diamonds", "price_inr": 80}, "12345678"
        )
        with patch.object(bot, "notify_admins", return_value=0), patch.object(bot, "send_message"):
            bot.save_payment_proof(123, order_id, proof_text="reference")
        self.assertEqual(bot.get_order(order_id)["status"], "awaiting_payment")

    def test_missing_persistent_catalog_is_seeded_from_repository_defaults(self):
        bot.CATALOG_PATH = Path(self.temp_dir.name) / "data" / "catalog.json"
        bot.ensure_catalog()
        self.assertEqual(bot.load_catalog()[0]["id"], "diamonds_100")

    def test_usdt_quote_applies_five_percent_and_rounds_up_to_cents(self):
        bot.set_setting("usdt_inr_rate", "85")
        quote = bot.quote_payment(
            {"id": "test", "name": "Test pack", "price_inr": 80}, "usdt"
        )
        self.assertEqual(quote, "0.99")

    def test_payment_method_creates_order_with_exact_usdt_amount(self):
        bot.set_setting("usdt_inr_rate", "85")
        bot.set_setting("payment_qr_file_id_usdt", "private-telegram-file-id")
        bot.set_stage(123, "method:diamonds_100:12345678")
        update = {
            "callback_query": {
                "id": "callback-usdt",
                "from": {"id": 123, "username": "tester"},
                "message": {"chat": {"id": 123}},
                "data": "method:usdt",
            }
        }
        with patch.object(bot, "telegram_api") as telegram_api, patch.object(bot, "answer_callback"):
            bot.process_callback(update)
        order = bot.user_orders(123)[0]
        self.assertEqual(order["payment_method"], "usdt")
        self.assertEqual(order["payment_amount"], "0.99")
        self.assertEqual(order["status"], "awaiting_payment")
        telegram_api.assert_called_once()

    def test_upi_and_usdt_qrs_are_stored_separately(self):
        bot.ADMIN_IDS = {123}
        with patch.object(bot, "send_message"):
            for method, file_id in (("upi", "upi-file-id"), ("usdt", "usdt-file-id")):
                bot.process_message({
                    "from": {"id": 123},
                    "chat": {"id": 123},
                    "photo": [{"file_id": file_id}],
                    "caption": f"/setqr {method}",
                })
        self.assertEqual(bot.get_setting("payment_qr_file_id_upi"), "upi-file-id")
        self.assertEqual(bot.get_setting("payment_qr_file_id_usdt"), "usdt-file-id")


if __name__ == "__main__":
    unittest.main()

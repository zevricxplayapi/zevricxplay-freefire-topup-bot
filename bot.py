"""Zevricxplay Free Fire MAX order bot (Telegram Bot API, stdlib only)."""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import time
import urllib.error
import urllib.request
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from pathlib import Path
from typing import Any, Iterator

ROOT = Path(__file__).resolve().parent
CATALOG_PATH = Path(os.environ.get("CATALOG_PATH", ROOT / "catalog.json"))
DB_PATH = Path(os.environ.get("DB_PATH", ROOT / "bot_data.sqlite3"))
SUPPORT_USERNAME = os.environ.get("SUPPORT_USERNAME", "just_zevric").lstrip("@")
BOT_TOKEN = ""
ADMIN_IDS: set[int] = set()
API_BASE = ""
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("zevricxplay")


def load_dotenv() -> None:
    env_path = ROOT / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("\"'").strip())


@contextmanager
def db_connection() -> Iterator[sqlite3.Connection]:
    connection = sqlite3.connect(DB_PATH, timeout=30)
    connection.row_factory = sqlite3.Row
    try:
        yield connection
        connection.commit()
    finally:
        connection.close()


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with db_connection() as db:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                username TEXT NOT NULL DEFAULT '',
                pack_id TEXT NOT NULL,
                pack_name TEXT NOT NULL,
                price_inr INTEGER NOT NULL,
                player_uid TEXT NOT NULL,
                payment_method TEXT NOT NULL DEFAULT 'upi',
                payment_amount TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS orders_user_id_idx ON orders(user_id, id DESC);
            CREATE INDEX IF NOT EXISTS orders_status_idx ON orders(status, id DESC);
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS sessions (user_id INTEGER PRIMARY KEY, stage TEXT NOT NULL);
            """
        )
        columns = {row["name"] for row in db.execute("PRAGMA table_info(orders)")}
        if "payment_method" not in columns:
            db.execute("ALTER TABLE orders ADD COLUMN payment_method TEXT NOT NULL DEFAULT 'upi'")
        if "payment_amount" not in columns:
            db.execute("ALTER TABLE orders ADD COLUMN payment_amount TEXT NOT NULL DEFAULT ''")


def get_setting(key: str, default: str = "") -> str:
    with db_connection() as db:
        row = db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(key: str, value: str) -> None:
    with db_connection() as db:
        db.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


def set_stage(user_id: int, stage: str | None) -> None:
    with db_connection() as db:
        if stage is None:
            db.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        else:
            db.execute(
                "INSERT INTO sessions(user_id, stage) VALUES(?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET stage = excluded.stage",
                (user_id, stage),
            )


def get_stage(user_id: int) -> str:
    with db_connection() as db:
        row = db.execute("SELECT stage FROM sessions WHERE user_id = ?", (user_id,)).fetchone()
    return row["stage"] if row else ""


def load_catalog() -> list[dict[str, Any]]:
    with CATALOG_PATH.open(encoding="utf-8") as file:
        data = json.load(file)
    packs = data.get("packs")
    if not isinstance(packs, list) or not packs:
        raise ValueError("catalog.json must contain a non-empty 'packs' list")
    for pack in packs:
        if not isinstance(pack.get("id"), str) or not isinstance(pack.get("name"), str):
            raise ValueError("Every pack needs string 'id' and 'name' fields")
        if not isinstance(pack.get("price_inr"), int) or pack["price_inr"] < 1:
            raise ValueError(f"Pack {pack.get('id')} needs a positive integer price_inr")
    return packs


def ensure_catalog() -> None:
    if CATALOG_PATH.exists():
        return
    default_catalog = ROOT / "catalog.json"
    if CATALOG_PATH.resolve() == default_catalog.resolve():
        raise FileNotFoundError(f"Default pack catalog not found: {default_catalog}")
    CATALOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CATALOG_PATH.write_bytes(default_catalog.read_bytes())


def save_catalog(packs: list[dict[str, Any]]) -> None:
    temporary = CATALOG_PATH.with_suffix(CATALOG_PATH.suffix + ".tmp")
    temporary.write_text(json.dumps({"packs": packs}, indent=2) + "\n", encoding="utf-8")
    temporary.replace(CATALOG_PATH)


def get_pack(pack_id: str) -> dict[str, Any] | None:
    return next((pack for pack in load_catalog() if pack["id"] == pack_id), None)


def create_order(user_id: int, username: str, pack: dict[str, Any], player_uid: str,
                 payment_method: str = "upi", payment_amount: str = "") -> int:
    created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with db_connection() as db:
        cursor = db.execute(
            "INSERT INTO orders(user_id, username, pack_id, pack_name, price_inr, player_uid, "
            "payment_method, payment_amount, status, created_at) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, 'awaiting_payment', ?)",
            (user_id, username, pack["id"], pack["name"], pack["price_inr"], player_uid,
             payment_method, payment_amount, created_at),
        )
        return int(cursor.lastrowid)


def get_order(order_id: int) -> dict[str, Any] | None:
    with db_connection() as db:
        row = db.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    return dict(row) if row else None


def transition_order(order_id: int, expected: str, new_status: str) -> bool:
    with db_connection() as db:
        cursor = db.execute(
            "UPDATE orders SET status = ? WHERE id = ? AND status = ?",
            (new_status, order_id, expected),
        )
        return cursor.rowcount == 1


def user_orders(user_id: int, limit: int = 5) -> list[dict[str, Any]]:
    with db_connection() as db:
        rows = db.execute(
            "SELECT * FROM orders WHERE user_id = ? ORDER BY id DESC LIMIT ?", (user_id, limit)
        ).fetchall()
    return [dict(row) for row in rows]


def admin_orders() -> list[dict[str, Any]]:
    with db_connection() as db:
        rows = db.execute(
            "SELECT * FROM orders WHERE status IN ('pending_review', 'approved') ORDER BY id ASC LIMIT 30"
        ).fetchall()
    return [dict(row) for row in rows]


def active_order_count(user_id: int) -> int:
    with db_connection() as db:
        row = db.execute(
            "SELECT COUNT(*) AS count FROM orders WHERE user_id = ? "
            "AND status IN ('awaiting_payment', 'pending_review', 'approved', 'delivering')",
            (user_id,),
        ).fetchone()
    return int(row["count"])


def telegram_api(method: str, params: dict[str, Any] | None = None,
                 files: dict[str, Path] | None = None) -> Any:
    if not API_BASE:
        raise RuntimeError("Telegram API is not configured")
    params = params or {}
    headers: dict[str, str] = {}
    if files:
        boundary = uuid.uuid4().hex
        chunks: list[bytes] = []
        for key, value in params.items():
            if isinstance(value, (dict, list)):
                value = json.dumps(value, ensure_ascii=False)
            chunks.extend([
                f"--{boundary}\r\n".encode(),
                f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode(),
                str(value).encode(), b"\r\n",
            ])
        for field, path in files.items():
            mime = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
            chunks.extend([
                f"--{boundary}\r\n".encode(),
                f'Content-Disposition: form-data; name="{field}"; filename="{path.name}"\r\n'.encode(),
                f"Content-Type: {mime}\r\n\r\n".encode(), path.read_bytes(), b"\r\n",
            ])
        chunks.append(f"--{boundary}--\r\n".encode())
        body = b"".join(chunks)
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    else:
        body = json.dumps(params, ensure_ascii=False).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(f"{API_BASE}/{method}", data=body, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
        raise RuntimeError(f"Telegram API request {method} failed: {error}") from error
    if not payload.get("ok"):
        raise RuntimeError(f"Telegram API request {method} failed: {payload.get('description', 'unknown error')}")
    return payload.get("result")


def send_message(chat_id: int, text: str, keyboard: list[list[dict[str, str]]] | None = None) -> Any:
    params: dict[str, Any] = {"chat_id": chat_id, "text": text}
    if keyboard is not None:
        params["reply_markup"] = {"inline_keyboard": keyboard}
    return telegram_api("sendMessage", params)


def support_button() -> list[dict[str, str]]:
    return [{"text": "🆘 Help / Support", "url": f"https://t.me/{SUPPORT_USERNAME}"}]


def main_menu(chat_id: int, text: str = "Zevricxplay mein welcome! Free Fire MAX top-up ke liye option chunein.") -> None:
    send_message(chat_id, text, [
        [{"text": "💎 Top-up packs", "callback_data": "catalog"}],
        [{"text": "📦 My orders", "callback_data": "my_orders"}],
        support_button(),
    ])


def order_summary(order: dict[str, Any]) -> str:
    username = f"@{order['username']}" if order["username"] else "(no username)"
    payment_method = order.get("payment_method", "upi").upper()
    payment_amount = order.get("payment_amount") or str(order["price_inr"])
    currency = "USDT" if payment_method == "USDT" else "INR"
    return (
        f"Order #{order['id']}\nCustomer: {username} (ID {order['user_id']})\n"
        f"Pack: {order['pack_name']}\nAmount to verify: {currency} {payment_amount} ({payment_method})\n"
        f"Player UID: {order['player_uid']}"
    )


def status_label(status: str) -> str:
    return {
        "awaiting_payment": "Payment pending",
        "pending_review": "Payment review pending",
        "approved": "Payment approved — code pending",
        "delivering": "Code delivery in progress",
        "delivered": "Redeem code delivered",
        "rejected": "Payment proof rejected",
    }.get(status, status)


def notify_admins(order: dict[str, Any], proof_text: str | None = None,
                  proof_photo_id: str | None = None) -> int:
    keyboard = [[
        {"text": "✅ Approve", "callback_data": f"approve:{order['id']}"},
        {"text": "❌ Reject", "callback_data": f"reject:{order['id']}"},
    ]]
    sent = 0
    for admin_id in ADMIN_IDS:
        try:
            if proof_photo_id:
                telegram_api("sendPhoto", {
                    "chat_id": admin_id,
                    "photo": proof_photo_id,
                    "caption": order_summary(order),
                    "reply_markup": {"inline_keyboard": keyboard},
                })
            else:
                send_message(admin_id, order_summary(order) + f"\nPayment reference: {proof_text or '(not provided)'}", keyboard)
            sent += 1
        except RuntimeError:
            log.exception("Could not notify admin %s for order %s", admin_id, order["id"])
    return sent


def save_payment_proof(user_id: int, order_id: int, proof_text: str | None = None,
                       proof_photo_id: str | None = None) -> None:
    order = get_order(order_id)
    if not order or order["user_id"] != user_id or order["status"] != "awaiting_payment":
        set_stage(user_id, None)
        send_message(user_id, "Is order ke liye proof accept nahi ho sakta. My orders check karein ya support se baat karein.")
        return
    if not transition_order(order_id, "awaiting_payment", "pending_review"):
        send_message(user_id, "Is order ka payment proof pehle hi submit ho chuka hai.")
        set_stage(user_id, None)
        return
    order = get_order(order_id)
    sent = notify_admins(order, proof_text, proof_photo_id)
    set_stage(user_id, None)
    if sent:
        send_message(user_id, f"✅ Payment proof order #{order_id} ke liye admin ko bhej diya. Approval ke baad redeem code yahin milega.")
    else:
        log.error("No admin received proof for order %s", order_id)
        transition_order(order_id, "pending_review", "awaiting_payment")
        send_message(user_id, "Proof submit nahi ho saka kyunki admin tak notification nahi pahunchi. Support se contact karein.", [support_button()])


def render_catalog(chat_id: int) -> None:
    packs = load_catalog()
    keyboard = [[{"text": f"{pack['name']} — ₹{pack['price_inr']}", "callback_data": f"pack:{pack['id']}"}]
                for pack in packs]
    keyboard.append(support_button())
    send_message(chat_id, "Apna Free Fire MAX pack chunein. Prices INR mein hain:", keyboard)


def payment_methods_keyboard() -> list[list[dict[str, str]]]:
    methods = []
    if get_setting("payment_qr_file_id_upi"):
        methods.append([{"text": "🇮🇳 UPI (INR)", "callback_data": "method:upi"}])
    if get_setting("payment_qr_file_id_usdt") and get_setting("usdt_inr_rate"):
        methods.append([{"text": "₮ USDT (+5% service markup)", "callback_data": "method:usdt"}])
    methods.append([{"text": "Cancel", "callback_data": "cancel"}])
    return methods


def quote_payment(pack: dict[str, Any], method: str) -> str:
    if method == "upi":
        return str(pack["price_inr"])
    if method != "usdt":
        raise ValueError("Unsupported payment method")
    try:
        rate = Decimal(get_setting("usdt_inr_rate"))
    except InvalidOperation as error:
        raise ValueError("USDT/INR rate is not configured") from error
    if rate <= 0:
        raise ValueError("USDT/INR rate must be positive")
    amount = Decimal(pack["price_inr"]) / rate * Decimal("1.05")
    return str(amount.quantize(Decimal("0.01"), rounding=ROUND_CEILING))


def render_orders(chat_id: int, user_id: int) -> None:
    orders = user_orders(user_id)
    if not orders:
        send_message(chat_id, "Abhi koi order nahi hai.", [[{"text": "💎 Packs dekhein", "callback_data": "catalog"}], support_button()])
        return
    lines = ["Aapke recent orders:"]
    for order in orders:
        lines.append(f"#{order['id']} · {order['pack_name']} · INR {order['price_inr']} · {status_label(order['status'])}")
    send_message(chat_id, "\n".join(lines), [[{"text": "💎 New order", "callback_data": "catalog"}], support_button()])


def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS


def answer_callback(callback_id: str, text: str = "") -> None:
    telegram_api("answerCallbackQuery", {"callback_query_id": callback_id, "text": text})


def process_callback(update: dict[str, Any]) -> None:
    query = update["callback_query"]
    sender_id = int(query["from"]["id"])
    chat_id = int(query["message"]["chat"]["id"])
    data = query.get("data", "")
    if data == "catalog":
        render_catalog(chat_id)
        answer_callback(query["id"])
        return
    if data == "my_orders":
        render_orders(chat_id, sender_id)
        answer_callback(query["id"])
        return
    if data.startswith("pack:"):
        pack = get_pack(data.partition(":")[2])
        if not pack:
            answer_callback(query["id"], "Pack nahi mila")
            return
        if active_order_count(sender_id) >= 3:
            answer_callback(query["id"], "Pehle apne current orders complete karein")
            return
        set_stage(sender_id, f"uid:{pack['id']}")
        send_message(chat_id, f"Aapne {pack['name']} (₹{pack['price_inr']}) chuna. Ab apna Free Fire MAX Player UID bhejein. Password/OTP kabhi nahi maanga jayega.", [[{"text": "Cancel", "callback_data": "cancel"}]])
        answer_callback(query["id"])
        return
    if data == "cancel":
        set_stage(sender_id, None)
        main_menu(chat_id, "Order cancel kar diya.")
        answer_callback(query["id"])
        return
    if data.startswith("method:"):
        method = data.partition(":")[2]
        stage = get_stage(sender_id)
        if method not in {"upi", "usdt"} or not stage.startswith("method:"):
            answer_callback(query["id"], "Order session expire ho gaya. Dobara pack chunein.")
            return
        _, _, session = stage.partition(":")
        pack_id, separator, player_uid = session.partition(":")
        pack = get_pack(pack_id) if separator else None
        qr_file_id = get_setting(f"payment_qr_file_id_{method}")
        if not pack or not player_uid.isdigit() or not qr_file_id:
            set_stage(sender_id, None)
            answer_callback(query["id"], "Payment method abhi available nahi")
            return
        if method == "usdt" and not get_setting("usdt_inr_rate"):
            answer_callback(query["id"], "USDT rate abhi set nahi hai")
            return
        amount = quote_payment(pack, method)
        order_id = create_order(
            sender_id,
            query["from"].get("username", ""),
            pack,
            player_uid,
            method,
            amount,
        )
        set_stage(sender_id, None)
        amount_text = f"{amount} USDT" if method == "usdt" else f"₹{amount}"
        network_note = (
            "\nNetwork: apne wallet mein QR scan karke selected network verify karein; galat network se payment na karein."
            if method == "usdt" else ""
        )
        telegram_api("sendPhoto", {
            "chat_id": chat_id,
            "photo": qr_file_id,
            "caption": (
                f"Order #{order_id}\nPack: {pack['name']}\nPayment: {amount_text}\n"
                f"Player UID: {player_uid}{network_note}\n\n"
                "Exact amount bhejein. Payment ke baad proof button dabayein. Admin payment verify karega."
            ),
            "reply_markup": {"inline_keyboard": [[
                {"text": "✅ I have paid — submit proof", "callback_data": f"paid:{order_id}"}
            ]]},
        })
        answer_callback(query["id"])
        return
    if data.startswith("paid:"):
        raw_order_id = data.partition(":")[2]
        if not raw_order_id.isdigit():
            answer_callback(query["id"], "Invalid order")
            return
        order_id = int(raw_order_id)
        order = get_order(order_id)
        if not order or order["user_id"] != sender_id or order["status"] != "awaiting_payment":
            answer_callback(query["id"], "Order nahi mila ya pehle hi submit ho chuka hai")
            return
        set_stage(sender_id, f"proof:{order_id}")
        send_message(chat_id, "Payment ka screenshot/photo ya transaction reference yahin bhejein. Admin payment verify karke approve karega.")
        answer_callback(query["id"])
        return
    if data.startswith(("approve:", "reject:")):
        if not is_admin(sender_id):
            answer_callback(query["id"], "Admin only")
            return
        action, _, raw_order_id = data.partition(":")
        if not raw_order_id.isdigit():
            answer_callback(query["id"], "Invalid order")
            return
        order_id = int(raw_order_id)
        target = "approved" if action == "approve" else "rejected"
        if not transition_order(order_id, "pending_review", target):
            answer_callback(query["id"], "Order already handled or not found")
            return
        order = get_order(order_id)
        if action == "approve":
            send_message(order["user_id"], f"✅ Order #{order_id} ka payment approve ho gaya. Redeem code ke liye admin processing kar raha hai.")
            answer_callback(query["id"], "Payment approved")
        else:
            send_message(order["user_id"], f"❌ Order #{order_id} ka payment proof approve nahi hua. Sahi proof ke saath naya order submit karein ya support se baat karein.", [support_button()])
            answer_callback(query["id"], "Order rejected")
        telegram_api("editMessageReplyMarkup", {
            "chat_id": chat_id,
            "message_id": query["message"]["message_id"],
            "reply_markup": {"inline_keyboard": []},
        })
        return
    answer_callback(query["id"], "Unknown option")


def handle_admin_command(message: dict[str, Any], text: str, user_id: int, chat_id: int) -> bool:
    command = text.split(maxsplit=1)[0].split("@", 1)[0].lower()
    if command not in {"/price", "/orders", "/deliver", "/setqr", "/usdtrate"}:
        return False
    if not is_admin(user_id):
        send_message(chat_id, "Ye command sirf bot admin chala sakta hai.")
        return True
    if command == "/setqr":
        send_message(chat_id, "QR image ko caption `/setqr upi` ya `/setqr usdt` ke saath bhejein.")
    elif command == "/usdtrate":
        parts = text.split()
        try:
            rate = Decimal(parts[1]) if len(parts) == 2 else Decimal("0")
        except InvalidOperation:
            rate = Decimal("0")
        if not Decimal("1") <= rate <= Decimal("1000"):
            send_message(chat_id, "Use: `/usdtrate INR_per_USDT`\nExample: `/usdtrate 85` (apne current rate ke hisaab se set karein)")
            return True
        normalized_rate = format(rate.normalize(), "f")
        set_setting("usdt_inr_rate", normalized_rate)
        send_message(chat_id, f"✅ USDT conversion rate ₹{normalized_rate} per USDT set hai. Checkout par 5% service markup lagega.")
    elif command == "/price":
        parts = text.split()
        if len(parts) != 3 or not parts[2].isdigit() or not 1 <= int(parts[2]) <= 100000:
            send_message(chat_id, "Use: `/price pack_id amount_inr`\nExample: `/price diamonds_100 80`")
            return True
        pack_id, amount = parts[1], int(parts[2])
        packs = load_catalog()
        pack = next((item for item in packs if item["id"] == pack_id), None)
        if not pack:
            send_message(chat_id, "Pack ID nahi mila. `catalog.json` mein IDs check karein.")
            return True
        pack["price_inr"] = amount
        save_catalog(packs)
        send_message(chat_id, f"✅ {pack['name']} ka price ₹{amount} set ho gaya.")
    elif command == "/orders":
        orders = admin_orders()
        if not orders:
            send_message(chat_id, "Koi pending review ya approved order nahi hai.")
            return True
        send_message(chat_id, "\n\n".join(order_summary(order) + f"\nStatus: {status_label(order['status'])}" for order in orders))
    elif command == "/deliver":
        parts = text.split(maxsplit=2)
        if len(parts) != 3 or not parts[1].isdigit() or not parts[2].strip():
            send_message(chat_id, "Use: `/deliver order_id redeem_code`\nExample: `/deliver 12 ABCD-1234-EFGH`")
            return True
        order_id, code = int(parts[1]), parts[2].strip()
        if len(code) > 256 or "\n" in code:
            send_message(chat_id, "Code 256 characters tak, ek hi line mein bhejein.")
            return True
        order = get_order(order_id)
        if not order or order["status"] != "approved":
            send_message(chat_id, "Order nahi mila ya payment abhi approve nahi hua.")
            return True
        if not transition_order(order_id, "approved", "delivering"):
            send_message(chat_id, "Order kisi aur admin ne handle kar diya ya status badal chuka hai.")
            return True
        try:
            send_message(order["user_id"], f"🎉 Order #{order_id} complete!\nAapka redeem code:\n{code}\n\nCode ko sirf official Free Fire MAX redemption channel par use karein.")
        except RuntimeError:
            transition_order(order_id, "delivering", "approved")
            log.exception("Code delivery failed for order %s", order_id)
            send_message(chat_id, "Customer ko code nahi bhej saka. Order approved state mein wapas hai; dobara try karein.")
            return True
        if not transition_order(order_id, "delivering", "delivered"):
            log.error("Order %s was messaged but could not be marked delivered", order_id)
            send_message(chat_id, "Code message chala gaya, lekin order status update nahi hua. Database check karein.")
            return True
        send_message(chat_id, f"✅ Code order #{order_id} ke customer ko bhej diya.")
    return True


def process_message(message: dict[str, Any]) -> None:
    user_id = int(message["from"]["id"])
    chat_id = int(message["chat"]["id"])
    text = (message.get("text") or "").strip()
    photo = message.get("photo")
    caption = (message.get("caption") or "").strip()
    caption_parts = caption.split(maxsplit=1)
    if photo and caption_parts and caption_parts[0].split("@", 1)[0].lower() == "/setqr":
        if not is_admin(user_id):
            send_message(chat_id, "QR sirf admin set kar sakta hai.")
            return
        qr_parts = caption.split()
        method = qr_parts[1].lower() if len(qr_parts) == 2 else ""
        if method not in {"upi", "usdt"}:
            send_message(chat_id, "Caption mein method likhein: `/setqr upi` ya `/setqr usdt`.")
            return
        set_setting(f"payment_qr_file_id_{method}", photo[-1]["file_id"])
        send_message(chat_id, f"✅ {method.upper()} QR set ho gaya. Customers ko ye payment option checkout par dikhega.")
        return
    if text.startswith("/") and text.split(maxsplit=1)[0].split("@", 1)[0].lower() in {"/start", "/help", "/cancel"}:
        command = text.split(maxsplit=1)[0].split("@", 1)[0].lower()
        if command == "/start":
            set_stage(user_id, None)
            main_menu(chat_id)
        elif command == "/help":
            send_message(chat_id, f"Pack aur payment method chunein, Player UID dein, QR par pay karke proof bhejein. Admin payment check karke approve karega; redeem code manually bheja jayega. Password/OTP kabhi share na karein.\nSupport: @{SUPPORT_USERNAME}", [[{"text": "💎 Top-up packs", "callback_data": "catalog"}], support_button()])
        else:
            set_stage(user_id, None)
            main_menu(chat_id, "Current step cancel kar diya.")
        return
    if text.startswith("/") and handle_admin_command(message, text, user_id, chat_id):
        return
    stage = get_stage(user_id)
    if stage.startswith("uid:"):
        player_uid = text
        if not re.fullmatch(r"[0-9]{6,20}", player_uid):
            send_message(chat_id, "Player UID 6–20 digits ka hota hai. UID dobara bhejein ya /cancel karein.")
            return
        pack = get_pack(stage[4:])
        if not pack:
            set_stage(user_id, None)
            send_message(chat_id, "Pack ab available nahi. /start karke dobara chunein.")
            return
        methods = payment_methods_keyboard()
        if len(methods) == 1:
            set_stage(user_id, None)
            send_message(chat_id, "Payment QR abhi set nahi hua hai. Payment na karein; baad mein try karein ya support se baat karein.", [support_button()])
            return
        set_stage(user_id, f"method:{pack['id']}:{player_uid}")
        send_message(chat_id, f"{pack['name']} — ₹{pack['price_inr']}. Payment method chunein:", methods)
        return
    if stage.startswith("proof:"):
        order_part = stage.partition(":")[2]
        if not order_part.isdigit():
            set_stage(user_id, None)
            send_message(chat_id, "Order session expire ho gaya. /start karein.")
            return
        order_id = int(order_part)
        if photo:
            save_payment_proof(user_id, order_id, proof_photo_id=photo[-1]["file_id"])
        elif text and not text.startswith("/"):
            save_payment_proof(user_id, order_id, proof_text=text[:500])
        else:
            send_message(chat_id, "Payment screenshot/photo ya transaction reference bhejein.")
        return
    if text:
        send_message(chat_id, "Menu use karne ke liye /start dabayein. Support ke liye button:", [support_button()])
    elif photo:
        send_message(chat_id, "Pehle order mein payment proof submit karne wala button dabayein.")


def process_update(update: dict[str, Any]) -> None:
    if "callback_query" in update:
        process_callback(update)
    elif "message" in update:
        process_message(update["message"])


def run() -> None:
    global BOT_TOKEN, ADMIN_IDS, API_BASE
    load_dotenv()
    BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
    admin_value = os.environ.get("ADMIN_USER_IDS", "").strip()
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN is required; copy .env.example to .env and set it.")
    if not admin_value:
        raise SystemExit("ADMIN_USER_IDS is required; use numeric Telegram user IDs.")
    try:
        ADMIN_IDS = {int(value.strip()) for value in admin_value.split(",") if value.strip()}
    except ValueError as error:
        raise SystemExit("ADMIN_USER_IDS must contain numeric Telegram IDs separated by commas.") from error
    if not ADMIN_IDS:
        raise SystemExit("At least one numeric ADMIN_USER_IDS value is required.")
    API_BASE = f"https://api.telegram.org/bot{BOT_TOKEN}"
    init_db()
    ensure_catalog()
    load_catalog()
    offset_value = get_setting("last_update_id", "0")
    offset = int(offset_value) + 1
    log.info("Zevricxplay bot started; allowed admin accounts: %d", len(ADMIN_IDS))
    while True:
        try:
            updates = telegram_api("getUpdates", {"offset": offset, "timeout": 25, "allowed_updates": ["message", "callback_query"]})
            for update in updates:
                try:
                    process_update(update)
                except Exception:
                    log.exception("Failed to process Telegram update %s", update.get("update_id"))
                offset = int(update["update_id"]) + 1
                set_setting("last_update_id", str(update["update_id"]))
        except Exception:
            log.exception("Polling failed; retrying in 5 seconds")
            time.sleep(5)


if __name__ == "__main__":
    run()

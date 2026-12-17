# Zevricxplay Free Fire MAX Telegram Bot

Telegram order bot for **Zevricxplay** with a pack menu, payment QR, screenshot/reference submission, manual admin review, and manual redeem-code delivery. Support: [@just_zevric](https://t.me/just_zevric).

## What it does

- Customers choose a diamond pack and submit their Free Fire MAX Player UID.
- The bot displays your payment QR and the exact amount, then accepts a payment screenshot or transaction reference.
- The bot sends the proof to configured admins with **Approve** and **Reject** buttons.
- After approval, an admin sends the redeem code with `/deliver ORDER_ID CODE`; the bot delivers it to the customer.
- Admins can update prices in the bot with `/price PACK_ID AMOUNT_INR`.
- Customers can choose a separately configured UPI or USDT QR. USDT quotes use an admin-set INR/USDT rate plus a 5% service markup.
- Customer order history, help/support button, SQLite order storage, and restart-safe polling offset.

The bot **does not create redeem codes**, verify UPI payments automatically, or ask for Free Fire passwords/OTPs. Codes must be obtained legitimately and entered by an admin. Always verify payment in your payment app before approving an order.

## Starter catalog

| Pack | Starter price |
|---|---:|
| 100 Diamonds | ₹80 |
| 310 Diamonds | ₹240 |
| 520 Diamonds | ₹400 |
| 1,060 Diamonds | ₹800 |
| 2,180 Diamonds | ₹1,600 |
| 5,600 Diamonds | ₹4,000 |

These are editable starter values, **not live-verified provider quotes**. Confirm that they match your supplier and customer market before taking orders. You can update each one in Telegram: `/price diamonds_100 80`.

## Setup

1. Create a Telegram bot with [@BotFather](https://t.me/BotFather). Keep its token private; never commit it or send it in chat.
2. Install Python 3.11 or newer. This project uses Python's standard library and needs no pip packages.
3. Copy `.env.example` to `.env`. Set `BOT_TOKEN` and `ADMIN_USER_IDS` to numeric Telegram user IDs (comma-separated for multiple admins). Do not put an `@username` in `ADMIN_USER_IDS`.
4. Run `python bot.py` and keep the process running on an always-on server.
5. From an admin account, send the UPI QR image to the bot with caption `/setqr upi`. Send the USDT QR separately with caption `/setqr usdt`. The images are stored by Telegram as file references; they are not committed here.
6. Check the starter prices and update them with `/price PACK_ID AMOUNT_INR` as needed.
7. To enable USDT checkout, set the current INR-per-USDT rate with `/usdtrate RATE` (for example `/usdtrate 85`). The bot adds a 5% service markup and rounds the USDT total up to the nearest cent. Check and update this rate regularly; the bot does not fetch live exchange rates.

The first message from an admin account to the bot may require pressing **Start**. To find the numeric Telegram ID, use a trusted ID lookup bot or your own Telegram client/API; do not share bot tokens with lookup services.

## Deploy on Railway

1. Push this repository to GitHub and create a Railway project from the repository. `railway.json` starts the bot with `python bot.py` and restarts it if it exits.
2. Add a Railway **Volume** mounted at `/data`. The bot stores its SQLite database and editable pack catalog there so orders and `/price` changes survive redeploys.
3. In the Railway service's **Variables**, add `BOT_TOKEN`, `ADMIN_USER_IDS`, and `SUPPORT_USERNAME`. Also set `DB_PATH=/data/bot_data.sqlite3` and `CATALOG_PATH=/data/catalog.json`.
4. Deploy and check the service logs for `Zevricxplay bot started`. Keep one running replica to avoid multiple polling processes.
5. Once it is running, open a private chat with the bot, press **Start**, send the UPI QR image captioned `/setqr upi`, then send the USDT QR captioned `/setqr usdt`.
6. In the bot chat, use `/usdtrate RATE` with the current INR-per-USDT rate to enable USDT checkout. Verify the USDT QR's network and destination in your wallet before accepting payments.

Continuous availability depends on the Railway plan and service settings; use an always-on plan and keep the service running. Never place the bot token or payment QR image in this repository.

## Admin commands

- `/setqr` — send this command as the caption of the QR image.
- `/setqr upi` / `/setqr usdt` — set the matching payment QR. Both must be uploaded separately in the bot's private chat.
- `/usdtrate 85` — set the INR value of one USDT; USDT checkout remains unavailable until both its QR and rate are configured. The checkout total includes a 5% service markup.
- `/price diamonds_100 80` — change one pack's price in INR. Pack IDs are in `catalog.json`.
- `/orders` — list payment reviews and approved orders awaiting codes.
- `/deliver 12 ABCD-1234-EFGH` — deliver a code for approved order 12.

## Customer flow

`/start` → **Top-up packs** → choose pack → enter Player UID → pay the displayed amount on the QR → tap **I have paid — submit proof** → send a screenshot or transaction reference → wait for admin approval and manual code delivery.

## Data and operations

- Orders, payment method/amount, admin settings, and conversation state are stored in `bot_data.sqlite3` (override with `DB_PATH`). Back up this file securely.
- Pack names and prices live in `catalog.json` (override with `CATALOG_PATH`). The `/price` command edits this file; on Railway, keep it under `/data`.
- Payment proof is forwarded to admins and is not stored in the order database. Restrict access to the bot and its hosting account.
- Use `/cancel` to clear the current customer step. A customer can have up to three unfinished orders.
- Run tests with `python -m unittest discover -s tests`.

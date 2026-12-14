#!/usr/bin/env python3
"""Create a Telethon StringSession for YOUR Telegram account (run once, in Termux or on a PC).

    pip install telethon
    python scripts/make_session.py

It asks for: api_id, api_hash (my.telegram.org), your phone number, the login code Telegram sends to your app,
and your two-step password if you have one. It prints a long string. That string IS a login to your account:
keep it secret, never commit it, and give it to the bot with  /setsession  (the message is deleted) or by setting
the TG_USER_SESSION variable.
"""
import asyncio
import os
import sys

try:
    from telethon import TelegramClient
    from telethon.sessions import StringSession
except ImportError:
    sys.exit("telethon לא מותקן. הרץ: pip install telethon")


async def main():
    api_id = int(os.environ.get("TG_API_ID") or input("api_id: ").strip())
    api_hash = os.environ.get("TG_API_HASH") or input("api_hash: ").strip()
    async with TelegramClient(StringSession(), api_id, api_hash) as client:   # asks phone / code / password
        me = await client.get_me()
        print(f"\nמחובר כ: {me.first_name} (@{me.username or '-'})")
        print("\n=== מחרוזת הסשן (שמור בסוד!) ===\n")
        print(client.session.save())
        print("\n================================")


asyncio.run(main())

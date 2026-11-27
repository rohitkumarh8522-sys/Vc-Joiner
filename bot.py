import asyncio
import json
import os
from aiohttp import web
from pyrogram import Client, filters
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from pytgcalls import PyTgCalls
from pytgcalls.types import AudioQuality, MediaStream

# Explicit event loop setup (Python 3.14 compatibility ke liye)
loop = asyncio.new_event_loop()
asyncio.set_event_loop(loop)

API_ID = int(os.environ.get("API_ID", "0"))
API_HASH = os.environ.get("API_HASH", "").strip()
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
ADMIN_ID = int(os.environ.get("ADMIN_ID", "0"))
PORT = int(os.environ.get("PORT", "10000"))

DATA_FILE = "data.json"


def load_data():
    if not os.path.exists(DATA_FILE):
        return {"group_id": None, "accounts": {}}
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"group_id": None, "accounts": {}}


def save_data(data):
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


controller_bot = Client(
    name="vc_controller_bot",
    api_id=API_ID,
    api_hash=API_HASH,
    bot_token=BOT_TOKEN,
    in_memory=True,
)

user_clients = {}   # {phone: Client}
call_clients = {}   # {phone: PyTgCalls}
user_states = {}    # {admin_id: {"step": ..., "temp": ...}}


def is_admin(_, __, update):
    user = getattr(update, "from_user", None)
    return bool(user and user.id == ADMIN_ID)


admin_filter = filters.create(is_admin)


def main_menu(data):
    grp = data.get("group_id") or "Not Set"
    acc_count = len(data.get("accounts", {}))
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("▶ Start (Mute)", callback_data="vc_start"),
            InlineKeyboardButton("⏹ Stop", callback_data="vc_stop"),
        ],
        [
            InlineKeyboardButton(f"🔗 Connect Group ({grp})", callback_data="set_group"),
        ],
        [
            InlineKeyboardButton(f"➕ Login ({acc_count})", callback_data="acc_login"),
            InlineKeyboardButton("🗑 Delete", callback_data="acc_delete"),
        ],
    ])


async def mute_account_in_vc(calls: PyTgCalls, chat_id):
    for method_name in ("mute_stream", "mute"):
        fn = getattr(calls, method_name, None)
        if callable(fn):
            try:
                await fn(chat_id)
                return
            except Exception:
                pass


async def join_vc_muted(calls: PyTgCalls, chat_id):
    silent_stream = MediaStream(
        media_path=None,
        audio_parameters=AudioQuality.HIGH,
    )
    await calls.join_group_call(chat_id, silent_stream)
    await mute_account_in_vc(calls, chat_id)


async def init_saved_accounts():
    data = load_data()
    for phone, session_str in data.get("accounts", {}).items():
        try:
            app = Client(
                name=f"acc_{phone}",
                api_id=API_ID,
                api_hash=API_HASH,
                session_string=session_str,
                in_memory=True,
            )
            calls = PyTgCalls(app)
            await app.start()
            await calls.start()
            user_clients[phone] = app
            call_clients[phone] = calls
            print(f"[INIT] Account {phone} ready.")
        except Exception as e:
            print(f"[INIT ERROR] Account {phone}: {e}")


@controller_bot.on_message(filters.private & filters.command("start") & admin_filter)
async def start_cmd(_, message):
    print(f"[CMD] /start received from {message.from_user.id}")
    data = load_data()
    await message.reply_text(
        "**Group VC Controller (Mic Mute Mode)**\nसभी अकाउंट्स बिना आवाज़ (Mute) के VC में जॉइन होंगे:",
        reply_markup=main_menu(data),
    )


@controller_bot.on_callback_query(admin_filter)
async def cb_handler(_, query):
    data = load_data()
    cb = query.data
    print(f"[CB] {cb} from {query.from_user.id}")

    if cb == "back_menu":
        temp = user_states.pop(ADMIN_ID, {}).get("temp", {})
        temp_client = temp.get("client")
        if temp_client:
            try:
                await temp_client.disconnect()
            except Exception:
                pass
        await query.message.edit_text(
            "**Group VC Controller (Mic Mute Mode)**\nमेनू चुनें:",
            reply_markup=main_menu(data),
        )

    elif cb == "set_group":
        user_states[ADMIN_ID] = {"step": "await_group", "temp": {}}
        await query.message.edit_text(
            "ग्रुप का **Chat ID** (जैसे `-1001234567890`) या **@username** भेजें:",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅ Back", callback_data="back_menu")]]),
        )

    elif cb == "acc_login":
        user_states[ADMIN_ID] = {"step": "await_phone", "temp": {}}
        await query.message.edit_text(
            "अकाउंट का **फ़ोन नंबर** देश के कोड के साथ भेजें (जैसे `+919876543210`):",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅ Back", callback_data="back_menu")]]),
        )

    elif cb == "acc_delete":
        accounts = data.get("accounts", {})
        if not accounts:
            await query.answer("कोई अकाउंट सेव नहीं है।", show_alert=True)
            return
        buttons = [
            [InlineKeyboardButton(f"❌ {phone}", callback_data=f"del_acc:{phone}")]
            for phone in accounts
        ]
        buttons.append([InlineKeyboardButton("⬅ Back", callback_data="back_menu")])
        await query.message.edit_text(
            "हटाने के लिए अकाउंट चुनें:",
            reply_markup=InlineKeyboardMarkup(buttons),
        )

    elif cb.startswith("del_acc:"):
        phone = cb.split(":", 1)[1]
        data["accounts"].pop(phone, None)
        save_data(data)

        call_clients.pop(phone, None)
        if phone in user_clients:
            try:
                await user_clients[phone].stop()
            except Exception:
                pass
            user_clients.pop(phone, None)

        await query.answer(f"{phone} डिलीट हो गया।", show_alert=True)
        await query.message.edit_text(
            "**Group VC Controller (Mic Mute Mode)**\nअकाउंट हटा दिया गया।",
            reply_markup=main_menu(load_data()),
        )

    elif cb == "vc_start":
        group_id = data.get("group_id")
        if not group_id:
            await query.answer("पहले Connect Group सेट करें!", show_alert=True)
            return
        if not call_clients:
            await query.answer("पहले कम से कम 1 अकाउंट Login करें!", show_alert=True)
            return

        await query.answer("Mute mode में VC जॉइन कराया जा रहा है...")
        joined = 0
        for phone, calls in call_clients.items():
            try:
                await join_vc_muted(calls, group_id)
                joined += 1
                await asyncio.sleep(2)
            except Exception as e:
                print(f"[JOIN ERROR] {phone}: {e}")

        await query.message.edit_text(
            f"**Start Complete:** {joined}/{len(call_clients)} अकाउंट्स म्यूट होकर VC में जॉइन हुए।",
            reply_markup=main_menu(data),
        )

    elif cb == "vc_stop":
        group_id = data.get("group_id")
        if not group_id:
            await query.answer("कोई ग्रुप कनेक्ट नहीं है।", show_alert=True)
            return

        await query.answer("VC से लीव कराया जा रहा है...")
        left = 0
        for phone, calls in call_clients.items():
            try:
                await calls.leave_group_call(group_id)
                left += 1
                await asyncio.sleep(1)
            except Exception as e:
                print(f"[LEAVE ERROR] {phone}: {e}")

        await query.message.edit_text(
            f"**Stop Complete:** {left}/{len(call_clients)} अकाउंट्स VC से बाहर निकले।",
            reply_markup=main_menu(data),
        )


@controller_bot.on_message(filters.private & filters.text & ~filters.command("start") & admin_filter)
async def text_flow(_, message):
    state = user_states.get(ADMIN_ID)
    if not state:
        return

    step = state.get("step")
    txt = message.text.strip()
    data = load_data()

    if step == "await_group":
        group_val = int(txt) if txt.lstrip("-").isdigit() else txt
        data["group_id"] = group_val
        save_data(data)
        user_states.pop(ADMIN_ID, None)
        await message.reply_text(
            f"ग्रुप सेट हो गया: `{group_val}`",
            reply_markup=main_menu(data),
        )

    elif step == "await_phone":
        temp_client = Client(
            name=f"login_{txt}",
            api_id=API_ID,
            api_hash=API_HASH,
            in_memory=True,
        )
        try:
            await temp_client.connect()
            sent = await temp_client.send_code(txt)
            user_states[ADMIN_ID] = {
                "step": "await_otp",
                "temp": {
                    "phone": txt,
                    "client": temp_client,
                    "phone_code_hash": sent.phone_code_hash,
                },
            }
            await message.reply_text("OTP भेज दिया गया है। अपना OTP लिखें:")
        except Exception as e:
            try:
                await temp_client.disconnect()
            except Exception:
                pass
            user_states.pop(ADMIN_ID, None)
            await message.reply_text(f"OTP भेजने में एरर: {e}", reply_markup=main_menu(data))

    elif step == "await_otp":
        temp = state.get("temp", {})
        client = temp.get("client")
        phone = temp.get("phone")
        code = txt.replace(" ", "")
        try:
            await client.sign_in(phone, temp.get("phone_code_hash"), code)
            session_str = await client.export_session_string()
            data["accounts"][phone] = session_str
            save_data(data)

            calls = PyTgCalls(client)
            await calls.start()
            user_clients[phone] = client
            call_clients[phone] = calls

            user_states.pop(ADMIN_ID, None)
            await message.reply_text(
                f"अकाउंट `{phone}` लॉगिन हो गया!",
                reply_markup=main_menu(load_data()),
            )
        except Exception as e:
            if "SessionPasswordNeeded" in type(e).__name__ or "2FA" in str(e):
                state["step"] = "await_2fa"
                await message.reply_text("2FA पासवर्ड भेजें:")
            else:
                try:
                    await client.disconnect()
                except Exception:
                    pass
                user_states.pop(ADMIN_ID, None)
                await message.reply_text(f"लॉगिन फ़ेल हुआ: {e}", reply_markup=main_menu(data))

    elif step == "await_2fa":
        temp = state.get("temp", {})
        client = temp.get("client")
        phone = temp.get("phone")
        try:
            await client.check_password(txt)
            session_str = await client.export_session_string()
            data["accounts"][phone] = session_str
            save_data(data)

            calls = PyTgCalls(client)
            await calls.start()
            user_clients[phone] = client
            call_clients[phone] = calls

            user_states.pop(ADMIN_ID, None)
            await message.reply_text(
                f"2FA के साथ अकाउंट `{phone}` लॉगिन हो गया!",
                reply_markup=main_menu(load_data()),
            )
        except Exception as e:
            try:
                await client.disconnect()
            except Exception:
                pass
            user_states.pop(ADMIN_ID, None)
            await message.reply_text(f"2FA फ़ेल हुआ: {e}", reply_markup=main_menu(data))


async def health_check(request):
    return web.Response(text="Bot is running")


async def start_web_server():
    app = web.Application()
    app.router.add_get("/", health_check)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()


async def main():
    await start_web_server()
    await controller_bot.start()
    me = await controller_bot.get_me()
    print(f"[BOT] Started as @{me.username} (ID: {me.id}) | ADMIN_ID={ADMIN_ID} | PORT={PORT}")
    await init_saved_accounts()
    await asyncio.Event().wait()


if __name__ == "__main__":
    try:
        loop.run_until_complete(main())
    finally:
        loop.close()

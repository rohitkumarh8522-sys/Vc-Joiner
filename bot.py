import asyncio
import json
import os
from aiohttp import web
from pyrogram import Client, filters
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from pytgcalls import PyTgCalls
from pytgcalls.types import AudioQuality, MediaStream

loop = asyncio.new_event_loop()
asyncio.set_event_loop(loop)

API_ID = int(os.environ.get("API_ID", "0"))
API_HASH = os.environ.get("API_HASH", "").strip()
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
ADMIN_ID = int(os.environ.get("ADMIN_ID", "0"))
PORT = int(os.environ.get("PORT", "10000"))

DATA_FILE = "data.json"
SILENT_FILE = "silent.wav"


def load_data():
    if not os.path.exists(DATA_FILE):
        return {"group": None, "delay": 2, "accounts": {}}
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
            d.setdefault("group", None)
            d.setdefault("delay", 2)
            d.setdefault("accounts", {})
            return d
    except Exception:
        return {"group": None, "delay": 2, "accounts": {}}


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

user_clients = {}      # {phone: Client}
call_clients = {}      # {phone: PyTgCalls}
vc_active_set = set()    # {phone} jo abhi VC me hain
user_states = {}       # {admin_id: {"step": ..., "temp": ...}}
last_vc_errors = []    # akhiri join/leave errors


def is_admin(_, __, update):
    user = getattr(update, "from_user", None)
    return bool(user and user.id == ADMIN_ID)


admin_filter = filters.create(is_admin)


def format_panel_text(data):
    total_acc = len(data.get("accounts", {}))
    ready_acc = len(call_clients)
    in_vc_acc = len([p for p in vc_active_set if p in call_clients])
    grp = data.get("group") or "Not Connected"
    delay = data.get("delay", 2)

    err_section = ""
    if last_vc_errors:
        recent = "\n".join(f"• {item}" for item in last_vc_errors[-3:])
        err_section = f"\n\n⚠️ **Last VC Errors:**\n{recent}"

    return (
        "✨ **VC Master Control Bot** ✨\n"
        "👤 **Panel:** Admin VC Controller\n"
        "🔇 **Mic Status:** Always Muted (Silent)\n\n"
        f"📊 **Accounts:** {total_acc} (Ready: {ready_acc} | In VC: {in_vc_acc})\n"
        f"🔗 **Group:** `{grp}`\n"
        f"⚡ **Join Delay:** {delay}s | **Mode:** Mute Join"
        f"{err_section}"
    )


def main_menu():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("▶ Start All", callback_data="vc_start"),
            InlineKeyboardButton("⏹ Stop All", callback_data="vc_stop"),
        ],
        [
            InlineKeyboardButton("🔗 Connect Group", callback_data="set_group"),
        ],
        [
            InlineKeyboardButton("⚙️ Delay Settings", callback_data="set_delay"),
        ],
        [
            InlineKeyboardButton("📱 Phone Login", callback_data="acc_login"),
        ],
        [
            InlineKeyboardButton("🗑 Delete Account", callback_data="acc_delete"),
        ],
    ])


async def ensure_silent_audio():
    if os.path.exists(SILENT_FILE) and os.path.getsize(SILENT_FILE) > 100:
        return SILENT_FILE
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=48000:cl=mono",
            "-t",
            "3",
            "-acodec",
            "pcm_s16le",
            SILENT_FILE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await proc.communicate()
        if os.path.exists(SILENT_FILE) and os.path.getsize(SILENT_FILE) > 100:
            return SILENT_FILE
    except Exception as e:
        print(f"[FFMPEG ERROR] {e}")
    return SILENT_FILE


async def prepare_group_target(client: Client, group_val):
    if isinstance(group_val, int):
        return group_val

    s = str(group_val).strip()
    if s.lstrip("-").isdigit():
        return int(s)

    if "t.me/+" in s or "joinchat/" in s:
        try:
            chat = await client.join_chat(s)
            return chat.id
        except Exception:
            return s

    if "t.me/" in s:
        username = s.rstrip("/").split("/")[-1]
        if not username.startswith("+"):
            s = f"@{username}"

    try:
        chat = await client.get_chat(s)
        return chat.id
    except Exception:
        return s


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
    media_path = await ensure_silent_audio()
    stream = MediaStream(
        media_path,
        audio_parameters=AudioQuality.HIGH,
    )

    # py-tgcalls ke naye aur purane dono methods ke liye safe support
    for method_name in ("play", "join_group_call", "join_call"):
        fn = getattr(calls, method_name, None)
        if callable(fn):
            await fn(chat_id, stream)
            await mute_account_in_vc(calls, chat_id)
            return

    raise AttributeError("No compatible join/play method found on PyTgCalls")


async def leave_vc_call(calls: PyTgCalls, chat_id):
    for method_name in ("leave_call", "leave_group_call"):
        fn = getattr(calls, method_name, None)
        if callable(fn):
            try:
                await fn(chat_id)
                return
            except Exception:
                pass


async def init_saved_accounts():
    await ensure_silent_audio()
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
    data = load_data()
    await message.reply_text(
        format_panel_text(data),
        reply_markup=main_menu(),
    )


@controller_bot.on_callback_query(admin_filter)
async def cb_handler(_, query):
    data = load_data()
    cb = query.data

    if cb == "back_menu":
        temp = user_states.pop(ADMIN_ID, {}).get("temp", {})
        temp_client = temp.get("client")
        if temp_client:
            try:
                await temp_client.disconnect()
            except Exception:
                pass
        await query.message.edit_text(
            format_panel_text(data),
            reply_markup=main_menu(),
        )

    elif cb == "set_group":
        user_states[ADMIN_ID] = {"step": "await_group", "temp": {}}
        await query.message.edit_text(
            "🔗 **Connect Group**\nप्राइवेट ग्रुप का **Chat ID** (`-100...`) या **t.me लिंक** भेजें:",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅ Back to Panel", callback_data="back_menu")]]),
        )

    elif cb == "set_delay":
        await query.message.edit_text(
            "⚡ **Join Delay Settings**\nहर अकाउंट के VC जॉइन करने के बीच का अंतर चुनें:",
            reply_markup=InlineKeyboardMarkup([
                [
                    InlineKeyboardButton("1s", callback_data="delay:1"),
                    InlineKeyboardButton("2s", callback_data="delay:2"),
                    InlineKeyboardButton("4s", callback_data="delay:4"),
                ],
                [InlineKeyboardButton("⬅ Back to Panel", callback_data="back_menu")],
            ]),
        )

    elif cb.startswith("delay:"):
        sec = int(cb.split(":", 1)[1])
        data["delay"] = sec
        save_data(data)
        await query.answer(f"Delay {sec}s सेट हो गया।", show_alert=True)
        await query.message.edit_text(format_panel_text(data), reply_markup=main_menu())

    elif cb == "acc_login":
        user_states[ADMIN_ID] = {"step": "await_phone", "temp": {}}
        await query.message.edit_text(
            "📱 **Phone Login**\nदेश के कोड के साथ फ़ोन नंबर भेजें (जैसे `+919876543210`):",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅ Back to Panel", callback_data="back_menu")]]),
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
        buttons.append([InlineKeyboardButton("⬅ Back to Panel", callback_data="back_menu")])
        await query.message.edit_text(
            "🗑 **Delete Account**\nहटाने के लिए अकाउंट चुनें:",
            reply_markup=InlineKeyboardMarkup(buttons),
        )

    elif cb.startswith("del_acc:"):
        phone = cb.split(":", 1)[1]
        data["accounts"].pop(phone, None)
        save_data(data)
        vc_active_set.discard(phone)
        call_clients.pop(phone, None)
        if phone in user_clients:
            try:
                await user_clients[phone].stop()
            except Exception:
                pass
            user_clients.pop(phone, None)

        await query.answer(f"{phone} हटा दिया गया।", show_alert=True)
        await query.message.edit_text(format_panel_text(load_data()), reply_markup=main_menu())

    elif cb == "vc_start":
        group_val = data.get("group")
        if not group_val:
            await query.answer("पहले Connect Group सेट करें!", show_alert=True)
            return
        if not call_clients:
            await query.answer("पहले कम से कम 1 अकाउंट Login करें!", show_alert=True)
            return

        last_vc_errors.clear()
        await query.answer("सभी अकाउंट्स Mute होकर VC जॉइन कर रहे हैं...")
        delay_sec = data.get("delay", 2)
        joined = 0

        for phone, calls in call_clients.items():
            try:
                app = user_clients.get(phone)
                target = await prepare_group_target(app, group_val) if app else group_val
                await join_vc_muted(calls, target)
                vc_active_set.add(phone)
                joined += 1
                await asyncio.sleep(delay_sec)
            except Exception as e:
                err_msg = f"{phone}: {type(e).__name__} - {e}"
                last_vc_errors.append(err_msg)
                print(f"[JOIN ERROR] {err_msg}")

        await query.answer(f"Join Done: {joined}/{len(call_clients)}", show_alert=True)
        await query.message.edit_text(format_panel_text(data), reply_markup=main_menu())

    elif cb == "vc_stop":
        group_val = data.get("group")
        if not group_val:
            await query.answer("कोई ग्रुप कनेक्ट नहीं है।", show_alert=True)
            return

        last_vc_errors.clear()
        await query.answer("सभी अकाउंट्स VC से लीव कर रहे हैं...")
        left = 0

        for phone, calls in call_clients.items():
            try:
                app = user_clients.get(phone)
                target = await prepare_group_target(app, group_val) if app else group_val
                await leave_vc_call(calls, target)
                vc_active_set.discard(phone)
                left += 1
                await asyncio.sleep(1)
            except Exception as e:
                err_msg = f"{phone}: {type(e).__name__} - {e}"
                last_vc_errors.append(err_msg)
                print(f"[LEAVE ERROR] {err_msg}")

        await query.answer(f"Stop Done: {left}/{len(call_clients)}", show_alert=True)
        await query.message.edit_text(format_panel_text(data), reply_markup=main_menu())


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
        data["group"] = group_val
        save_data(data)
        user_states.pop(ADMIN_ID, None)
        await message.reply_text(format_panel_text(data), reply_markup=main_menu())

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
            await message.reply_text("📩 OTP भेज दिया गया है। अपना OTP लिखें:")
        except Exception as e:
            try:
                await temp_client.disconnect()
            except Exception:
                pass
            user_states.pop(ADMIN_ID, None)
            await message.reply_text(f"❌ OTP एरर: {e}", reply_markup=main_menu())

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
            await message.reply_text(format_panel_text(load_data()), reply_markup=main_menu())
        except Exception as e:
            if "SessionPasswordNeeded" in type(e).__name__ or "2FA" in str(e):
                state["step"] = "await_2fa"
                await message.reply_text("🔐 2FA पासवर्ड भेजें:")
            else:
                try:
                    await client.disconnect()
                except Exception:
                    pass
                user_states.pop(ADMIN_ID, None)
                await message.reply_text(f"❌ लॉगिन फ़ेल: {e}", reply_markup=main_menu())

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
            await message.reply_text(format_panel_text(load_data()), reply_markup=main_menu())
        except Exception as e:
            try:
                await client.disconnect()
            except Exception:
                pass
            user_states.pop(ADMIN_ID, None)
            await message.reply_text(f"❌ 2FA फ़ेल: {e}", reply_markup=main_menu())


async def health_check(request):
    return web.Response(text="VC Panel running")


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
    print(f"[VC PANEL] Started as @{me.username} on port {PORT}")
    await init_saved_accounts()
    await asyncio.Event().wait()


if __name__ == "__main__":
    try:
        loop.run_until_complete(main())
    finally:
        loop.close()

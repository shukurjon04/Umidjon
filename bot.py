import os
import time
import asyncio
import aiosqlite
from dotenv import load_dotenv

from aiogram import Bot, Dispatcher, F
from aiogram.types import (
    Message,
    ReplyKeyboardMarkup, KeyboardButton,
    InlineKeyboardMarkup, InlineKeyboardButton,
    CallbackQuery
)
from aiogram.filters import CommandStart, Command
from aiogram.fsm.state import StatesGroup, State
from aiogram.fsm.context import FSMContext

# =========================
#  CONFIG
# =========================
load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
REQUIRED_CHANNEL = os.getenv("REQUIRED_CHANNEL", "@Umid_Buxoriy").strip()
PRIVATE_CHANNEL_ID = int(os.getenv("PRIVATE_CHANNEL_ID", "0").strip() or "0")

ADMIN_IDS = set(
    int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",")
    if x.strip().isdigit()
)

DEFAULT_INVITES_REQUIRED = int(os.getenv("INVITES_REQUIRED", "5").strip() or "5")
DEFAULT_INVITE_EXPIRE_HOURS = int(os.getenv("INVITE_EXPIRE_HOURS", "24").strip() or "24")

DB_PATH = "db.sqlite3"

# =========================
#  STATES
# =========================
class RegState(StatesGroup):
    first_name = State()
    last_name = State()

class AdminState(StatesGroup):
    set_need = State()
    set_expire = State()
    set_text = State()

# =========================
#  DB HELPERS
# =========================
async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            first_name TEXT,
            last_name TEXT,
            ref_by INTEGER,
            invites INTEGER NOT NULL DEFAULT 0,
            got_access INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL
        );
        """)
        await db.execute("""
        CREATE TABLE IF NOT EXISTS referrals (
            invited_user_id INTEGER PRIMARY KEY,
            inviter_user_id INTEGER NOT NULL,
            created_at INTEGER NOT NULL
        );
        """)
        await db.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        """)

        defaults = {
            "invites_required": str(DEFAULT_INVITES_REQUIRED),
            "invite_expire_hours": str(DEFAULT_INVITE_EXPIRE_HOURS),
            "welcome_text": (
                "Maxfiy havolani olish uchun {n} ta do'stingizni taklif qilishingiz kerak.\n"
                "Do'stlaringiz ham asosiy kanalimizga qo'shilishi shart ✅\n\n"
                "Taklif havolangizni do'stlaringizga yuboring va natijani botdagi menyudan kuzating."
            ),
        }
        for k, v in defaults.items():
            await db.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (k, v))
        await db.commit()

async def get_setting(key: str) -> str:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT value FROM settings WHERE key=?", (key,))
        row = await cur.fetchone()
        return row[0] if row else ""

async def set_setting(key: str, value: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
        INSERT INTO settings(key,value) VALUES(?,?)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value
        """, (key, value))
        await db.commit()

async def ensure_user(user_id: int, ref_by: int | None = None):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT 1 FROM users WHERE user_id=?", (user_id,))
        exists = await cur.fetchone()
        if not exists:
            await db.execute(
                "INSERT INTO users(user_id, ref_by, created_at) VALUES(?,?,?)",
                (user_id, ref_by, int(time.time()))
            )
        await db.commit()

async def get_user(user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""
        SELECT user_id, first_name, last_name, ref_by, invites, got_access
        FROM users WHERE user_id=?
        """, (user_id,))
        return await cur.fetchone()

async def set_user_name(user_id: int, first: str, last: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET first_name=?, last_name=? WHERE user_id=?",
                         (first, last, user_id))
        await db.commit()

async def referral_exists(invited_user_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT 1 FROM referrals WHERE invited_user_id=?", (invited_user_id,))
        return bool(await cur.fetchone())

async def add_referral(invited_user_id: int, inviter_user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
        INSERT INTO referrals(invited_user_id, inviter_user_id, created_at)
        VALUES(?,?,?)
        """, (invited_user_id, inviter_user_id, int(time.time())))
        await db.execute("UPDATE users SET invites = invites + 1 WHERE user_id=?",
                         (inviter_user_id,))
        await db.commit()

async def mark_access_given(user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET got_access=1 WHERE user_id=?", (user_id,))
        await db.commit()

async def stats():
    async with aiosqlite.connect(DB_PATH) as db:
        cur1 = await db.execute("SELECT COUNT(*) FROM users")
        total_users = (await cur1.fetchone())[0]
        cur2 = await db.execute("SELECT COUNT(*) FROM users WHERE got_access=1")
        access_users = (await cur2.fetchone())[0]
        cur3 = await db.execute("SELECT COUNT(*) FROM referrals")
        total_refs = (await cur3.fetchone())[0]
    return total_users, access_users, total_refs

# =========================
#  TG HELPERS
# =========================
def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS

async def is_subscribed(bot: Bot, user_id: int) -> bool:
    try:
        member = await bot.get_chat_member(REQUIRED_CHANNEL, user_id)
        return member.status in ("member", "administrator", "creator")
    except Exception:
        return False

def kb_subscribe() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text="✅ Kanalga obuna bo‘lish",
            url=f"https://t.me/{REQUIRED_CHANNEL.lstrip('@')}"
        )],
        [InlineKeyboardButton(text="🔄 Tekshirish", callback_data="check_sub")]
    ])

def kb_reply_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📨 Taklif havolam"), KeyboardButton(text="📊 Takliflarim")],
            [KeyboardButton(text="🔓 Maxfiy havolani olish")],
        ],
        resize_keyboard=True
    )

def kb_admin_panel() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔢 Talab (nechta do‘st)", callback_data="adm_need")],
        [InlineKeyboardButton(text="⏳ Invite muddati (soat)", callback_data="adm_expire")],
        [InlineKeyboardButton(text="📝 Welcome matn", callback_data="adm_text")],
        [InlineKeyboardButton(text="📊 Statistika", callback_data="adm_stats")],
    ])

def clean_name(s: str) -> str:
    s = (s or "").strip()
    return " ".join(s.split())

async def send_welcome(message: Message, bot: Bot):
    need = int(await get_setting("invites_required") or str(DEFAULT_INVITES_REQUIRED))
    text_tpl = await get_setting("welcome_text")
    text = (text_tpl or "").format(n=need)
    await message.answer(text, reply_markup=kb_reply_menu())

async def handle_referral(bot: Bot, invited_user_id: int, ref_by: int | None):
    if not ref_by or ref_by == invited_user_id:
        return
    if not await is_subscribed(bot, invited_user_id):
        return
    if await referral_exists(invited_user_id):
        return
    await ensure_user(ref_by)
    await add_referral(invited_user_id, ref_by)

# =========================
#  DISPATCHER / HANDLERS
# =========================
dp = Dispatcher()

@dp.message(CommandStart())
async def start(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id

    ref_by = None
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) == 2 and parts[1].isdigit():
        ref_by = int(parts[1])

    await ensure_user(user_id, ref_by=ref_by)

    if not await is_subscribed(bot, user_id):
        await message.answer(
            "Botdan foydalanish uchun avval asosiy kanalga obuna bo‘ling 👇\n"
            "Obuna bo‘lgach, “Tekshirish” tugmasini bosing.",
            reply_markup=kb_subscribe()
        )
        return

    await handle_referral(bot, user_id, ref_by)

    row = await get_user(user_id)
    first, last = row[1], row[2]

    if not first:
        await state.set_state(RegState.first_name)
        await message.answer("Ismingizni kiriting:")
        return
    if not last:
        await state.set_state(RegState.last_name)
        await message.answer("Familiyangizni kiriting:")
        return

    await send_welcome(message, bot)

@dp.callback_query(F.data == "check_sub")
async def cb_check_sub(call: CallbackQuery, bot: Bot):
    if await is_subscribed(bot, call.from_user.id):
        await call.message.answer("✅ Obuna tasdiqlandi! Endi /start bosing.")
    else:
        await call.message.answer("❗ Hali obuna ko‘rinmadi. Obuna bo‘lib qayta tekshiring.")
    await call.answer()

@dp.message(RegState.first_name)
async def reg_first(message: Message, state: FSMContext):
    first = clean_name(message.text)
    if len(first) < 2:
        await message.answer("Ism juda qisqa. Qayta kiriting:")
        return
    await state.update_data(first_name=first)
    await state.set_state(RegState.last_name)
    await message.answer("Familiyangizni kiriting:")

@dp.message(RegState.last_name)
async def reg_last(message: Message, bot: Bot, state: FSMContext):
    last = clean_name(message.text)
    if len(last) < 2:
        await message.answer("Familiya juda qisqa. Qayta kiriting:")
        return
    data = await state.get_data()
    first = data.get("first_name", "")
    await set_user_name(message.from_user.id, first, last)
    await state.clear()
    await send_welcome(message, bot)

# ===== Reply menu handlers =====
@dp.message(F.text == "📨 Taklif havolam")
async def reply_my_link(message: Message, bot: Bot):
    me = await bot.get_me()
    link = f"https://t.me/{me.username}?start={message.from_user.id}"
    await message.answer(f"📨 Sizning taklif havolangiz:\n{link}")

@dp.message(F.text == "📊 Takliflarim")
async def reply_my_count(message: Message):
    row = await get_user(message.from_user.id)
    invites = row[4] if row else 0
    need = int(await get_setting("invites_required") or str(DEFAULT_INVITES_REQUIRED))
    await message.answer(f"📊 Takliflar: {invites} / {need}")

@dp.message(F.text == "🔓 Maxfiy havolani olish")
async def reply_get_access(message: Message, bot: Bot):
    user_id = message.from_user.id

    if not await is_subscribed(bot, user_id):
        await message.answer("❗ Avval asosiy kanalga obuna bo‘ling.", reply_markup=kb_subscribe())
        return

    if PRIVATE_CHANNEL_ID == 0:
        await message.answer("⚠️ Bot sozlanmagan: PRIVATE_CHANNEL_ID yo‘q. Adminga ayting.")
        return

    row = await get_user(user_id)
    if not row:
        await message.answer("Xatolik. /start bosing.")
        return

    invites = row[4]
    got_access = row[5]
    need = int(await get_setting("invites_required") or str(DEFAULT_INVITES_REQUIRED))

    if invites < need:
        await message.answer(f"⏳ Yana {need - invites} ta do‘st taklif qilishingiz kerak.")
        return

    if got_access == 1:
        await message.answer("✅ Sizga avval ham maxfiy havola berilgan.")
        return

    expire_hours = int(await get_setting("invite_expire_hours") or str(DEFAULT_INVITE_EXPIRE_HOURS))
    invite = await bot.create_chat_invite_link(
        chat_id=PRIVATE_CHANNEL_ID,
        member_limit=1,
        expire_date=int(time.time()) + expire_hours * 3600
    )

    await mark_access_given(user_id)

    await message.answer(
        "🎉 Tabriklaymiz! Talab bajarildi.\n"
        f"🔐 Maxfiy havola (1 martalik, {expire_hours} soat amal qiladi):\n{invite.invite_link}"
    )

# =========================
#  ADMIN PANEL
# =========================
@dp.message(Command("admin"))
async def admin_cmd(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer("❌ Siz admin emassiz.")
        return
    await message.answer("⚙️ Admin panel:", reply_markup=kb_admin_panel())

@dp.callback_query(F.data == "adm_need")
async def adm_need(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        await call.answer("No access", show_alert=True)
        return
    cur = await get_setting("invites_required")
    await state.set_state(AdminState.set_need)
    await call.message.answer(f"Hozirgi talab: {cur}\nYangi talabni kiriting (1..50):")
    await call.answer()

@dp.message(AdminState.set_need)
async def adm_need_set(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    t = (message.text or "").strip()
    if not t.isdigit():
        await message.answer("Faqat son kiriting (1..50).")
        return
    n = int(t)
    if not (1 <= n <= 50):
        await message.answer("1..50 oralig‘ida son kiriting.")
        return
    await set_setting("invites_required", str(n))
    await state.clear()
    await message.answer(f"✅ Talab yangilandi: {n}")

@dp.callback_query(F.data == "adm_expire")
async def adm_expire(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        await call.answer("No access", show_alert=True)
        return
    cur = await get_setting("invite_expire_hours")
    await state.set_state(AdminState.set_expire)
    await call.message.answer(f"Hozirgi invite muddati: {cur} soat\nYangi muddatni kiriting (1..168):")
    await call.answer()

@dp.message(AdminState.set_expire)
async def adm_expire_set(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    t = (message.text or "").strip()
    if not t.isdigit():
        await message.answer("Faqat son kiriting (1..168).")
        return
    h = int(t)
    if not (1 <= h <= 168):
        await message.answer("1..168 oralig‘ida son kiriting.")
        return
    await set_setting("invite_expire_hours", str(h))
    await state.clear()
    await message.answer(f"✅ Invite muddati yangilandi: {h} soat")

@dp.callback_query(F.data == "adm_text")
async def adm_text(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        await call.answer("No access", show_alert=True)
        return
    cur = await get_setting("welcome_text")
    await state.set_state(AdminState.set_text)
    await call.message.answer(
        "Yangi welcome matnni yuboring.\n"
        "Eslatma: {n} — talab soni avtomatik chiqadi.\n\n"
        f"Hozirgi matn:\n{cur}"
    )
    await call.answer()

@dp.message(AdminState.set_text)
async def adm_text_set(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    text = (message.text or "").strip()
    if len(text) < 10:
        await message.answer("Matn juda qisqa. Qayta kiriting.")
        return
    await set_setting("welcome_text", text)
    await state.clear()
    await message.answer("✅ Welcome matn yangilandi.")

@dp.callback_query(F.data == "adm_stats")
async def adm_stats(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("No access", show_alert=True)
        return
    total_users, access_users, total_refs = await stats()
    need = await get_setting("invites_required")
    exp = await get_setting("invite_expire_hours")
    await call.message.answer(
        "📊 Statistika:\n"
        f"👥 Userlar: {total_users}\n"
        f"🎟️ Maxfiy link olganlar: {access_users}\n"
        f"🔗 Referral yozuvlari: {total_refs}\n\n"
        f"🎯 Talab: {need}\n"
        f"⏳ Invite muddati: {exp} soat"
    )
    await call.answer()

# =========================
#  MAIN
# =========================
async def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN yo‘q. .env faylni tekshiring.")
    if not REQUIRED_CHANNEL.startswith("@"):
        raise RuntimeError("REQUIRED_CHANNEL noto‘g‘ri. Masalan: @Umid_Buxoriy")

    await init_db()
    bot = Bot(BOT_TOKEN)
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())

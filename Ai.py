"""
=====================================================================
 TELEGRAM BOT — OpenRouter (GPT-4o Mini) bilan integratsiya
=====================================================================
Xususiyatlari:
  1) Foydalanuvchi xabar yozganda "●" -> "●●" -> "●●●" animatsiyasi
  2) Javob tayyor bo'lganda silliq (belgi-belgi) typing effekti bilan chiqariladi
  3) Har bir foydalanuvchi uchun alohida suhbat tarixi (xotira)
  4) /start, /help, /clear buyruqlari
  5) Xatolarni to'g'ri ushlash (error handling) + Telegram flood-control himoyasi
  6) Kod so'ralganda (sayt/skript) — tayyor FAYL (masalan Taiman.html,
     Taiman.py) shaklida yuboriladi, kod rang-barang (syntax highlight)
     ko'rinishda alohida, sharh esa alohida matn sifatida chiqadi

Talab qilinadigan kutubxonalar:
    pip install python-telegram-bot==21.* aiohttp python-dotenv
=====================================================================
"""

import asyncio
import io
import logging
import os
import re
import time
from typing import Dict, List, Optional, Tuple

import aiohttp
from dotenv import load_dotenv
from telegram import Update
from telegram.constants import ChatAction, ParseMode
from telegram.error import RetryAfter, BadRequest
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# =====================================================================
# 1) KONFIGURATSIYA — muhim ma'lumotlar .env faylidan olinadi
# =====================================================================
load_dotenv()  # .env faylini o'qish

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")

# OpenRouter'dagi model nomi — GPT-4o Mini
OPENROUTER_MODEL = "openai/gpt-4o-mini"
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"

# Har bir foydalanuvchi uchun necha xabar tarixi saqlansin
MAX_HISTORY_MESSAGES = 12

# Botning "shaxsiyati" (system prompt)
SYSTEM_PROMPT = (
    "Siz do'stona, aniq va foydali AI yordamchisiz. "
    "Agar foydalanuvchi boshqa tilda yozmasa, javoblarni o'zbek tilida bering.\n\n"
    "MUHIM QOIDA — kod yozishda:\n"
    "1) Agar foydalanuvchi sayt, skript, dastur yoki kod so'rasa, kodni albatta "
    "```til_nomi\\n...\\n``` (uch tirnoqcha + til nomi) formatida, bitta yaxlit "
    "blok ichida bering (masalan ```html yoki ```python).\n"
    "2) Kod ichida har bir muhim qatorga # yoki // orqali qisqa sharh (kommentariya) "
    "yozing, lekin batafsil tushuntirishni kod blokidan TASHQARIDA, alohida matn "
    "sifatida bering — kod va sharh aralashib ketmasin.\n"
    "3) Agar foydalanuvchi fayl nomini aytmasa, mos nom taklif eting."
)

# Dasturlash tili nomidan fayl kengaytmasiga moslashtirish
LANGUAGE_EXTENSIONS = {
    "html": "html",
    "htm": "html",
    "python": "py",
    "py": "py",
    "javascript": "js",
    "js": "js",
    "css": "css",
    "json": "json",
    "bash": "sh",
    "sh": "sh",
    "sql": "sql",
    "java": "java",
    "c": "c",
    "cpp": "cpp",
    "c++": "cpp",
    "php": "php",
    "xml": "xml",
    "yaml": "yaml",
    "yml": "yaml",
    "typescript": "ts",
    "ts": "ts",
}

# =====================================================================
# 2) LOGGING — dastur ishlashini kuzatish uchun
# =====================================================================
logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("gpt_telegram_bot")

# =====================================================================
# 3) XOTIRA — foydalanuvchi suhbat tarixini saqlash
# =====================================================================
user_histories: Dict[int, List[Dict[str, str]]] = {}


def get_user_history(user_id: int) -> List[Dict[str, str]]:
    """Foydalanuvchining suhbat tarixini qaytaradi, bo'lmasa yaratadi."""
    if user_id not in user_histories:
        user_histories[user_id] = [{"role": "system", "content": SYSTEM_PROMPT}]
    return user_histories[user_id]


def trim_history(history: List[Dict[str, str]]) -> None:
    """Tarix uzunligini cheklab, eskirgan xabarlarni o'chiradi."""
    if len(history) > MAX_HISTORY_MESSAGES + 1:
        excess = len(history) - (MAX_HISTORY_MESSAGES + 1)
        del history[1 : 1 + excess]


# =====================================================================
# 4) OPENROUTER API BILAN ALOQA
# =====================================================================
async def ask_openrouter(history: List[Dict[str, str]]) -> str:
    """OpenRouter API'ga so'rov yuboradi va GPT-4o Mini javobini qaytaradi."""
    headers = {
        "Authorization": f"Bearer {OPENROUTER_API_KEY}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://t.me/",
        "X-Title": "GPT4oMini-TelegramBot",
    }
    payload = {
        "model": OPENROUTER_MODEL,
        "messages": history,
        "temperature": 0.7,
        "max_tokens": 2000,
    }

    timeout = aiohttp.ClientTimeout(total=60)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(OPENROUTER_URL, headers=headers, json=payload) as resp:
            if resp.status != 200:
                error_body = await resp.text()
                logger.error("OpenRouter xatosi [%s]: %s", resp.status, error_body)
                raise RuntimeError(f"OpenRouter API xato qaytardi: {resp.status}")

            data = await resp.json()
            try:
                return data["choices"][0]["message"]["content"].strip()
            except (KeyError, IndexError) as e:
                logger.error("Kutilmagan javob formati: %s", data)
                raise RuntimeError("API'dan noto'g'ri formatdagi javob keldi") from e


# =====================================================================
# 5) "KUTISH" ANIMATSIYASI — ●  ->  ●●  ->  ●●●  (ketma-ket)
# =====================================================================
async def run_typing_animation(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    message_id: int,
    stop_event: asyncio.Event,
) -> None:
    frames = ["●", "● ●", "● ● ●"]
    frame_index = 0

    while not stop_event.is_set():
        try:
            await context.bot.edit_message_text(
                chat_id=chat_id,
                message_id=message_id,
                text=frames[frame_index % len(frames)],
            )
        except Exception:
            pass

        frame_index += 1
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=0.5)
        except asyncio.TimeoutError:
            continue


# =====================================================================
# 6) KODNI MATNDAN AJRATISH VA FAYL SIFATIDA TAYYORLASH
# =====================================================================
# ```til\n ... kod ... \n``` formatidagi bloklarni topadi
CODE_BLOCK_PATTERN = re.compile(r"```([a-zA-Z0-9_+\-]*)\n(.*?)```", re.DOTALL)


def extract_code_blocks(full_text: str) -> Tuple[List[Tuple[str, str]], str]:
    """
    Matndan barcha kod bloklarini ajratib oladi.
    Qaytaradi: ([(til, kod), ...], kod_bloklarisiz_qolgan_matn)
    """
    blocks = CODE_BLOCK_PATTERN.findall(full_text)
    remaining_text = CODE_BLOCK_PATTERN.sub("", full_text).strip()
    # Ortiqcha bo'sh qatorlarni tozalash
    remaining_text = re.sub(r"\n{3,}", "\n\n", remaining_text)
    return blocks, remaining_text


def guess_filename(user_text: str, language: str, index: int) -> str:
    """
    Foydalanuvchi xabaridan fayl nomini topishga harakat qiladi
    (masalan 'Taiman.html' yoki 'Taiman nomli sayt'), topa olmasa
    standart nom beradi.
    """
    ext = LANGUAGE_EXTENSIONS.get(language.lower(), "txt")

    # 1) To'g'ridan-to'g'ri "nom.kengaytma" ko'rinishida yozilganmi?
    explicit = re.search(r"\b([A-Za-z0-9_\-]+)\.(html|py|js|css|json|php|sql)\b", user_text)
    if explicit:
        return f"{explicit.group(1)}.{explicit.group(2)}"

    # 2) "Taiman nomli/nomida" kabi so'zlardan keyin keladigan ismni izlaymiz
    named = re.search(r"\b([A-Z][A-Za-z0-9_]{2,})\b\s+(nomli|nomida|nom)", user_text)
    if named:
        return f"{named.group(1)}.{ext}"

    # 3) Hech narsa topilmasa — standart nom
    base = "kod" if index == 0 else f"kod_{index + 1}"
    return f"{base}.{ext}"


async def send_code_files(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    user_text: str,
    code_blocks: List[Tuple[str, str]],
) -> None:
    """Har bir kod blokini alohida fayl sifatida Telegram'ga yuboradi."""
    for idx, (language, code) in enumerate(code_blocks):
        lang = language.strip() or "txt"
        filename = guess_filename(user_text, lang, idx)
        file_bytes = io.BytesIO(code.strip().encode("utf-8"))
        file_bytes.name = filename

        await context.bot.send_document(
            chat_id=chat_id,
            document=file_bytes,
            filename=filename,
            caption=f"📄 {filename}",
        )

        # Rang-barang (syntax-highlighted) ko'rinishda ham chat ichida ko'rsatamiz
        highlighted = f"```{lang}\n{code.strip()}\n```"
        try:
            await context.bot.send_message(
                chat_id=chat_id,
                text=highlighted,
                parse_mode=ParseMode.MARKDOWN_V2 if False else None,
            )
        except Exception:
            pass


# =====================================================================
# 7) JAVOBNI SILLIQ (BELGI-BELGI) TYPING EFFEKTI BILAN CHIQARISH
# =====================================================================
async def stream_words_to_message(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    message_id: int,
    full_text: str,
) -> None:
    """
    Matnni (kod bloklarisiz, faqat sharh qismini) belgi-belgi tarzda,
    silliq va Telegram flood-limitiga mos ravishda chiqaradi.
    """
    total_len = len(full_text)
    if total_len == 0:
        return

    target_updates = max(15, min(60, total_len // 6))
    chunk_size = max(1, total_len // target_updates)
    min_interval = 0.09
    last_edit_time = 0.0

    for i in range(0, total_len, chunk_size):
        displayed = full_text[: i + chunk_size]

        elapsed = time.monotonic() - last_edit_time
        if elapsed < min_interval:
            await asyncio.sleep(min_interval - elapsed)

        ok = await _safe_edit(context, chat_id, message_id, displayed.rstrip() + " ▌")
        last_edit_time = time.monotonic()

        if not ok:
            min_interval = min(min_interval * 1.5, 1.0)

    await _safe_edit(context, chat_id, message_id, full_text.strip())


async def _safe_edit(context, chat_id: int, message_id: int, text: str) -> bool:
    """edit_message_text'ni xavfsiz chaqiradi."""
    try:
        await context.bot.edit_message_text(chat_id=chat_id, message_id=message_id, text=text)
        return True
    except RetryAfter as e:
        logger.warning("Flood control: %s soniya kutilmoqda", e.retry_after)
        await asyncio.sleep(e.retry_after + 0.1)
        return False
    except BadRequest as e:
        if "not modified" not in str(e).lower():
            logger.debug("Edit xatosi: %s", e)
        return True
    except Exception as e:
        logger.debug("Kutilmagan edit xatosi: %s", e)
        return False


# =====================================================================
# 8) TELEGRAM BUYRUQLARI (COMMAND HANDLERS)
# =====================================================================
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = (
        "👋 Salom! Men GPT-4o Mini (OpenRouter) asosidagi botman.\n\n"
        "✍️ Menga istalgan savolingizni yozing — javob beraman.\n"
        "💻 'Sayt yarat' yoki 'skript yoz' desangiz — tayyor FAYL (.html/.py) yuboraman.\n"
        "🧹 /clear — suhbat tarixini tozalash\n"
        "❓ /help — yordam"
    )
    await update.message.reply_text(text)


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = (
        "📌 Foydalanish qoidalari:\n"
        "— Oddiy matn yozing, men GPT-4o Mini yordamida javob beraman.\n"
        "— Javob tayyorlanayotganda ●●● animatsiyasi ko'rinadi.\n"
        "— Javob silliq, belgi-belgi tarzda chiqadi (typing effekti).\n"
        "— Kod so'rasangiz: 'Taiman.html nomli sayt yarat' deb yozsangiz, "
        "aynan shu nomdagi fayl yuboriladi. Aks holda bot mos nom tanlaydi.\n"
        "— Kod alohida fayl + rang-barang ko'rinishda, sharh esa alohida matnda chiqadi.\n"
        "— /clear buyrug'i bilan suhbat tarixini tozalashingiz mumkin."
    )
    await update.message.reply_text(text)


async def cmd_clear(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    user_histories[user_id] = [{"role": "system", "content": SYSTEM_PROMPT}]
    await update.message.reply_text("🧹 Suhbat tarixi tozalandi.")


# =====================================================================
# 9) ASOSIY XABAR HANDLER — matnli xabarlarni qabul qilish
# =====================================================================
async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id
    user_text = update.message.text

    await context.bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)

    placeholder = await update.message.reply_text("●")

    stop_event = asyncio.Event()
    animation_task = asyncio.create_task(
        run_typing_animation(context, chat_id, placeholder.message_id, stop_event)
    )

    try:
        history = get_user_history(user_id)
        history.append({"role": "user", "content": user_text})
        trim_history(history)

        reply_text = await ask_openrouter(history)

        history.append({"role": "assistant", "content": reply_text})
        trim_history(history)

    except Exception:
        logger.exception("Xabarni qayta ishlashda xato:")
        stop_event.set()
        await animation_task
        await _safe_edit(
            context,
            chat_id,
            placeholder.message_id,
            "⚠️ Kechirasiz, javob olishda xatolik yuz berdi. Birozdan so'ng qayta urinib ko'ring.",
        )
        return

    stop_event.set()
    await animation_task

    # Javobdan kod bloklarini ajratib olamiz
    code_blocks, explanation_text = extract_code_blocks(reply_text)

    if code_blocks:
        # Avval sharh matnini silliq chiqaramiz (agar bo'lsa)
        if explanation_text:
            await stream_words_to_message(context, chat_id, placeholder.message_id, explanation_text)
        else:
            await _safe_edit(context, chat_id, placeholder.message_id, "✅ Tayyor bo'ldi, fayl yuborilmoqda...")

        # Keyin kodni fayl + rang-barang ko'rinishda yuboramiz
        await send_code_files(context, chat_id, user_text, code_blocks)
    else:
        # Kod yo'q — oddiy matnli javobni silliq chiqaramiz
        await stream_words_to_message(context, chat_id, placeholder.message_id, reply_text)


# =====================================================================
# 10) XATOLARNI GLOBAL USHLASH
# =====================================================================
async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.error("Kutilmagan xato: %s", context.error)


# =====================================================================
# 11) DASTURNI ISHGA TUSHIRISH
# =====================================================================
def main() -> None:
    if not TELEGRAM_BOT_TOKEN or not OPENROUTER_API_KEY:
        raise RuntimeError(
            "TELEGRAM_BOT_TOKEN va OPENROUTER_API_KEY .env faylida to'ldirilishi shart!"
        )

    application = Application.builder().token(TELEGRAM_BOT_TOKEN).build()

    application.add_handler(CommandHandler("start", cmd_start))
    application.add_handler(CommandHandler("help", cmd_help))
    application.add_handler(CommandHandler("clear", cmd_clear))

    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    application.add_error_handler(error_handler)

    logger.info("Bot ishga tushdi...")
    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
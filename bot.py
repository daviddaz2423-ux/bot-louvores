"""
Bot de Louvores para Telegram
-----------------------------
Você manda o VÍDEO + a LETRA no privado do bot, ele organiza tudo
bonitinho e (depois da sua confirmação) publica no canal.
"""

import html
import logging
import os
import re

from dotenv import load_dotenv
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

load_dotenv()

BOT_TOKEN = os.environ["BOT_TOKEN"]
CHANNEL_ID = os.environ["CHANNEL_ID"]  # ex: @meucanal  ou  -1001234567890
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",") if x}
FOOTER = os.getenv("FOOTER", "Que Deus abençoe a sua vida! 🙏")
CHANNEL_TAG = os.getenv("CHANNEL_TAG", "")  # ex: @meucanal (opcional, aparece no rodapé)

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(message)s", level=logging.INFO
)
log = logging.getLogger("bot_louvor")

SEP = "━━━━━━━━━━━━━━"
MAX_MSG = 3800  # limite seguro (Telegram aceita 4096)

# ──────────────────────────────────────────────────────────────
#  PARSER DA LETRA
# ──────────────────────────────────────────────────────────────

SECTION_MARKERS = "►▶▷➤➡▸"
SECTION_WORDS = (
    "REFRÃO|REFRAO|PRÉ-REFRÃO|PRE-REFRAO|TRECHO|PONTE|CORO|ESTROFE|"
    "INTRO|FINAL|SOLO|VERSO|INTRODUÇÃO|BIS"
)
SECTION_WORD_RE = re.compile(rf"^(?:{SECTION_WORDS})\b.*$", re.IGNORECASE)
SEPARATOR_RE = re.compile(r"^[\s━─\-=_*•·~]{3,}$")


def is_separator(line: str) -> bool:
    return bool(SEPARATOR_RE.match(line.strip()))


def strip_symbols(text: str) -> str:
    """Remove emojis/símbolos do começo e do fim (mantém letras e números)."""
    text = re.sub(r"^[^\w]+", "", text.strip())
    text = re.sub(r"[^\w!?.)\"']+$", "", text)
    return text.strip()


def section_label(line: str):
    """Se a linha for um título de seção (REFRÃO, TRECHO...), devolve o nome limpo."""
    raw = line.strip()
    has_marker = raw[:1] in SECTION_MARKERS or raw[:1] == "▶"
    clean = strip_symbols(raw)
    if not clean:
        return None
    if has_marker or (clean.isupper() and SECTION_WORD_RE.match(clean)):
        return clean.upper()
    return None


def parse_song(text: str) -> dict:
    """Extrai título, artista e letra de um texto no formato do exemplo."""
    lines = [l.rstrip() for l in text.strip().splitlines()]
    # remove linhas vazias do começo
    while lines and not lines[0].strip():
        lines.pop(0)

    title, artist = "", ""
    if lines:
        title = strip_symbols(lines.pop(0))

    # artista = 2ª linha, se logo depois vier um separador ━━━
    if lines:
        idx = 0
        while idx < len(lines) and not lines[idx].strip():
            idx += 1
        if idx < len(lines):
            nxt = idx + 1
            while nxt < len(lines) and not lines[nxt].strip():
                nxt += 1
            if nxt < len(lines) and is_separator(lines[nxt]) and not is_separator(lines[idx]):
                artist = strip_symbols(lines[idx])
                lines = lines[nxt + 1:]
            elif is_separator(lines[idx]):
                lines = lines[idx + 1:]

    # monta o corpo
    body, last_blank = [], True
    for line in lines:
        if is_separator(line):
            continue
        if not line.strip():
            if not last_blank:
                body.append("")
            last_blank = True
            continue

        label = section_label(line)
        if label:
            if body and body[-1] != "":
                body.append("")
            icon = "🔁" if "REFR" in label else "🎼"
            body.append(f"{icon} <b>{html.escape(label)}</b>")
        else:
            body.append(html.escape(line.strip()))
        last_blank = False

    while body and body[-1] == "":
        body.pop()

    return {"title": title or "Louvor", "artist": artist, "body": "\n".join(body)}


# ──────────────────────────────────────────────────────────────
#  FORMATAÇÃO DAS MENSAGENS
# ──────────────────────────────────────────────────────────────

def build_caption(song: dict) -> str:
    cap = f"🎶 <b>{html.escape(song['title'].upper())}</b>"
    if song["artist"]:
        cap += f"\n🎤 <i>{html.escape(song['artist'])}</i>"
    if CHANNEL_TAG:
        cap += f"\n\n📲 {html.escape(CHANNEL_TAG)}"
    return cap


def build_lyrics_messages(song: dict) -> list[str]:
    header = f"🕊️ <b>{html.escape(song['title'].upper())}</b>\n"
    if song["artist"]:
        header += f"🎤 <i>{html.escape(song['artist'])}</i>\n"
    header += f"{SEP}\n\n"

    footer = f"\n\n{SEP}\n🙏 <i>{html.escape(FOOTER)}</i>"
    if CHANNEL_TAG:
        footer += f"\n📲 {html.escape(CHANNEL_TAG)}"

    # quebra por estrofes se a letra for muito grande
    blocks = song["body"].split("\n\n")
    chunks, current = [], ""
    for block in blocks:
        candidate = f"{current}\n\n{block}" if current else block
        if len(candidate) > MAX_MSG and current:
            chunks.append(current)
            current = block
        else:
            current = candidate
    if current:
        chunks.append(current)

    messages = []
    for i, chunk in enumerate(chunks):
        text = chunk
        if i == 0:
            text = header + text
        if i == len(chunks) - 1:
            text += footer
        messages.append(text)
    return messages


# ──────────────────────────────────────────────────────────────
#  ENVIO
# ──────────────────────────────────────────────────────────────

async def send_post(bot, chat_id, media: dict, song: dict):
    caption = build_caption(song)
    if media["kind"] == "video":
        await bot.send_video(
            chat_id, media["file_id"], caption=caption,
            parse_mode=ParseMode.HTML, supports_streaming=True,
        )
    else:
        await bot.send_document(
            chat_id, media["file_id"], caption=caption, parse_mode=ParseMode.HTML
        )
    for msg in build_lyrics_messages(song):
        await bot.send_message(
            chat_id, msg, parse_mode=ParseMode.HTML, disable_web_page_preview=True
        )


# ──────────────────────────────────────────────────────────────
#  HANDLERS
# ──────────────────────────────────────────────────────────────

def is_admin(update: Update) -> bool:
    user = update.effective_user
    return bool(user) and (not ADMIN_IDS or user.id in ADMIN_IDS)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        await update.message.reply_text("🚫 Você não tem permissão para usar este bot.")
        return
    await update.message.reply_text(
        "🙏 <b>Paz do Senhor!</b>\n\n"
        "Envie aqui o <b>vídeo</b> do louvor e a <b>letra</b> (em qualquer ordem).\n\n"
        "A letra deve começar assim:\n"
        "<code>⚫️ NOME DO LOUVOR\nCantor\n━━━━━━━━━━━━━━\nLetra...</code>\n\n"
        "Eu organizo tudo, te mostro uma prévia e, se você aprovar, publico no canal. 🎶\n\n"
        "Comandos: /cancelar para recomeçar.",
        parse_mode=ParseMode.HTML,
    )


async def cancelar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return
    context.user_data.clear()
    await update.message.reply_text("🧹 Tudo limpo! Pode enviar um novo louvor.")


async def receive_media(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return
    msg = update.message
    if msg.video:
        context.user_data["media"] = {"kind": "video", "file_id": msg.video.file_id}
    elif msg.document and (msg.document.mime_type or "").startswith("video/"):
        context.user_data["media"] = {"kind": "document", "file_id": msg.document.file_id}
    else:
        await msg.reply_text("⚠️ Envie um arquivo de vídeo, por favor.")
        return

    # se o vídeo veio com a letra na legenda
    if msg.caption and len(msg.caption.strip()) > 30:
        context.user_data["lyrics"] = msg.caption

    await after_input(update, context)


async def receive_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return
    context.user_data["lyrics"] = update.message.text
    await after_input(update, context)


async def after_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    data = context.user_data
    msg = update.message

    if "media" not in data:
        await msg.reply_text("✅ Letra recebida! Agora me envie o <b>vídeo</b> 🎬",
                             parse_mode=ParseMode.HTML)
        return
    if "lyrics" not in data:
        await msg.reply_text("✅ Vídeo recebido! Agora me envie a <b>letra</b> 📝",
                             parse_mode=ParseMode.HTML)
        return

    song = parse_song(data["lyrics"])
    data["song"] = song

    await msg.reply_text("👀 <b>Prévia de como vai ficar no canal:</b>", parse_mode=ParseMode.HTML)
    await send_post(context.bot, msg.chat_id, data["media"], song)

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Publicar no canal", callback_data="publicar")],
        [InlineKeyboardButton("🗑️ Cancelar", callback_data="cancelar")],
    ])
    await msg.reply_text("Posso publicar?", reply_markup=keyboard)


async def buttons(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not is_admin(update):
        return

    if query.data == "cancelar":
        context.user_data.clear()
        await query.edit_message_text("🗑️ Cancelado. Pode enviar outro louvor quando quiser.")
        return

    if query.data == "publicar":
        data = context.user_data
        if "media" not in data or "song" not in data:
            await query.edit_message_text("⚠️ Nada para publicar. Envie o vídeo e a letra.")
            return
        try:
            await send_post(context.bot, CHANNEL_ID, data["media"], data["song"])
        except Exception as e:  # noqa: BLE001
            log.exception("Erro ao publicar")
            await query.edit_message_text(
                f"❌ Erro ao publicar: {e}\n\n"
                "Confira se o bot é ADMIN do canal e se o CHANNEL_ID está certo."
            )
            return
        context.user_data.clear()
        await query.edit_message_text("✅ Publicado no canal com sucesso! 🙌")


def main():
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("cancelar", cancelar))
    app.add_handler(MessageHandler(filters.VIDEO | filters.Document.VIDEO, receive_media))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, receive_text))
    app.add_handler(CallbackQueryHandler(buttons))
    log.info("Bot rodando...")
    app.run_polling()


if __name__ == "__main__":
    main()

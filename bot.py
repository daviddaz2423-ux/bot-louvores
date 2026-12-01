"""
Bot de Louvores para Telegram
-----------------------------
Você manda o VÍDEO + a LETRA no privado do bot, ele organiza tudo
bonitinho e (depois da sua confirmação) publica no canal.
"""

import asyncio
import html
import json
import logging
import os
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

import httpx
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

# Monitor automático de canais do YouTube (separe por vírgula: @canal, link ou ID UC...)
YT_CHANNELS = [c.strip() for c in os.getenv("YT_CHANNELS", "").split(",") if c.strip()]
YT_CHECK_MINUTES = max(2, int(os.getenv("YT_CHECK_MINUTES", "10")))
STATE_FILE = os.getenv("STATE_FILE", "yt_state.json")
MAX_AGE_HOURS = 72  # ignora vídeos mais velhos que isso (evita postar coisa antiga)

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
    # 1º a letra...
    for msg in build_lyrics_messages(song):
        await bot.send_message(
            chat_id, msg, parse_mode=ParseMode.HTML, disable_web_page_preview=True
        )
    # 2º o vídeo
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


# ── Link do YouTube ───────────────────────────────────────────

YT_RE = re.compile(
    r"https?://(?:www\.|m\.|music\.)?"
    r"(?:youtube\.com/(?:watch\?\S*v=|shorts/|live/|embed/)|youtu\.be/)"
    r"[\w\-]{6,}\S*",
    re.IGNORECASE,
)


async def fetch_youtube_info(url: str, client: httpx.AsyncClient) -> dict:
    """Pega título e nome do canal do vídeo (sem precisar de chave de API)."""
    r = await client.get(
        "https://www.youtube.com/oembed", params={"url": url, "format": "json"}
    )
    r.raise_for_status()
    d = r.json()
    return {
        "url": url,
        "title": d.get("title") or "Assistir no YouTube",
        "author": d.get("author_name") or "",
    }


def build_youtube_text(videos: list) -> str:
    authors = []
    for v in videos:
        if v["author"] and v["author"] not in authors:
            authors.append(v["author"])

    head = "Vídeos novos no canal" if len(videos) > 1 else "Vídeo novo no canal"
    if authors:
        head += " " + " / ".join(html.escape(a) for a in authors)

    lines = [f"<b>{head}</b>", ""]
    for v in videos:
        href = html.escape(v["url"], quote=True)
        lines.append(f'➡️ <a href="{href}">{html.escape(v["title"])}</a>')
    lines += [
        "",
        "<i>Não se esqueça de:</i>",
        "",
        "👍 Curtir",
        "💬 Comentar",
        "📲 Compartilhar",
    ]
    if CHANNEL_TAG:
        lines += ["", html.escape(CHANNEL_TAG)]
    return "\n".join(lines)


async def send_youtube_post(bot, chat_id, videos: list):
    await bot.send_message(
        chat_id,
        build_youtube_text(videos),
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )


# ── Monitor automático de canais do YouTube ───────────────────

ATOM = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}
_check_lock = asyncio.Lock()


def load_state() -> dict:
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            st = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        st = {}
    st.setdefault("seen", [])    # vídeos já vistos/publicados
    st.setdefault("seeded", [])  # canais já "inicializados"
    st.setdefault("ids", {})     # @canal -> ID UC...
    return st


def save_state(st: dict):
    st["seen"] = st["seen"][-2000:]
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False)
    os.replace(tmp, STATE_FILE)


async def resolve_channel_id(client: httpx.AsyncClient, ref: str):
    """Aceita ID (UC...), link do canal ou @nome e devolve o ID do canal."""
    ref = ref.strip()
    if re.fullmatch(r"UC[\w-]{22}", ref):
        return ref
    m = re.search(r"/channel/(UC[\w-]{22})", ref)
    if m:
        return m.group(1)

    if ref.startswith("http"):
        url = ref
    else:
        url = "https://www.youtube.com/" + (ref if ref.startswith("@") else "@" + ref)
    r = await client.get(
        url,
        headers={
            "Accept-Language": "pt-BR,pt;q=0.9",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
            "Cookie": "SOCS=CAI; CONSENT=YES+1",
        },
    )
    for pat in (
        r'<link rel="canonical" href="https://www\.youtube\.com/channel/(UC[\w-]{22})"',
        r'"externalId":"(UC[\w-]{22})"',
        r'<meta itemprop="identifier" content="(UC[\w-]{22})"',
    ):
        m = re.search(pat, r.text)
        if m:
            return m.group(1)
    return None


async def fetch_feed(client: httpx.AsyncClient, channel_id: str):
    r = await client.get(
        "https://www.youtube.com/feeds/videos.xml", params={"channel_id": channel_id}
    )
    r.raise_for_status()
    root = ET.fromstring(r.content)
    author = root.findtext("a:author/a:name", default="", namespaces=ATOM)
    items = []
    for e in root.findall("a:entry", ATOM):
        vid = e.findtext("yt:videoId", namespaces=ATOM)
        if not vid:
            continue
        link = e.find("a:link[@rel='alternate']", ATOM)
        href = link.get("href", "") if link is not None else ""
        items.append({
            "id": vid,
            "title": e.findtext("a:title", default="", namespaces=ATOM),
            "published": e.findtext("a:published", default="", namespaces=ATOM),
            "short": "/shorts/" in href,
        })
    return author, items


def is_recent(published: str) -> bool:
    try:
        dt = datetime.fromisoformat(published)
    except ValueError:
        return False
    return datetime.now(timezone.utc) - dt < timedelta(hours=MAX_AGE_HOURS)


async def check_channels(bot) -> str:
    """Olha os canais; publica no Telegram o que for novo. Devolve um resumo."""
    if not YT_CHANNELS:
        return "Nenhum canal configurado (variável YT_CHANNELS)."

    report = []
    async with _check_lock:
        state = load_state()
        async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
            for ref in YT_CHANNELS:
                try:
                    cid = state["ids"].get(ref)
                    if not cid:
                        cid = await resolve_channel_id(client, ref)
                        if not cid:
                            report.append(f"❌ {ref}: não achei o ID desse canal")
                            continue
                        state["ids"][ref] = cid

                    author, items = await fetch_feed(client, cid)

                    # 1ª vez que vê o canal: só memoriza o que já existe, não posta
                    if cid not in state["seeded"]:
                        state["seen"] += [i["id"] for i in items]
                        state["seeded"].append(cid)
                        save_state(state)
                        report.append(f"👀 {author or ref}: monitorando (vídeos atuais ignorados)")
                        continue

                    seen = set(state["seen"])
                    new = []
                    for item in reversed(items):  # do mais antigo para o mais novo
                        if item["id"] in seen:
                            continue
                        if item["short"] or not is_recent(item["published"]):
                            state["seen"].append(item["id"])
                            continue
                        new.append(item)

                    if not new:
                        save_state(state)
                        report.append(f"✔️ {author or ref}: sem novidades")
                        continue

                    videos = [
                        {
                            "url": f"https://www.youtube.com/watch?v={i['id']}",
                            "title": i["title"] or "Assistir no YouTube",
                            "author": author,
                        }
                        for i in new
                    ]
                    await send_youtube_post(bot, CHANNEL_ID, videos)
                    state["seen"] += [i["id"] for i in new]
                    save_state(state)
                    report.append(f"✅ {author or ref}: publiquei {len(new)} vídeo(s)")
                    log.info("Publicado automaticamente: %s", [v["title"] for v in videos])

                    for uid in ADMIN_IDS:
                        try:
                            await bot.send_message(
                                uid,
                                "📢 Publiquei automaticamente no canal:\n"
                                + "\n".join(f"• {v['title']}" for v in videos),
                            )
                        except Exception:  # noqa: BLE001
                            pass
                except Exception:  # noqa: BLE001
                    log.exception("Erro ao verificar o canal %s", ref)
                    report.append(f"❌ {ref}: erro ao verificar (tento de novo depois)")
    return "\n".join(report)


async def watch_loop(app: Application):
    await asyncio.sleep(10)
    while True:
        try:
            await check_channels(app.bot)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("Erro na verificação automática")
        await asyncio.sleep(YT_CHECK_MINUTES * 60)


async def post_init(app: Application):
    if YT_CHANNELS:
        app.bot_data["watch_task"] = asyncio.create_task(watch_loop(app))
        log.info(
            "Monitorando %d canal(is) do YouTube a cada %d min.",
            len(YT_CHANNELS), YT_CHECK_MINUTES,
        )


async def post_shutdown(app: Application):
    task = app.bot_data.get("watch_task")
    if task:
        task.cancel()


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
        "Envie aqui o <b>vídeo</b> do louvor e a <b>letra</b> (em qualquer ordem).\n\n"
        "A letra deve começar assim:\n"
        "<code>⚫️ NOME DO LOUVOR\nCantor\n━━━━━━━━━━━━━━\nLetra...</code>\n\n"
        "Eu organizo tudo, te mostro uma prévia e, se você aprovar, publico no canal: "
        "primeiro a letra e depois o vídeo. 🎶\n\n"
        "🎬 Para divulgar vídeos do YouTube, é só me mandar o <b>link</b> "
        "(pode mandar vários de uma vez): eu publico com o título de cada vídeo "
        "já clicável, sem mostrar o link.\n\n"
        "Comandos: /cancelar para recomeçar.",
        parse_mode=ParseMode.HTML,
    )


async def verificar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return
    wait = await update.message.reply_text("🔎 Verificando os canais do YouTube...")
    result = await check_channels(context.bot)
    await wait.edit_text(result)


async def cancelar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return
    context.user_data.clear()
    await update.message.reply_text("🧹 Tudo limpo! Pode enviar um novo louvor.")


async def receive_media(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return
    msg = update.message
    context.user_data.pop("yt", None)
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
    text = update.message.text
    links = list(dict.fromkeys(YT_RE.findall(text)))[:10]
    # mensagem que é só link(s) = post de vídeo(s) do YouTube
    if links and len(YT_RE.sub("", text).strip()) < 20:
        await handle_youtube(update, context, links)
        return
    context.user_data.pop("yt", None)
    context.user_data["lyrics"] = text
    await after_input(update, context)


def confirm_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Publicar no canal", callback_data="publicar")],
        [InlineKeyboardButton("🗑️ Cancelar", callback_data="cancelar")],
    ])


async def handle_youtube(update: Update, context: ContextTypes.DEFAULT_TYPE, urls: list):
    msg = update.message
    data = context.user_data
    for k in ("media", "lyrics", "song", "yt"):
        data.pop(k, None)

    wait = await msg.reply_text("🔎 Buscando as informações do vídeo...")
    videos = []
    async with httpx.AsyncClient(timeout=15, follow_redirects=True) as client:
        for url in urls:
            try:
                videos.append(await fetch_youtube_info(url, client))
            except Exception:  # noqa: BLE001
                log.exception("Erro ao ler o link do YouTube: %s", url)

    if not videos:
        await wait.edit_text(
            "❌ Não consegui ler esse link do YouTube. "
            "Confira se o vídeo é público e se o link está certo."
        )
        return

    data["yt"] = videos
    await wait.edit_text("👀 <b>Prévia de como vai ficar no canal:</b>", parse_mode=ParseMode.HTML)
    await send_youtube_post(context.bot, msg.chat_id, videos)

    question = "Posso publicar?"
    if len(videos) < len(urls):
        question = f"⚠️ {len(urls) - len(videos)} link(s) não consegui ler e ficaram de fora.\n\n" + question
    await msg.reply_text(question, reply_markup=confirm_keyboard())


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
        if "yt" not in data and ("media" not in data or "song" not in data):
            await query.edit_message_text("⚠️ Nada para publicar. Envie o vídeo e a letra.")
            return
        try:
            if "yt" in data:
                await send_youtube_post(context.bot, CHANNEL_ID, data["yt"])
            else:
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
    app = (
        Application.builder().token(BOT_TOKEN)
        .post_init(post_init).post_shutdown(post_shutdown).build()
    )
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("cancelar", cancelar))
    app.add_handler(CommandHandler("verificar", verificar))
    app.add_handler(MessageHandler(filters.VIDEO | filters.Document.VIDEO, receive_media))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, receive_text))
    app.add_handler(CallbackQueryHandler(buttons))
    log.info("Bot rodando...")
    app.run_polling()


if __name__ == "__main__":
    main()

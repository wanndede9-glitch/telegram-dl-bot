import os
import re
import time
import asyncio
import logging
import aiofiles
from pathlib import Path
from urllib.parse import urlparse

from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup
)
from telegram.ext import (
    Application, CommandHandler, MessageHandler,
    CallbackQueryHandler, ContextTypes, filters
)
from telegram.constants import ParseMode

import yt_dlp

# ─── Logging ──────────────────────────────────────────────────────────────────
logging.basicConfig(
    format="%(asctime)s │ %(levelname)s │ %(name)s │ %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    level=logging.INFO
)
logger = logging.getLogger("DownloaderBot")

# ─── Config ───────────────────────────────────────────────────────────────────
BOT_TOKEN   = os.environ["BOT_TOKEN"]
WEBHOOK_URL = os.environ.get("WEBHOOK_URL", "")   # https://your-app.railway.app
PORT        = int(os.environ.get("PORT", 8080))
DOWNLOAD_PATH = Path("downloads")
DOWNLOAD_PATH.mkdir(exist_ok=True)
MAX_FILE_SIZE = 50 * 1024 * 1024  # 50 MB

# ─── Platform Detection ───────────────────────────────────────────────────────
PLATFORM_PATTERNS = {
    "youtube":    (r"(?:youtube\.com|youtu\.be)", "🎬", "YouTube"),
    "tiktok":     (r"tiktok\.com",                "🎵", "TikTok"),
    "instagram":  (r"instagram\.com",             "📸", "Instagram"),
    "facebook":   (r"(?:facebook\.com|fb\.watch)","👥", "Facebook"),
    "twitter":    (r"(?:twitter\.com|x\.com)",    "🐦", "Twitter/X"),
    "soundcloud": (r"soundcloud\.com",            "🎧", "SoundCloud"),
    "vimeo":      (r"vimeo\.com",                 "🎞", "Vimeo"),
    "reddit":     (r"reddit\.com",                "🤖", "Reddit"),
    "pinterest":  (r"pinterest\.com",             "📌", "Pinterest"),
    "twitch":     (r"twitch\.tv",                 "🎮", "Twitch"),
    "dailymotion":(r"dailymotion\.com",           "📹", "Dailymotion"),
    "tumblr":     (r"tumblr\.com",                "💜", "Tumblr"),
}

def detect_platform(url: str) -> tuple:
    for key, (pattern, emoji, name) in PLATFORM_PATTERNS.items():
        if re.search(pattern, url, re.I):
            return key, emoji, name
    return "generic", "🌐", "Web"

def is_valid_url(url: str) -> bool:
    try:
        r = urlparse(url)
        return r.scheme in ("http", "https") and bool(r.netloc)
    except:
        return False

# ─── Helpers ──────────────────────────────────────────────────────────────────
def make_progress_bar(pct: float, width: int = 12) -> str:
    filled = int(width * pct / 100)
    return f"[{'█'*filled}{'░'*(width-filled)}] {pct:.0f}%"

def human_size(b: int) -> str:
    for u in ["B","KB","MB","GB"]:
        if b < 1024: return f"{b:.1f} {u}"
        b /= 1024
    return f"{b:.1f} TB"

def human_time(s: float) -> str:
    if s < 60:    return f"{s:.0f}s"
    if s < 3600:  return f"{s/60:.0f}m {s%60:.0f}s"
    return f"{s/3600:.0f}h {(s%3600)/60:.0f}m"

# ─── Stats ────────────────────────────────────────────────────────────────────
user_stats: dict[int, dict] = {}

def update_stats(uid: int, success: bool, platform: str):
    s = user_stats.setdefault(uid, {"total":0,"success":0,"fail":0,"platforms":{}})
    s["total"] += 1
    s["success" if success else "fail"] += 1
    s["platforms"][platform] = s["platforms"].get(platform, 0) + 1

# ─── Sessions ─────────────────────────────────────────────────────────────────
user_sessions: dict[int, dict] = {}

# ─── Keyboards ────────────────────────────────────────────────────────────────
def main_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🎬 Video",    callback_data="mode_video"),
            InlineKeyboardButton("🎵 Audio",    callback_data="mode_audio"),
        ],
        [
            InlineKeyboardButton("📊 My Stats", callback_data="my_stats"),
            InlineKeyboardButton("ℹ️ Help",     callback_data="help"),
        ],
    ])

def quality_keyboard(platform: str, mode: str = "video") -> InlineKeyboardMarkup:
    if mode == "audio":
        rows = [
            [
                InlineKeyboardButton("🎵 MP3 320kbps", callback_data=f"dl_mp3320_{platform}"),
                InlineKeyboardButton("🎵 MP3 192kbps", callback_data=f"dl_mp3192_{platform}"),
            ],
            [
                InlineKeyboardButton("🎵 MP3 128kbps", callback_data=f"dl_mp3128_{platform}"),
                InlineKeyboardButton("🎧 Best Audio",  callback_data=f"dl_audio_{platform}"),
            ],
        ]
    else:
        rows = [
            [
                InlineKeyboardButton("🔴 Best/4K",    callback_data=f"dl_best_{platform}"),
                InlineKeyboardButton("🟡 1080p",      callback_data=f"dl_1080_{platform}"),
            ],
            [
                InlineKeyboardButton("🟢 720p",       callback_data=f"dl_720_{platform}"),
                InlineKeyboardButton("🔵 480p",       callback_data=f"dl_480_{platform}"),
            ],
            [
                InlineKeyboardButton("⚡ 360p (Fast)", callback_data=f"dl_360_{platform}"),
                InlineKeyboardButton("🎵 Audio Only", callback_data=f"dl_audio_{platform}"),
            ],
        ]
    rows.append([InlineKeyboardButton("« Back", callback_data="back_main")])
    return InlineKeyboardMarkup(rows)

# ─── Text Constants ───────────────────────────────────────────────────────────
WELCOME_TEXT = """
╔══════════════════════════════════╗
║   🚀  *NEXUS DOWNLOADER BOT*     ║
╚══════════════════════════════════╝

ទាញយកពី *20+ platforms*:
🎬 YouTube • 🎵 TikTok • 📸 Instagram
👥 Facebook • 🐦 Twitter/X • 🎧 SoundCloud
🎞 Vimeo • 🎮 Twitch • 🤖 Reddit & more\\!

*របៀបប្រើ:*
1️⃣ ផ្ញើ URL មក
2️⃣ ជ្រើសរើសគុណភាព
3️⃣ រៀបចំទទួល file ✅

ផ្ញើ URL ឬចុចប៊ូតុងខាងក្រោម 👇
"""

HELP_TEXT = """
📖 *Help Guide*

*Commands:*
/start — Main menu
/help — Guide នេះ
/stats — Stats របស់អ្នក
/formats `<URL>` — មើល formats ទាំងអស់

*Supported Platforms:*
🎬 YouTube, TikTok, Instagram, Facebook
🐦 Twitter/X, SoundCloud, Vimeo, Twitch
🤖 Reddit, Dailymotion, Tumblr & 100\\+ more\\!

*Tips:*
• ផ្ញើ URL ផ្ទាល់ for auto\\-detect
• Max file: 50MB \\(Telegram limit\\)
• Audio mode → MP3 extraction
"""

# ─── Download (sync, run in executor) ────────────────────────────────────────
def _sync_download(url: str, quality: str) -> dict:
    output_tmpl = str(DOWNLOAD_PATH / "%(title).50s.%(ext)s")
    result = {"success": False, "files": [], "title": "", "duration": 0, "uploader": ""}

    is_audio = quality.startswith(("mp3", "audio", "ogg"))

    if is_audio:
        bitrate = "320" if "320" in quality else "192" if "192" in quality else "128"
        ydl_opts = {
            "format": "bestaudio/best",
            "outtmpl": output_tmpl,
            "postprocessors": [{
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": bitrate,
            }],
            "quiet": True, "no_warnings": True,
        }
    else:
        quality_map = {
            "best": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
            "1080": "bestvideo[height<=1080][ext=mp4]+bestaudio/best[height<=1080]",
            "720":  "bestvideo[height<=720][ext=mp4]+bestaudio/best[height<=720]",
            "480":  "bestvideo[height<=480][ext=mp4]+bestaudio/best[height<=480]",
            "360":  "bestvideo[height<=360][ext=mp4]+bestaudio/best[height<=360]",
        }
        ydl_opts = {
            "format": quality_map.get(quality, "best[ext=mp4]/best"),
            "outtmpl": output_tmpl,
            "quiet": True, "no_warnings": True,
            "merge_output_format": "mp4",
        }

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            result["title"]    = info.get("title", "Unknown")
            result["duration"] = info.get("duration", 0)
            result["uploader"] = info.get("uploader", "")

            filename = ydl.prepare_filename(info)
            for ext in [".mp3",".ogg",".m4a",".mp4",".webm",".mkv",".flv"]:
                candidate = Path(filename).with_suffix(ext)
                if candidate.exists():
                    result["files"].append(str(candidate))
                    break
            if not result["files"]:
                for f in sorted(DOWNLOAD_PATH.glob("*"), key=lambda x: -x.stat().st_mtime):
                    result["files"].append(str(f))
                    break
            result["success"] = bool(result["files"])
    except Exception as e:
        result["error"] = str(e)

    return result

# ─── Handlers ────────────────────────────────────────────────────────────────
async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        WELCOME_TEXT, parse_mode=ParseMode.MARKDOWN_V2,
        reply_markup=main_menu_keyboard()
    )

async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        HELP_TEXT, parse_mode=ParseMode.MARKDOWN_V2,
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("🏠 Main Menu", callback_data="back_main")
        ]])
    )

async def cmd_stats(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid  = update.effective_user.id
    s    = user_stats.get(uid, {})
    total   = s.get("total", 0)
    success = s.get("success", 0)
    fail    = s.get("fail", 0)
    rate    = f"{success/total*100:.0f}%" if total else "N/A"
    platforms = s.get("platforms", {})
    top = "\n".join(
        f"  {PLATFORM_PATTERNS.get(p,('','🌐',''))[1]} {PLATFORM_PATTERNS.get(p,('','',p))[2]}: *{c}*"
        for p,c in sorted(platforms.items(), key=lambda x:-x[1])[:5]
    ) or "  _none yet_"
    await update.message.reply_text(
        f"📊 *Your Stats*\n\n✅ Success: *{success}*\n❌ Failed: *{fail}*\n"
        f"📦 Total: *{total}*\n🎯 Rate: *{rate}*\n\n🏆 *Top Platforms:*\n{top}",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("🏠 Main Menu", callback_data="back_main")
        ]])
    )

async def cmd_formats(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not ctx.args:
        await update.message.reply_text("⚠️ Usage: `/formats <URL>`", parse_mode=ParseMode.MARKDOWN)
        return
    url = ctx.args[0]
    if not is_valid_url(url):
        await update.message.reply_text("❌ Invalid URL!")
        return
    msg = await update.message.reply_text("⏳ Fetching formats...")
    try:
        loop = asyncio.get_event_loop()
        def _get_info():
            with yt_dlp.YoutubeDL({"quiet":True,"no_warnings":True}) as ydl:
                return ydl.extract_info(url, download=False)
        info = await loop.run_in_executor(None, _get_info)

        formats = info.get("formats", [])
        seen_h = set()
        video_lines = []
        for f in sorted(formats, key=lambda x: -(x.get("height") or 0)):
            h = f.get("height")
            if h and h not in seen_h and f.get("vcodec") != "none":
                seen_h.add(h)
                sz = f.get("filesize") or f.get("filesize_approx") or 0
                video_lines.append(f"  🎬 {h}p{' (~'+human_size(sz)+')' if sz else ''}")

        audio_lines = []
        for f in [x for x in formats if x.get("vcodec")=="none"][:4]:
            abr = f.get("abr", 0)
            ext = f.get("ext","?")
            audio_lines.append(f"  🎵 {ext.upper()} {abr:.0f}kbps" if abr else f"  🎵 {ext.upper()}")

        title = info.get("title","Unknown")[:50]
        dur   = human_time(info.get("duration", 0))
        user_sessions[update.effective_user.id] = {"url": url, "platform": detect_platform(url)[0]}

        await msg.edit_text(
            f"🎯 *Available Formats*\n\n📌 *{title}*\n⏱ {dur}\n\n"
            f"*Video:*\n{chr(10).join(video_lines) or '  none'}\n\n"
            f"*Audio:*\n{chr(10).join(audio_lines) or '  none'}",
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=quality_keyboard("saved", "video")
        )
    except Exception as e:
        await msg.edit_text(f"❌ Error:\n`{str(e)[:200]}`", parse_mode=ParseMode.MARKDOWN)

async def handle_url_message(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    urls = re.findall(r'https?://[^\s]+', text)
    if not urls:
        await update.message.reply_text(
            "🤔 No URL found\\. Send a link to download\\!",
            parse_mode=ParseMode.MARKDOWN_V2,
            reply_markup=main_menu_keyboard()
        )
        return
    url = urls[0]
    platform_key, emoji, platform_name = detect_platform(url)
    user_sessions[update.effective_user.id] = {"url": url, "platform": platform_key}
    short_url = url[:55] + ("..." if len(url) > 55 else "")
    await update.message.reply_text(
        f"{emoji} *{platform_name}* detected\\!\n\n`{short_url}`\n\n*Select quality:*",
        parse_mode=ParseMode.MARKDOWN_V2,
        reply_markup=quality_keyboard(platform_key, "video")
    )

async def handle_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data  = query.data
    uid   = update.effective_user.id

    if data == "back_main":
        await query.edit_message_text(
            WELCOME_TEXT, parse_mode=ParseMode.MARKDOWN_V2,
            reply_markup=main_menu_keyboard()
        )
        return

    if data == "help":
        await query.edit_message_text(
            HELP_TEXT, parse_mode=ParseMode.MARKDOWN_V2,
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("🏠 Main Menu", callback_data="back_main")
            ]])
        )
        return

    if data == "my_stats":
        s = user_stats.get(uid, {})
        total   = s.get("total", 0)
        success = s.get("success", 0)
        fail    = s.get("fail", 0)
        rate    = f"{success/total*100:.0f}%" if total else "N/A"
        await query.edit_message_text(
            f"📊 *Stats*\n\n✅ {success} success\n❌ {fail} failed\n📦 {total} total\n🎯 {rate} rate",
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("🏠 Main Menu", callback_data="back_main")
            ]])
        )
        return

    if data.startswith("mode_"):
        mode = data.split("_",1)[1]
        ctx.user_data["mode"] = mode
        labels = {"video":"🎬 Video","audio":"🎵 Audio"}
        session = user_sessions.get(uid)
        if session:
            await query.edit_message_text(
                f"✅ Mode: *{labels.get(mode,mode)}*\n\nSelect quality:",
                parse_mode=ParseMode.MARKDOWN,
                reply_markup=quality_keyboard(session["platform"], mode)
            )
        else:
            await query.edit_message_text(
                f"✅ Mode set to *{labels.get(mode,mode)}*\\!\n\nNow send your URL 👇",
                parse_mode=ParseMode.MARKDOWN_V2,
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("🏠 Main Menu", callback_data="back_main")
                ]])
            )
        return

    if data.startswith("dl_"):
        session = user_sessions.get(uid)
        if not session:
            await query.edit_message_text(
                "⚠️ Session expired\\. Please send URL again\\!",
                parse_mode=ParseMode.MARKDOWN_V2,
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("🏠 Main Menu", callback_data="back_main")
                ]])
            )
            return

        url     = session["url"]
        quality = data[3:].split("_")[0]   # e.g. "best", "1080", "mp3320"

        start_time = time.time()
        prog_msg = await query.edit_message_text(
            f"⬇️ *Downloading\\.\\.\\.*\n\n"
            f"🔗 Platform: *{session['platform']}*\n"
            f"{make_progress_bar(0)}\n\n_Please wait\\.\\.\\._",
            parse_mode=ParseMode.MARKDOWN_V2
        )

        loop   = asyncio.get_event_loop()
        result = await loop.run_in_executor(None, lambda: _sync_download(url, quality))

        update_stats(uid, result["success"], session.get("platform","generic"))
        elapsed = human_time(time.time() - start_time)

        if not result["success"]:
            err = result.get("error","Unknown error")[:250]
            await prog_msg.edit_text(
                f"❌ *Download Failed*\n\n```\n{err}\n```\n\n⏱ {elapsed}",
                parse_mode=ParseMode.MARKDOWN,
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("🔄 Retry", callback_data=data),
                    InlineKeyboardButton("🏠 Menu",  callback_data="back_main"),
                ]])
            )
            return

        filepath  = result["files"][0]
        file_size = Path(filepath).stat().st_size
        title     = result.get("title","Download")[:50]
        duration  = result.get("duration", 0)
        uploader  = result.get("uploader","")
        is_audio  = quality.startswith(("mp3","audio","ogg")) or filepath.endswith(".mp3")

        if file_size > MAX_FILE_SIZE:
            Path(filepath).unlink(missing_ok=True)
            await prog_msg.edit_text(
                f"⚠️ *File Too Large!*\n\n📦 {human_size(file_size)} > 50MB limit\n\nTry lower quality:",
                parse_mode=ParseMode.MARKDOWN,
                reply_markup=quality_keyboard(session["platform"], "audio" if is_audio else "video")
            )
            return

        await prog_msg.edit_text(
            f"📤 *Uploading…*\n\n📄 {title}\n"
            f"📦 {human_size(file_size)} │ ⏱ {elapsed}\n\n"
            f"{make_progress_bar(100)} ✅",
            parse_mode=ParseMode.MARKDOWN
        )

        caption = (
            f"✅ *{title}*\n"
            + (f"👤 {uploader}\n" if uploader else "")
            + (f"⏱ {human_time(duration)}\n" if duration else "")
            + f"📦 {human_size(file_size)}\n"
            f"🌐 via *Nexus Downloader Bot*"
        )

        try:
            with open(filepath, "rb") as f:
                if is_audio:
                    await update.effective_chat.send_audio(
                        audio=f, caption=caption, parse_mode=ParseMode.MARKDOWN,
                        title=title, duration=duration
                    )
                else:
                    await update.effective_chat.send_video(
                        video=f, caption=caption, parse_mode=ParseMode.MARKDOWN,
                        duration=duration, supports_streaming=True
                    )
            await prog_msg.delete()
        except Exception as e:
            await prog_msg.edit_text(
                f"❌ Upload failed:\n`{str(e)[:200]}`",
                parse_mode=ParseMode.MARKDOWN
            )
        finally:
            Path(filepath).unlink(missing_ok=True)

        await update.effective_chat.send_message(
            "🎉 *Done!* Download another one? 👇",
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=main_menu_keyboard()
        )

async def error_handler(update: object, ctx: ContextTypes.DEFAULT_TYPE):
    logger.error(f"Exception: {ctx.error}", exc_info=ctx.error)

# ─── Main ─────────────────────────────────────────────────────────────────────
def main():
    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start",   cmd_start))
    app.add_handler(CommandHandler("help",    cmd_help))
    app.add_handler(CommandHandler("stats",   cmd_stats))
    app.add_handler(CommandHandler("formats", cmd_formats))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_url_message))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_error_handler(error_handler)

    if WEBHOOK_URL:
        # ── Webhook mode (Railway production) ──
        logger.info(f"🌐 Starting in WEBHOOK mode on port {PORT}")
        app.run_webhook(
            listen="0.0.0.0",
            port=PORT,
            webhook_url=f"{WEBHOOK_URL}/webhook",
            url_path="/webhook",
            drop_pending_updates=True,
        )
    else:
        # ── Polling mode (local dev) ──
        logger.info("🔄 Starting in POLLING mode (local)")
        app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)

if __name__ == "__main__":
    main()

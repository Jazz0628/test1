"""
Mini WebApp backend helpers for DreamXBotz.
Provides the Netflix-style TMDB catalog WebApp, database file search,
and the UPI payment slip verification WebApp.
"""

import asyncio
import hashlib
import hmac
import html
import io
import json
import logging
import re
import time
import urllib.parse
from functools import lru_cache
from pathlib import Path

import aiohttp
from aiohttp import web
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from info import (
    ADMINS,
    BOT_TOKEN,
    BRAND_NAME,
    FILMS_LINK,
    MAINTENANCE,
    MAX_B_TN,
    OWNER_LNK,
    OWNER_UPI_ID,
    PAYMENT_TYPE,
    PREMIUM_LOGS,
    PREMIUM_PLANS,
    QR_CODE,
    SUPPORT_LINK,
    TMDB_API_KEY,
    UPDATES_LINK,
    URL,
)
from database.users_chats_db import db
from dreamxbotz.Bot import dreamxbotz

logger = logging.getLogger(__name__)

TMDB_BASE = "https://api.themoviedb.org/3"
TMDB_TIMEOUT = aiohttp.ClientTimeout(total=15)
MAX_SLIP_BYTES = 5 * 1024 * 1024  # 5 MB
WEBAPP_PAGE_SIZE = max(10, int(MAX_B_TN or 10))

TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "template"


@lru_cache(maxsize=None)
def _read_template(filename: str) -> str:
    return (TEMPLATE_DIR / filename).read_text(encoding="utf-8")


def get_telegram_webapp_url(path: str = "") -> str:
    """Return a public HTTPS WebApp URL safe to use in Telegram WebAppInfo buttons.

    Telegram rejects non-HTTPS or local WebApp URLs with WEBAPP_URL_INVALID,
    so return "" in those cases and let callers skip the button.
    """
    base = (URL or "").strip()
    if not base:
        return ""
    parsed = urllib.parse.urlparse(base)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https":
        return ""
    if not host or host in ("0.0.0.0", "localhost", "127.0.0.1"):
        return ""
    return base.rstrip("/") + "/" + path.lstrip("/")


def validate_webapp_init_data(init_data: str):
    """Validate Telegram WebApp initData HMAC signature and return the user dict."""
    if not init_data or not BOT_TOKEN:
        return None
    try:
        pairs = urllib.parse.parse_qsl(init_data, keep_blank_values=True)
        params = dict(pairs)
        received_hash = params.pop("hash", "")
        if not received_hash:
            return None
        data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(params.items()))
        secret_key = hmac.new(b"WebAppData", BOT_TOKEN.encode("utf-8"), hashlib.sha256).digest()
        computed_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(computed_hash, received_hash):
            return None
        auth_date = int(params.get("auth_date", "0") or 0)
        if auth_date and (time.time() - auth_date) > 7 * 86400:
            return None
        user = json.loads(params.get("user", "{}"))
        if not isinstance(user, dict) or not user.get("id"):
            return None
        return user
    except Exception as e:
        logger.warning("WebApp initData validation error: %s", e)
        return None


def get_plan_name(days: int) -> str:
    plan_names = {
        7: "1 Week",
        14: "2 Weeks",
        15: "15 Days",
        21: "3 Weeks",
        30: "1 Month",
        45: "45 Days",
        60: "2 Months",
        90: "3 Months",
        180: "6 Months",
        365: "1 Year",
    }
    if days in plan_names:
        return f"{plan_names[days]} Plan"
    return f"{days} Days Plan"


def render_webapp_page() -> str:
    if not TMDB_API_KEY:
        return _read_template("webapp_no_tmdb.html")

    brand = BRAND_NAME or "DreamXBotz"
    initial = brand.strip()[0].upper() if brand.strip() else "D"
    return (
        _read_template("webapp.html")
        .replace("{{BRAND_NAME}}", html.escape(brand))
        .replace("{{BRAND_INITIAL}}", html.escape(initial))
        .replace("{{UPDATES_LINK}}", html.escape(UPDATES_LINK, quote=True))
        .replace("{{SUPPORT_LINK}}", html.escape(SUPPORT_LINK, quote=True))
        .replace("{{FILMS_LINK}}", html.escape(FILMS_LINK, quote=True))
    )


def render_payment_page() -> str:
    frontend_plans = {}
    for days, details in PREMIUM_PLANS.items():
        currency, price = details[0], details[1]
        frontend_plans[str(days)] = [get_plan_name(int(days)), currency, price]

    return (
        _read_template("webapp_payment.html")
        .replace("{{QR_IMG}}", html.escape(QR_CODE, quote=True))
        .replace("{{PAYM_ID}}", html.escape(OWNER_UPI_ID, quote=True))
        .replace("{{PAYM_TYPE}}", html.escape(PAYMENT_TYPE, quote=True))
        .replace("{{PLANS_JSON}}", json.dumps(frontend_plans))
    )


_TAG_RE = re.compile(r"<[^>]+>")
_LANG_PATTERN = re.compile(
    r"\b(Hindi|Tamil|Telugu|Malayalam|English|Kannada|Bengali|Marathi|Punjabi|Gujarati)\b",
    re.IGNORECASE,
)
_LANG_CANON = {
    "hindi": "Hindi",
    "tamil": "Tamil",
    "telugu": "Telugu",
    "malayalam": "Malayalam",
    "english": "English",
    "kannada": "Kannada",
    "bengali": "Bengali",
    "marathi": "Marathi",
    "punjabi": "Punjabi",
    "gujarati": "Gujarati",
}


def extract_audio_from_caption(caption: str, file_name: str = "") -> str:
    clean_caption = html.unescape(_TAG_RE.sub(" ", caption or ""))
    match = re.search(r"🔊\s*(?:Audio\s*[:\-]?\s*)?([^\n\r]+)", clean_caption, re.IGNORECASE)
    if not match:
        match = re.search(r"(?:^|\n)\s*Audio\s*[:\-]\s*([^\n\r]+)", clean_caption, re.IGNORECASE)
    if match:
        audio = match.group(1).strip(" :|-")
        audio = re.sub(r"\s+", " ", audio).strip()
        if audio:
            return audio[:80]

    # Fallback: detect language tags from the filename
    found = []
    for lang in _LANG_PATTERN.findall(file_name or ""):
        canon = _LANG_CANON.get(lang.lower(), lang)
        if canon not in found:
            found.append(canon)
    if found:
        return ", ".join(found[:4])
    if re.search(r"\bdual\s*audio\b", file_name or "", re.IGNORECASE):
        return "Dual Audio"
    if re.search(r"\bmulti\s*audio\b", file_name or "", re.IGNORECASE):
        return "Multi Audio"
    return ""


def _doc_get(doc, key, default=None):
    if isinstance(doc, dict):
        return doc.get(key, default)
    val = getattr(doc, key, None)
    return default if val is None else val


async def search_files(query: str, offset: int = 0) -> dict:
    # Lazy imports avoid circular imports through utils -> plugins -> route -> webapp
    from utils import get_size, temp
    from database.ia_filterdb import get_search_results

    query = (query or "").strip()
    offset = max(0, int(offset or 0))
    page_size = WEBAPP_PAGE_SIZE

    files, next_offset, total_results = [], None, 0
    if query:
        try:
            files, next_offset, total_results = await get_search_results(
                None, query, max_results=page_size, offset=offset
            )
        except Exception as e:
            logger.error("WebApp file search failed for %r: %s", query, e)

    formatted_files = []
    for file in files or []:
        file_id = _doc_get(file, "file_id") or (file.get("_id") if isinstance(file, dict) else None)
        if not file_id:
            continue
        file_name = _doc_get(file, "file_name", "") or "Unknown"
        file_size = _doc_get(file, "file_size", 0) or 0
        caption = _doc_get(file, "caption", "") or ""
        formatted_files.append({
            "id": str(file_id),
            "name": file_name,
            "size": get_size(file_size),
            "audio": extract_audio_from_caption(caption, file_name),
        })

    if next_offset in ("", None, 0) or not formatted_files:
        next_offset_out = None
    else:
        next_offset_out = int(next_offset)

    return {
        "files": formatted_files,
        "next_offset": next_offset_out,
        "total_results": int(total_results or 0),
        "current_offset": offset,
        "max_btn": page_size,
        "bot_username": (temp.U_NAME or dreamxbotz.username or "").lstrip("@"),
    }


async def repair_mode_enabled() -> bool:
    from utils import temp

    try:
        bot_id = temp.ME or getattr(getattr(dreamxbotz, "me", None), "id", None)
        if bot_id:
            return bool(await db.maintenance_status(bot_id))
    except Exception as e:
        logger.warning("WebApp maintenance status check failed: %s", e)
    return bool(MAINTENANCE)


def _format_tmdb_item(r: dict, media_type: str = None) -> dict:
    mt = media_type or r.get("media_type", "movie")
    title = r.get("title") or r.get("name", "")
    date = r.get("release_date") or r.get("first_air_date", "")
    year = date[:4] if date else ""
    poster = f"https://image.tmdb.org/t/p/w342{r['poster_path']}" if r.get("poster_path") else None
    backdrop = f"https://image.tmdb.org/t/p/w1280{r['backdrop_path']}" if r.get("backdrop_path") else None
    return {
        "id": r["id"],
        "title": title,
        "year": year,
        "type": mt,
        "rating": round(r.get("vote_average", 0) or 0, 1),
        "poster": poster,
        "backdrop": backdrop,
        "overview": r.get("overview", ""),
        "genres": r.get("genre_ids", []),
    }


async def tmdb_search(query: str, page: str = "1") -> dict:
    query = (query or "").strip()
    if not TMDB_API_KEY:
        return {"results": [], "error": "TMDB API key not configured", "status": 503}
    if not query:
        return {"results": []}
    try:
        page_num = max(1, min(int(page or 1), 500))
    except (TypeError, ValueError):
        page_num = 1

    try:
        async with aiohttp.ClientSession(timeout=TMDB_TIMEOUT) as session:
            async with session.get(
                f"{TMDB_BASE}/search/multi",
                params={"api_key": TMDB_API_KEY, "query": query, "page": page_num, "include_adult": "true"},
            ) as resp:
                data = await resp.json(content_type=None)
        results = [
            _format_tmdb_item(r, r.get("media_type"))
            for r in data.get("results", [])
            if r.get("media_type") in ("movie", "tv")
        ]
        return {"results": results, "total_pages": data.get("total_pages", 1)}
    except Exception as e:
        logger.error("WebApp TMDB search error: %s", e)
        return {"results": [], "error": str(e), "status": 500}


async def tmdb_trending() -> dict:
    from utils import temp

    if not TMDB_API_KEY:
        return {"error": "TMDB API key not configured", "status": 503}

    try:
        endpoints = [
            (f"{TMDB_BASE}/trending/all/week", {"api_key": TMDB_API_KEY}),
            (f"{TMDB_BASE}/movie/popular", {"api_key": TMDB_API_KEY, "page": "1"}),
            (f"{TMDB_BASE}/tv/popular", {"api_key": TMDB_API_KEY, "page": "1"}),
            (f"{TMDB_BASE}/movie/top_rated", {"api_key": TMDB_API_KEY, "page": "1"}),
        ]
        async with aiohttp.ClientSession(timeout=TMDB_TIMEOUT) as session:
            async def fetch_json(url, params):
                async with session.get(url, params=params) as resp:
                    return await resp.json(content_type=None)

            responses = await asyncio.gather(
                *(fetch_json(u, p) for u, p in endpoints),
                return_exceptions=True,
            )

        payloads = [r if isinstance(r, dict) else {} for r in responses]

        def fmt(items, media_type=None):
            out = []
            for r in items[:20]:
                if media_type is None and r.get("media_type") not in ("movie", "tv"):
                    continue
                out.append(_format_tmdb_item(r, media_type))
            return out

        trending_all = fmt(payloads[0].get("results", []))
        popular_movies = fmt(payloads[1].get("results", []), "movie")
        popular_tv = fmt(payloads[2].get("results", []), "tv")
        top_rated = fmt(payloads[3].get("results", []), "movie")

        hero = next((x for x in trending_all if x["backdrop"]), trending_all[0] if trending_all else None)

        return {
            "hero": hero,
            "trending": trending_all,
            "popular_movies": popular_movies,
            "popular_tv": popular_tv,
            "top_rated": top_rated,
            "bot_username": (temp.U_NAME or dreamxbotz.username or "").lstrip("@"),
        }
    except Exception as e:
        logger.error("WebApp TMDB trending error: %s", e)
        return {"error": str(e), "status": 500}


async def submit_payment_slip(request: web.Request) -> web.Response:
    try:
        data = await request.post()
        days_str = str(data.get("days") or "")
        init_data = str(data.get("init_data") or "")
        slip_field = data.get("slip")

        tg_user = validate_webapp_init_data(init_data)
        if not tg_user:
            return web.json_response(
                {"status": "error", "message": "Session verification failed. Please reopen inside Telegram."},
                status=403,
            )
        user_id = int(tg_user["id"])
        user_name = str(tg_user.get("first_name") or "User")
        if tg_user.get("last_name"):
            user_name += " " + str(tg_user["last_name"])

        if not days_str.isdigit() or int(days_str) not in PREMIUM_PLANS:
            return web.json_response({"status": "error", "message": "Invalid plan selected."}, status=400)
        plan_days = int(days_str)

        if not hasattr(slip_field, "file"):
            return web.json_response({"status": "error", "message": "No slip uploaded."}, status=400)

        file_bytes = slip_field.file.read()
        if not file_bytes:
            return web.json_response({"status": "error", "message": "Uploaded slip is empty."}, status=400)
        if len(file_bytes) > MAX_SLIP_BYTES:
            return web.json_response({"status": "error", "message": "Image too large. Max 5MB."}, status=413)

        photo_io = io.BytesIO(file_bytes)
        photo_io.name = f"{user_id}_payment_slip.jpg"

        bot_plan_name = get_plan_name(plan_days)
        btn = [[
            InlineKeyboardButton("✅ Accept", callback_data=f"accept_payment-{user_id}-{plan_days}"),
            InlineKeyboardButton("❌ Reject", callback_data=f"reject_payment-{user_id}-{plan_days}"),
        ]]
        safe_name = html.escape(user_name)
        text = (
            f"💰 <b>New Payment Received!</b>\n\n"
            f"👤 <b>User:</b> <a href=\"tg://user?id={user_id}\">{safe_name}</a>\n"
            f"🆔 <b>User ID:</b> <code>{user_id}</code>\n"
            f"💎 <b>Plan:</b> {html.escape(bot_plan_name)} ({plan_days} Days)\n"
            f"💵 <b>Amount:</b> {PREMIUM_PLANS[plan_days][0]} {PREMIUM_PLANS[plan_days][1]}"
        )

        delivered = False
        # Send to one admin destination so there is a single Accept/Reject control message.
        targets = [PREMIUM_LOGS] + list(ADMINS)
        for target in targets:
            if not target or target == -100:
                continue
            try:
                photo_io.seek(0)
                await dreamxbotz.send_photo(
                    chat_id=target,
                    photo=photo_io,
                    caption=text,
                    reply_markup=InlineKeyboardMarkup(btn),
                )
                delivered = True
                break
            except Exception as e:
                logger.warning("Could not deliver payment slip to %s: %s", target, e)

        if not delivered:
            return web.json_response(
                {"status": "error", "message": "Could not deliver slip to admin. Please contact support."},
                status=500,
            )

        try:
            await dreamxbotz.send_message(
                chat_id=user_id,
                text=(
                    f"🎉 <b>Payment Slip Received!</b>\n\n"
                    f"<blockquote>✨ Thank you! Your payment slip has been sent for verification.\n\n"
                    f"💎 <b>Plan:</b> <code>{html.escape(bot_plan_name)}</code> ({plan_days} Days)\n\n"
                    f"⏳ Once verified, your Premium access will be activated immediately!</blockquote>\n\n"
                    f"💬 <b>Support:</b> {html.escape(OWNER_LNK)}"
                ),
            )
        except Exception as e:
            logger.info("Could not send payment confirmation to user %s: %s", user_id, e)

        return web.json_response({"status": "success"})
    except Exception as e:
        logger.error("Error processing payment slip: %s", e, exc_info=True)
        return web.json_response({"status": "error", "message": "Server error processing payload."}, status=500)

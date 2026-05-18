import logging
import os
import re
import asyncio
import hashlib
from pathlib import Path
from datetime import datetime
from typing import Any, Dict, List, Set, Tuple

from dotenv import load_dotenv
from telethon import TelegramClient, events
from telethon.tl.types import MessageEntityTextUrl, MessageEntityUrl
from gmgn_kols import fetch_kol_x_usernames


load_dotenv()

API_ID = os.getenv("TG_API_ID")
API_HASH = os.getenv("TG_API_HASH")
SESSION_NAME = os.getenv("TG_SESSION_NAME", "telegram_listener_session")
TARGET_GROUP = os.getenv("TG_TARGET_GROUP", "@signalsolanaby4am")
LOG_FILE = os.getenv("TG_LOG_FILE", "telegram_messages.log")
PROCESSED_FILE = os.getenv("TG_PROCESSED_FILE", "telegram_messages_modified.log")
ENABLE_KOL_FETCH = os.getenv("TG_ENABLE_KOL_FETCH", "1") == "1"
KOL_TAG = os.getenv("TG_KOL_TAG", "renowned")
KOL_TIMEOUT_MS = int(os.getenv("TG_KOL_TIMEOUT_MS", "90000"))
KOL_MAX_TAGS = int(os.getenv("TG_KOL_MAX_TAGS", "5"))
ENABLE_X_POSTING = os.getenv("TG_ENABLE_X_POSTING", "1") == "1"
X_POST_TIMEOUT_MS = int(os.getenv("TG_X_POST_TIMEOUT_MS", "180000"))
X_POST_SCRIPT = os.getenv("TG_X_POST_SCRIPT", "x_poster.mjs")
WORKER_ITEM_TIMEOUT_MS = int(os.getenv("TG_WORKER_ITEM_TIMEOUT_MS", "240000"))
X_POST_MIN_INTERVAL_SECONDS = int(os.getenv("TG_X_POST_MIN_INTERVAL_SECONDS", "300"))

# Queue + dedup state (single-process runtime).
ALERT_QUEUE: "asyncio.Queue[Dict[str, Any]]" = asyncio.Queue()
ENQUEUED_MESSAGE_IDS: Set[int] = set()
PROCESSED_MESSAGE_IDS: Set[int] = set()
POSTED_TEXT_HASHES: Set[str] = set()
LAST_X_POST_TS: float = 0.0


def build_logger() -> logging.Logger:
    logger = logging.getLogger("telegram-group-listener")
    logger.setLevel(logging.INFO)

    formatter = logging.Formatter("%(asctime)s | %(levelname)s | %(message)s")

    file_handler = logging.FileHandler(LOG_FILE, encoding="utf-8")
    file_handler.setFormatter(formatter)

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)

    logger.addHandler(file_handler)
    logger.addHandler(stream_handler)
    return logger


def validate_config() -> None:
    if not API_ID or not API_HASH:
        raise ValueError(
            "Missing TG_API_ID or TG_API_HASH. Create a .env file or export env vars."
        )


def extract_social_links(raw_text: str, message) -> List[Tuple[str, str]]:
    raw_social_links: List[Tuple[str, str]] = []
    seen_urls = set()
    excluded_domains = {
        "pump.fun",
        "mevx.io",
        "solscan.io",
        "dexscreener.com",
        "birdeye.so",
    }

    def add_raw(label: str, url: str) -> None:
        clean_url = url.strip().rstrip(").,")
        if not clean_url or clean_url in seen_urls:
            return
        seen_urls.add(clean_url)
        raw_social_links.append((label, clean_url))

    all_lines = raw_text.splitlines()
    social_start_idx = -1
    for idx, line in enumerate(all_lines):
        if re.search(r"socials", line, flags=re.IGNORECASE):
            social_start_idx = idx
            break

    scoped_lines = all_lines[social_start_idx + 1 :] if social_start_idx >= 0 else all_lines

    for line in scoped_lines:
        line_clean = line.strip()
        if not line_clean:
            continue

        if re.search(r"telegram", line_clean, flags=re.IGNORECASE):
            handle = re.search(r"@([A-Za-z0-9_]{3,})", line_clean)
            if handle:
                add_raw("Telegram", f"https://t.me/{handle.group(1)}")

        if re.search(r"\bx\b|twitter", line_clean, flags=re.IGNORECASE):
            handle = re.search(r"@([A-Za-z0-9_]{3,})", line_clean)
            if handle:
                add_raw("X", f"https://x.com/{handle.group(1)}")

        for url in re.findall(r"https?://[^\s)]+", line_clean):
            label = "Website"
            if "t.me/" in url:
                label = "Telegram"
            elif "x.com/" in url or "twitter.com/" in url:
                label = "X"
            add_raw(label, url)

        domains = re.findall(
            r"\b(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}(?:/[^\s)]*)?\b",
            line_clean,
            flags=re.IGNORECASE,
        )
        for domain in domains:
            if line_clean.startswith("http"):
                continue
            add_raw("Website", f"https://{domain}")

    text = message.message or ""
    for entity in message.entities or []:
        snippet = text[entity.offset : entity.offset + entity.length].strip()
        if social_start_idx >= 0 and not re.search(
            r"(social|x|twitter|telegram|website|web)", snippet, flags=re.IGNORECASE
        ):
            continue

        label = "Website"
        if re.search(r"telegram", snippet, flags=re.IGNORECASE):
            label = "Telegram"
        elif re.search(r"\bx\b|twitter", snippet, flags=re.IGNORECASE):
            label = "X"

        if isinstance(entity, MessageEntityTextUrl):
            url = entity.url
            if "t.me/" in url:
                label = "Telegram"
            elif "x.com/" in url or "twitter.com/" in url:
                label = "X"
            add_raw(label, url)
        elif isinstance(entity, MessageEntityUrl):
            url = snippet
            if "t.me/" in url:
                label = "Telegram"
            elif "x.com/" in url or "twitter.com/" in url:
                label = "X"
            add_raw(label, url)

    def is_excluded_website(url: str) -> bool:
        lowered = url.lower()
        return any(domain in lowered for domain in excluded_domains)

    def clean_x_url(url: str) -> str:
        return url.rstrip("/")

    telegram_best = ""
    x_best = ""
    website_best = ""

    for label, url in raw_social_links:
        url_l = url.lower()
        if label == "Telegram":
            if "t.me/" in url_l and not telegram_best:
                telegram_best = url
        elif label == "X":
            normalized = clean_x_url(url)
            normalized_l = normalized.lower()
            if "/search" in normalized_l:
                continue
            if "/status/" in normalized_l and x_best:
                continue
            if not x_best:
                x_best = normalized
            elif "/status/" in x_best.lower() and "/status/" not in normalized_l:
                # Prefer clean profile links over status links.
                x_best = normalized
        else:
            if is_excluded_website(url_l):
                continue
            if not website_best:
                website_best = url

    final_links: List[Tuple[str, str]] = []
    if telegram_best:
        final_links.append(("Telegram", telegram_best))
    if x_best:
        final_links.append(("X", x_best))
    if website_best:
        final_links.append(("Website", website_best))

    return final_links


def extract_dev_address(raw_text: str, message) -> str:
    solscan_match = re.search(
        r"https?://(?:www\.)?solscan\.io/account/([1-9A-HJ-NP-Za-km-z]{32,50})",
        raw_text,
        flags=re.IGNORECASE,
    )
    if solscan_match:
        return solscan_match.group(1)

    text = message.message or ""
    for entity in message.entities or []:
        if isinstance(entity, MessageEntityTextUrl):
            entity_url = entity.url or ""
        elif isinstance(entity, MessageEntityUrl):
            entity_url = text[entity.offset : entity.offset + entity.length].strip()
        else:
            continue

        url_match = re.search(
            r"https?://(?:www\.)?solscan\.io/account/([1-9A-HJ-NP-Za-km-z]{32,50})",
            entity_url,
            flags=re.IGNORECASE,
        )
        if url_match:
            return url_match.group(1)

    return ""


def extract_token_ca(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for line in lines:
        if re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{32,50}", line):
            return line

    ca_match_inline = re.search(r"\b([1-9A-HJ-NP-Za-km-z]{32,50})\b", text)
    if ca_match_inline:
        return ca_match_inline.group(1)
    return ""


def extract_token_name(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for line in lines:
        if "|" not in line:
            continue
        if re.search(
            r"(Top\s*10|min a day|marketcap|holders|volume|liquidity|socials)",
            line,
            flags=re.IGNORECASE,
        ):
            continue
        if len(line) > 120:
            continue
        cleaned = re.sub(r"^[^\w]*", "", line).strip()
        if cleaned:
            return cleaned
    return ""


def is_small_alert_message(raw_text: str) -> bool:
    has_multiplier = bool(
        re.search(
            r"x\d+(?:\.\d+)?\s+in\s+(?:(?:\d+h(?:\s*:\s*)?)?\d+m|\d+h)",
            raw_text,
            flags=re.IGNORECASE,
        )
    )
    has_from_to = bool(
        re.search(
            r"From\s+\$?[0-9,]+(?:\.[0-9]+)?\s*[↗\-→]+\s*\$?[0-9,]+(?:\.[0-9]+)?",
            raw_text,
            flags=re.IGNORECASE,
        )
    )
    return has_multiplier and has_from_to


def modify_message(
    raw_text: str,
    social_links: List[Tuple[str, str]],
    dev_address: str,
    reply_text: str = "",
    kol_usernames: List[str] | None = None,
) -> str:
    lines = [line.strip() for line in raw_text.splitlines() if line.strip()]

    def get_value(pattern: str, default: str = "") -> str:
        match = re.search(pattern, raw_text, flags=re.IGNORECASE)
        if match:
            return match.group(1).strip()
        return default

    token_ca = extract_token_ca(raw_text)

    marketcap = get_value(r"Marketcap:\s*\$?([^\n]+)")
    age = get_value(r"Age:\s*([^\n]+)")
    dev_raw = get_value(r"Dev:\s*([^\n]+)")
    holders = get_value(r"Holders:\s*([^\n]+)")
    top10 = get_value(r"Top\s*10\s*holders:\s*([^\n]+)")
    volume = get_value(r"Volume:\s*\$?([^\n]+)")
    platform = get_value(r"Platform:\s*([^\n]+)")
    liquidity = get_value(r"Liquidity:\s*\$?([^\n]+)")
    dev_pct = ""
    dev_pct_match = re.search(r"Dev:\s*[^\n]*\(\s*[^0-9]*([0-9]+(?:\.[0-9]+)?)%\s*\)", raw_text)
    if dev_pct_match:
        dev_pct = f"{dev_pct_match.group(1)}%"

    multiplier_line_match = re.search(
        r"(x\d+(?:\.\d+)?\s+in\s+(?:(?:\d+h(?:\s*:\s*)?)?\d+m|\d+h))",
        raw_text,
        flags=re.IGNORECASE,
    )
    multiplier_line = multiplier_line_match.group(1) if multiplier_line_match else ""

    from_line_match = re.search(
        r"(From\s+\$?[0-9,]+(?:\.[0-9]+)?\s*[↗\-→]+\s*\$?[0-9,]+(?:\.[0-9]+)?)",
        raw_text,
        flags=re.IGNORECASE,
    )
    from_line = from_line_match.group(1) if from_line_match else ""

    token_name = extract_token_name(raw_text)

    is_small_alert = bool(multiplier_line and from_line)
    if is_small_alert:
        # Small alerts are replies; prefer CA/name from the replied full message.
        if reply_text:
            if not token_ca:
                token_ca = extract_token_ca(reply_text)
            if not token_name:
                token_name = extract_token_name(reply_text)

        small_template_lines = ["Next Pump Alert 📡", ""]
        if token_name:
            small_template_lines.append(f"Token Name: {token_name}")
            small_template_lines.append("")
        if token_ca:
            ca_for_url = re.sub(r"[^A-Za-z0-9]", "", token_ca)
            small_template_lines.append(f"Trade: gmgn.ai/sol/token/YCnwKRcG_{ca_for_url}")
            small_template_lines.append("")
            small_template_lines.append(f"CA: {token_ca}")
            small_template_lines.append("")
        if multiplier_line:
            small_template_lines.append(multiplier_line)
        if from_line:
            small_template_lines.append(from_line)
        small_text = "\n".join(small_template_lines).strip()
        # Do not emit extremely incomplete small alerts.
        if "CA:" not in small_text and "Token Name:" not in small_text:
            return ""
        return small_text

    top10_number = top10
    if top10_number and not top10_number.endswith("%"):
        top10_number = f"{top10_number}%"

    dev_display = dev_raw
    if dev_display:
        dev_display = dev_display.split("(")[0].strip()
    if dev_address:
        dev_display = dev_address

    lines = ["📡 Radar Found One", ""]

    if token_name:
        lines.append(f"Token Name: {token_name}")
        lines.append("")

    if token_ca:
        ca_for_url = re.sub(r"[^A-Za-z0-9]", "", token_ca)
        lines.append(f"Trade: gmgn.ai/sol/token/YCnwKRcG_{ca_for_url}")
        lines.append("")
        lines.append(f"CA: {token_ca}")
        lines.append("")

    if marketcap:
        lines.append(f"💰 MarketCap: ${marketcap}")
    if volume:
        lines.append(f"🚀 Volume: ${volume}")
    if marketcap or volume:
        lines.append("")

    if liquidity:
        lines.append(f"💧 Liquidity: ${liquidity}")
    if age:
        lines.append(f"⏱ Age: {age} 🆕 NEW")
    if liquidity or age:
        lines.append("")

    if dev_display:
        dev_line = f"👨‍💻 Dev: {dev_display}"
        if dev_pct:
            dev_line += f" ({dev_pct})"
        lines.append(dev_line)
    if holders:
        lines.append(f"👥 Holders: {holders}")
    if top10_number:
        lines.append(f"     ↳ Top 10: {top10_number}")

    if social_links:
        lines.append("")
        lines.append("🌐 Socials:")
        for label, url in social_links:
            lines.append(f"- {label}: {url}")

    if kol_usernames:
        tags = " ".join(f"@{u}" for u in kol_usernames if u)
        if tags:
            lines.append("")
            lines.append(f"🏷 KOLs: {tags}")

    while lines and lines[-1] == "":
        lines.pop()

    full_text = "\n".join(lines)
    # Prevent accidental header-only posts on noisy/partial messages.
    has_core_identity = ("CA:" in full_text) or ("Token Name:" in full_text)
    has_core_metrics = any(
        marker in full_text
        for marker in ("💰 MarketCap:", "🚀 Volume:", "💧 Liquidity:", "👥 Holders:")
    )
    if not has_core_identity or not has_core_metrics:
        return ""
    return full_text


def append_processed_message(
    message_id: int, sender_name: str, event_time: str, modified_text: str
) -> None:
    _ = (message_id, sender_name, event_time)
    line = f"{modified_text}\n\n"
    with open(PROCESSED_FILE, "a", encoding="utf-8") as processed_file:
        processed_file.write(line)


async def post_to_x(message_text: str, logger: logging.Logger) -> bool:
    script_path = str((Path(__file__).resolve().parent / X_POST_SCRIPT).resolve())
    env = os.environ.copy()
    env["POST_TEXT"] = message_text

    try:
        process = await asyncio.create_subprocess_exec(
            "node",
            script_path,
            "--require-post-text-env",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
    except Exception as exc:
        logger.warning("Failed to start X posting process: %s", str(exc))
        return False

    try:
        stdout, stderr = await asyncio.wait_for(
            process.communicate(), timeout=X_POST_TIMEOUT_MS / 1000
        )
    except asyncio.TimeoutError:
        process.kill()
        await process.communicate()
        logger.warning("X posting timed out after %sms", X_POST_TIMEOUT_MS)
        return False

    if process.returncode != 0:
        logger.warning(
            "X posting failed (code=%s): %s",
            process.returncode,
            (stderr.decode("utf-8", errors="ignore") or stdout.decode("utf-8", errors="ignore")).strip(),
        )
        return False

    logger.info("X post submitted successfully.")
    return True


def message_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


async def process_queue_item(item: Dict[str, Any], logger: logging.Logger) -> None:
    global LAST_X_POST_TS
    message_text = item["message_text"]
    message_id = item["message_id"]
    sender_name = item["sender_name"]
    event_time = item["event_time"]
    event_message = item["event_message"]
    reply_text = item["reply_text"]

    social_links = extract_social_links(message_text, event_message)
    dev_address = extract_dev_address(message_text, event_message)

    kol_usernames: List[str] = []
    if ENABLE_KOL_FETCH and not is_small_alert_message(message_text):
        token_ca = extract_token_ca(message_text)
        if token_ca:
            try:
                kol_usernames = await fetch_kol_x_usernames(
                    token_ca,
                    tag=KOL_TAG,
                    timeout_ms=KOL_TIMEOUT_MS,
                    headless=True,
                )
            except Exception as exc:
                logger.warning("KOL fetch failed for CA=%s: %s", token_ca, str(exc))
            kol_usernames = kol_usernames[:KOL_MAX_TAGS]

    modified_text = modify_message(
        message_text,
        social_links,
        dev_address,
        reply_text,
        kol_usernames,
    )
    if not modified_text.strip():
        logger.info(
            "Skip message_id=%s: formatted output incomplete/empty (no post).",
            message_id,
        )
        PROCESSED_MESSAGE_IDS.add(message_id)
        return

    append_processed_message(message_id, sender_name, event_time, modified_text)

    if ENABLE_X_POSTING:
        text_digest = message_hash(modified_text)
        if text_digest in POSTED_TEXT_HASHES:
            logger.info(
                "Skip X posting for message_id=%s (duplicate formatted content).",
                message_id,
            )
        else:
            now_ts = asyncio.get_running_loop().time()
            wait_seconds = X_POST_MIN_INTERVAL_SECONDS - (now_ts - LAST_X_POST_TS)
            if wait_seconds > 0:
                logger.info(
                    "X cooldown active. Waiting %.1fs before next post.",
                    wait_seconds,
                )
                await asyncio.sleep(wait_seconds)
            posted_ok = await post_to_x(modified_text, logger)
            if posted_ok:
                LAST_X_POST_TS = asyncio.get_running_loop().time()
                POSTED_TEXT_HASHES.add(text_digest)

    PROCESSED_MESSAGE_IDS.add(message_id)


async def queue_worker(logger: logging.Logger) -> None:
    logger.info("Queue worker started (single worker mode).")
    while True:
        item = await ALERT_QUEUE.get()
        message_id = item.get("message_id")
        try:
            if message_id in PROCESSED_MESSAGE_IDS:
                logger.info("Skip queue item message_id=%s (already processed).", message_id)
                continue

            await asyncio.wait_for(
                process_queue_item(item, logger),
                timeout=WORKER_ITEM_TIMEOUT_MS / 1000,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "Queue worker timeout for message_id=%s after %sms",
                message_id,
                WORKER_ITEM_TIMEOUT_MS,
            )
            if message_id is not None:
                PROCESSED_MESSAGE_IDS.add(message_id)
        except Exception as exc:
            logger.warning(
                "Queue worker error for message_id=%s: %s",
                message_id,
                str(exc),
            )
            if message_id is not None:
                PROCESSED_MESSAGE_IDS.add(message_id)
        finally:
            if isinstance(message_id, int):
                ENQUEUED_MESSAGE_IDS.discard(message_id)
            ALERT_QUEUE.task_done()


def main() -> None:
    validate_config()
    logger = build_logger()

    client = TelegramClient(SESSION_NAME, int(API_ID), API_HASH)

    @client.on(events.NewMessage(chats=TARGET_GROUP))
    async def handle_new_message(event):
        sender = await event.get_sender()
        sender_name = (
            getattr(sender, "username", None)
            or getattr(sender, "first_name", None)
            or "unknown"
        )
        message_text = event.message.message or "[non-text message]"
        message_id = event.message.id
        event_time = datetime.utcnow().isoformat()
        if message_id in ENQUEUED_MESSAGE_IDS or message_id in PROCESSED_MESSAGE_IDS:
            logger.info("Skip duplicate incoming message_id=%s", message_id)
            return

        reply_message = await event.message.get_reply_message()
        reply_text = reply_message.message if reply_message and reply_message.message else ""

        logger.info(
            "group=%s | message_id=%s | sender=%s | utc=%s | text=%s",
            TARGET_GROUP,
            message_id,
            sender_name,
            event_time,
            message_text.replace("\n", " ").strip(),
        )
        ENQUEUED_MESSAGE_IDS.add(message_id)
        await ALERT_QUEUE.put(
            {
                "message_id": message_id,
                "sender_name": sender_name,
                "event_time": event_time,
                "message_text": message_text,
                "event_message": event.message,
                "reply_text": reply_text,
            }
        )
        logger.info("Queued message_id=%s (queue_size=%s)", message_id, ALERT_QUEUE.qsize())

    logger.info("Listening for new messages in %s", TARGET_GROUP)
    logger.info("Logs are written to %s", LOG_FILE)
    logger.info("Modified messages are written to %s", PROCESSED_FILE)
    logger.info("Auto X posting is %s", "enabled" if ENABLE_X_POSTING else "disabled")
    logger.info("Queue worker timeout is %sms", WORKER_ITEM_TIMEOUT_MS)
    logger.info("Min interval between X posts is %ss", X_POST_MIN_INTERVAL_SECONDS)

    with client:
        client.loop.create_task(queue_worker(logger))
        client.run_until_disconnected()


if __name__ == "__main__":
    main()

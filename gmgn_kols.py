import asyncio
import re
from typing import Any, Dict, List, Optional

from playwright.async_api import Browser, Page, async_playwright


TOKEN_HOLDERS_PATH = "/vas/api/v1/token_holders/sol/"


def _mint_from_token_holders_url(url: str) -> Optional[str]:
    try:
        parts = [p for p in url.split("?")[0].split("/") if p]
        sol_idx = len(parts) - 1 - parts[::-1].index("sol")
        if sol_idx >= 0 and sol_idx + 1 < len(parts):
            return parts[sol_idx + 1]
    except ValueError:
        return None
    return None


def _extract_holder_rows(payload: Any) -> List[Dict[str, Any]]:
    if payload is None:
        return []
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    if not isinstance(payload, dict):
        return []

    root = payload.get("data", payload)
    if isinstance(root, list):
        return [x for x in root if isinstance(x, dict)]
    if isinstance(root, dict):
        for key in ("list", "holders", "items"):
            value = root.get(key)
            if isinstance(value, list):
                return [x for x in value if isinstance(x, dict)]
        nested_list = root.get("data", {}).get("list")
        if isinstance(nested_list, list):
            return [x for x in nested_list if isinstance(x, dict)]

    if isinstance(payload.get("list"), list):
        return [x for x in payload["list"] if isinstance(x, dict)]
    return []


def _extract_twitter_usernames(payload: Any, limit: int = 8) -> List[str]:
    rows = _extract_holder_rows(payload)
    out: List[str] = []
    seen = set()
    for row in rows:
        raw = row.get("twitter_username")
        if not isinstance(raw, str):
            continue
        username = raw.strip().lstrip("@")
        if not username:
            continue
        key = username.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(username)
        if len(out) >= limit:
            break
    return out


async def _click_holders_ui(page: Page, timeout_ms: int) -> None:
    # Best-effort; GMGN UI changes often.
    selectors = [
        'role=tab[name=/Holders/i]',
        "div.pi-tabs-tab:has-text('Holders')",
        "text=Holders",
    ]
    for selector in selectors:
        try:
            loc = page.locator(selector).first
            await loc.click(timeout=min(timeout_ms, 8000))
            await asyncio.sleep(0.3)
            break
        except Exception:
            continue


async def fetch_kol_x_usernames(
    ca: str,
    tag: str = "renowned",
    timeout_ms: int = 90000,
    headless: bool = False,
) -> List[str]:
    token_url = f"https://gmgn.ai/sol/token/{ca}"
    captured_base_url: Optional[str] = None

    async with async_playwright() as p:
        browser: Browser = await p.chromium.launch(
            headless=headless,
            args=["--disable-blink-features=AutomationControlled"],
        )
        context = await browser.new_context(
            viewport={"width": 1536, "height": 900},
            locale="en-US",
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
        )
        page = await context.new_page()

        def on_response(response) -> None:
            nonlocal captured_base_url
            url = response.url
            if TOKEN_HOLDERS_PATH not in url:
                return
            if response.status != 200:
                return
            mint = _mint_from_token_holders_url(url)
            if mint == ca:
                captured_base_url = url

        page.on("response", on_response)

        try:
            await page.goto(token_url, wait_until="domcontentloaded", timeout=timeout_ms)
            await _click_holders_ui(page, timeout_ms)

            if not captured_base_url:
                try:
                    resp = await page.wait_for_response(
                        lambda r: TOKEN_HOLDERS_PATH in r.url
                        and r.status == 200
                        and _mint_from_token_holders_url(r.url) == ca,
                        timeout=min(timeout_ms, 20000),
                    )
                    captured_base_url = resp.url
                except Exception:
                    pass

            if not captured_base_url:
                await browser.close()
                return []

            match = re.match(r"^(https?://[^?]+)(\?.*)?$", captured_base_url)
            if not match:
                await browser.close()
                return []

            base = match.group(1)
            query = match.group(2) or ""
            existing_params = query.lstrip("?").split("&") if query else []
            params = [p for p in existing_params if p and not p.startswith("tag=")]
            params.append(f"tag={tag}")
            fetch_url = f"{base}?{'&'.join(params)}"

            payload = await page.evaluate(
                """
                async (url) => {
                    const r = await fetch(url, { credentials: "include" });
                    if (!r.ok) return null;
                    try { return await r.json(); } catch { return null; }
                }
                """,
                fetch_url,
            )
            usernames = _extract_twitter_usernames(payload)
            await browser.close()
            return usernames
        except Exception:
            await browser.close()
            return []

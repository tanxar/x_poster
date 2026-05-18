import argparse
import asyncio
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from playwright.async_api import async_playwright


load_dotenv()

PROFILE_DIR = Path.cwd() / "chrome-profile"
X_HOME = "https://x.com/home"
X_COMPOSE = "https://x.com/compose/post"
DEFAULT_POST_TEXT = "Hello, how's trading today?"


def required_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ValueError(f"Missing required env var: {name}")
    return value


async def run_setup(context, page) -> None:
    print("Setup mode: κανε login χειροκινητα στο X παραθυρο.")
    await page.goto(X_HOME, wait_until="domcontentloaded")
    print("Μολις μπεις στο account, πατα Enter εδω για να κλεισει το setup.")

    await asyncio.to_thread(sys.stdin.readline)

    print(f"Persistent profile saved at: {PROFILE_DIR}")
    await context.close()


async def create_post(page, post_text: str) -> None:
    await page.goto(X_COMPOSE, wait_until="domcontentloaded")

    editor = page.locator(
        'div[data-testid="tweetTextarea_0"], div[role="textbox"][aria-label*="Post text"]'
    ).first
    await editor.wait_for(timeout=30000)
    await editor.click()
    await editor.fill(post_text)

    post_button = page.locator('button[data-testid="tweetButton"]')
    await post_button.wait_for(timeout=30000)
    await post_button.click()


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--setup", action="store_true")
    parser.add_argument("--post-text", type=str, default=None)
    parser.add_argument("--headless", action="store_true")
    parser.add_argument(
        "--require-post-text-env",
        action="store_true",
        help="Require POST_TEXT env var instead of fallback default text.",
    )
    args = parser.parse_args()

    if args.setup:
        post_text = ""
    elif args.post_text and args.post_text.strip():
        post_text = args.post_text.strip()
    elif args.require_post_text_env:
        post_text = required_env("POST_TEXT")
    else:
        post_text = os.getenv("POST_TEXT", "").strip() or DEFAULT_POST_TEXT

    PROFILE_DIR.mkdir(parents=True, exist_ok=True)

    async with async_playwright() as p:
        context = await p.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR),
            headless=args.headless,
            slow_mo=70,
            args=["--disable-blink-features=AutomationControlled"],
        )

        page = context.pages[0] if context.pages else await context.new_page()

        if args.setup:
            await run_setup(context, page)
            return

        await create_post(page, post_text)
        print("Post submitted.")
        await context.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)

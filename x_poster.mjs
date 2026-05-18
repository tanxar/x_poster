#!/usr/bin/env node
import "dotenv/config";
import { launchPersistentContext } from "cloakbrowser";
import path from "node:path";
import process from "node:process";

const PROFILE_DIR = path.resolve(
  process.cwd(),
  process.env.X_CLOAK_PROFILE_DIR?.trim() || "cloak-profile",
);
const X_HOME = "https://x.com/home";
const X_COMPOSE = "https://x.com/compose/post";
const DEFAULT_POST_TEXT = `📡 Radar Found One

Token Name: Luke Battles Cancer Fund | LUKE

Trade: gmgn.ai/sol/token/YCnwKRcG_3Yv9g37xdRHusZqb9Aji1kGKgy3zYcMnBRb6htsDpump

CA: 3Yv9g37xdRHusZqb9Aji1kGKgy3zYcMnBRb6htsDpump

💰 MarketCap: $82,089
🚀 Volume: $424,284

💧 Liquidity: $22,767
⏱ Age: 1h : 54m 🆕 NEW

👨‍💻 Dev: FnW6MLyu5UX1G4fYcmmBrPy46foBi6vm4GTWNZQkxUrF (0%)
👥 Holders: 532
     ↳ Top 10: 23%

🌐 Socials:
- X: https://x.com/THETRENCHERYA`;

function requiredEnv(name) {
  const value = process.env[name];
  if (!value || !value.trim()) {
    throw new Error(`Missing required env var: ${name}`);
  }
  return value.trim();
}

async function runSetup(context, page) {
  console.log("Setup mode: κανε login χειροκινητα στο X παραθυρο.");
  await page.goto(X_HOME, { waitUntil: "domcontentloaded" });
  console.log("Μολις μπεις στο account, πατα Enter εδω για να κλεισει το setup.");

  await new Promise((resolve) => {
    process.stdin.resume();
    process.stdin.once("data", resolve);
  });

  console.log(`Persistent profile saved at: ${PROFILE_DIR}`);
  await context.close();
}

/** Split body vs 🏷 KOLs line so we can type each @handle and press Enter (mention picker). */
function splitKolsSection(postText) {
  const marker = "🏷 KOLs:";
  const idx = postText.indexOf(marker);
  if (idx === -1) {
    return { main: postText, handles: [] };
  }
  const main = postText.slice(0, idx).trimEnd();
  const tail = postText.slice(idx + marker.length).trim();
  const handles = tail.split(/\s+/).filter((t) => t.startsWith("@"));
  return { main, handles };
}

async function createPost(page, postText) {
  await page.goto(X_COMPOSE, { waitUntil: "domcontentloaded" });

  const editor = page.locator(
    'div[data-testid="tweetTextarea_0"], div[role="textbox"][aria-label*="Post text"]',
  );
  await editor.first().waitFor({ timeout: 30000 });
  await editor.first().click();
  const { main, handles } = splitKolsSection(postText);

  if (handles.length === 0) {
    await editor.first().fill(postText);
  } else {
    await editor.first().fill(main);
    await page.keyboard.press("Enter");
    await page.keyboard.press("Enter");
    await page.keyboard.type("🏷 KOLs: ", { delay: 25 });
    for (const handle of handles) {
      await page.keyboard.type(handle, { delay: 35 });
      await page.keyboard.press("Enter");
    }
  }

  const postButton = page.locator('button[data-testid="tweetButton"]');
  await postButton.waitFor({ timeout: 30000 });
  await postButton.click();
}

async function main() {
  const setupMode = process.argv.includes("--setup");
  const requireEnvText = process.argv.includes("--require-post-text-env");

  const postText = setupMode
    ? ""
    : requireEnvText
      ? requiredEnv("POST_TEXT")
      : process.env.POST_TEXT?.trim() || DEFAULT_POST_TEXT;

  const context = await launchPersistentContext({
    userDataDir: PROFILE_DIR,
    headless: false,
    humanize: true,
  });

  const page = context.pages()[0] ?? (await context.newPage());

  if (setupMode) {
    await runSetup(context, page);
    return;
  }

  await createPost(page, postText);
  console.log("Post submitted.");

  await context.close();
}

main().catch((error) => {
  console.error(error.message || error);
  process.exit(1);
});

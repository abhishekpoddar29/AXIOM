import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { chromium } from "playwright";

const keyframesDir = process.env.AXIOM_KEYFRAMES_DIR || "/tmp/axiom-keyframes";
fs.mkdirSync(keyframesDir, { recursive: true });

const html = fs.readFileSync(path.resolve("index.html"));
const server = http.createServer((_req, res) => {
  res.writeHead(200, { "Content-Type": "text/html; charset=utf-8" });
  res.end(html);
});

await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
const { port } = server.address();
const url = `http://127.0.0.1:${port}/`;

const launchArgs = (process.env.AXIOM_PLAYWRIGHT_ARGS || "--no-sandbox")
  .split(/\s+/)
  .filter(Boolean);
const browser = await chromium.launch({ headless: true, args: launchArgs });
try {
  const page = await browser.newPage({ viewport: { width: 400, height: 320 } });
  const errors = [];
  page.on("pageerror", (err) => errors.push(err.message));
  page.on("console", (msg) => {
    if (msg.type() === "error") errors.push(msg.text());
  });

  await page.clock.install();
  await page.goto(url);
  const canvas = page.locator("#board");
  await page.screenshot({ path: path.join(keyframesDir, "01_title.png") });
  const before = await canvas.screenshot();

  await page.keyboard.press("Enter");
  await page.clock.fastForward(1100);
  await page.keyboard.press("ArrowRight");
  const after = await canvas.screenshot();
  await page.screenshot({ path: path.join(keyframesDir, "02_playing.png") });

  if (Buffer.compare(before, after) === 0) {
    throw new Error("Canvas did not change after virtual clock gravity and ArrowRight input.");
  }
  const stateText = await page.locator("#state").textContent();
  const xText = await page.locator("#pos-x").textContent();
  const yText = await page.locator("#pos-y").textContent();
  if (stateText !== "PLAYING" || Number(xText) <= 40 || Number(yText) <= 20) {
    throw new Error(`Unexpected HUD state: state=${stateText} x=${xText} y=${yText}`);
  }

  await page.evaluate(() => window.dispatchEvent(new Event("blur")));
  const pausedText = await page.locator("#state").textContent();
  if (pausedText !== "PAUSED") {
    throw new Error(`Expected PAUSED after blur, got ${pausedText}`);
  }
  await page.screenshot({ path: path.join(keyframesDir, "03_paused.png") });

  if (errors.length > 0) {
    throw new Error(`Console/page errors detected: ${errors.join("; ")}`);
  }
  console.log("LAYER2_GUI_OK");
} finally {
  await browser.close();
  server.close();
}

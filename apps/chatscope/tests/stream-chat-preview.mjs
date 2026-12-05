import {goToPage,openExamples} from './ui_navigation.mjs';
import { chromium } from "playwright";
import { createServer } from "node:http";
import { readFile, mkdir } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import assert from "node:assert/strict";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const assets = new Set(["index.html", "app.js", "style.css", "app-icon.svg", "tooltip_controller.js", "ui_help.js", "navigation_controller.js", "dom_helpers.js",
  "review_gallery_view.js", "clip_production_view.js", "subtitle_editor_view.js", "tauri_client.js", "fonts/InterVariable.woff2"]);
const server = createServer(async (request, response) => {
  const file = request.url === "/" ? "index.html" : request.url.slice(1);
  if (!assets.has(file)) { response.writeHead(404); response.end(); return; }
  response.setHeader("Content-Type", file.endsWith(".js") ? "application/javascript"
    : file.endsWith(".css") ? "text/css" : file.endsWith(".svg") ? "image/svg+xml" : file.endsWith(".woff2") ? "font/woff2" : "text/html");
  response.end(await readFile(path.join(root, "ui", file)));
});
await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
const browser = await chromium.launch({channel: "msedge", headless: true});
const errors = [];
try {
  const page = await browser.newPage({viewport: {width: 1100, height: 900}});
  page.on("pageerror", error => errors.push(error.message));
  await page.addInitScript(() => {
    window.chatCalls = [];
    const empty = {provider: "", source: null, status: "", detail: "", total: 0,
      matched: 0, position: 0, elapsed: 0, messages: [], moments: [],
      analysis: {users: 0, reactions: 0, bins: [], highlights: []}, canExport: false};
    let session = {...empty};
    window.__TAURI__ = {core: {invoke: async (name, args) => {
      window.chatCalls.push({name, args});
      if (name === "get_snapshot") return session;
      if (name === "get_production") return {status: "idle", busy: false, clips: []};
      if (name === "pick_chat_archive") return "C:\\clips\\chat.json";
      if (name === "start_capture") {
        session = {...empty, provider: "youtube", status: "complete", canExport: true,
          source: {id: "video1", kind: "youtube", url: args.url, title: "Video",
            channel: "Test", duration: 120, start: 0, end: 120},
          video: {availability: "available", signal: "audio_energy", points: []}};
        return;
      }
      if (name === "create_clips") return;
      return null;
    }}};
  });
  await page.goto("http://127.0.0.1:" + server.address().port);
  assert.equal(await page.locator("#render-captions").isChecked(), true);
  assert.equal(await page.locator("#caption-style").inputValue(), "word_highlight");
  await goToPage(page,'settings-chat');
  await page.locator("#render-chat").check();

  assert.equal(await page.locator("#chat-offset").isEnabled(), true);
  await page.locator("#chat-offset").fill("2.5");
  assert.equal(await page.locator("#chat-count").count(), 0);
  assert.equal(await page.locator("#chat-required").count(), 0);
  await page.locator("#chat-import").click();
  assert.equal(await page.locator("#chat-archive").textContent(), "C:\\clips\\chat.json");
  await goToPage(page,'analysis');
  await openExamples(page);
  await page.locator("#example-youtube").click();
  await page.locator("#start").click();
  await page.waitForFunction(() => window.chatCalls.some(call => call.name === "start_capture"));
  assert.equal(await page.evaluate(() => window.chatCalls.find(call => call.name === "start_capture").args.recordChat), true);
  await goToPage(page,'production-cut');
  await page.locator("#render-start").fill("0");
  await page.locator("#render-end").fill("5");
  await goToPage(page,'production-cut');
  await page.locator("#render-selection").click();
  const profile = await page.evaluate(() => window.chatCalls.find(call => call.name === "create_clips").args.renderProfile.chatProfile);
  assert.equal(profile.offsetSeconds, 2.5);
  assert.equal(profile.layout, "stacked");
  assert.equal(await page.locator("#chat-position").count(), 0);
  assert.equal(profile.appearance, "native");
  assert.equal(profile.required, false);
  assert.equal(profile.archivePath, "C:\\clips\\chat.json");
  await goToPage(page,'settings-chat');
  await page.locator("#render-chat").uncheck();
  assert.equal(await page.locator("#chat-offset").isDisabled(), true);
  await goToPage(page,'production-cut');
  await page.locator("#render-selection").click();
  assert.equal(await page.evaluate(() => window.chatCalls.filter(call => call.name === "create_clips").at(-1).args.renderProfile.chatProfile === undefined), true);
  await mkdir(path.join(root, "artifacts"), {recursive: true});
  await page.screenshot({path: path.join(root, "artifacts/stream-chat-ui.png"), fullPage: true});
  assert.deepEqual(errors, []);
  console.log("Stream chat UI: capture intent, import, profile, disabled defaults and rendering request passed.");
} finally {
  await browser.close();
  await new Promise(resolve => server.close(resolve));
}

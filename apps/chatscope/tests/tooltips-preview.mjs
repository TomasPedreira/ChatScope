import {goToPage,openExamples} from './ui_navigation.mjs';
import { chromium } from 'playwright';
import { createServer } from 'node:http';
import { readFile, mkdir } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import assert from 'node:assert/strict';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const server = createServer(async (req, res) => {
  try {
    const file = req.url === '/' ? 'index.html' : decodeURIComponent(req.url.slice(1));
    if (file.includes('..')) { res.writeHead(404); return res.end(); }
    res.setHeader('Content-Type', file.endsWith('.js') ? 'application/javascript' : file.endsWith('.css') ? 'text/css' : file.endsWith('.svg') ? 'image/svg+xml' : 'text/html');
    res.end(file === 'app.js' ? '' : await readFile(path.join(root, 'ui', file)));
  } catch { res.writeHead(404); res.end(); }
});
await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
const browser = await chromium.launch({ channel: 'msedge', headless: true });
const page = await browser.newPage({ viewport: { width: 1280, height: 860 } });
const errors = [];
page.on('pageerror', error => errors.push(error.message));
const tooltip = page.locator('#ui-tooltip');
const fitsViewport = () => tooltip.evaluate(element => {
  const bounds = element.getBoundingClientRect();
  return bounds.left >= 0 && bounds.top >= 0 && bounds.right <= innerWidth && bounds.bottom <= innerHeight;
});
try {
  await page.goto(`http://127.0.0.1:${server.address().port}`);
  await page.waitForFunction(() => document.querySelector('.app-icon').naturalWidth > 0);
  await page.locator('#open-review-gallery').hover();
  await tooltip.waitFor({ state: 'visible' });
  assert.match(await tooltip.textContent(), /MP4 já produzidos/);
  assert(await fitsViewport());
  await tooltip.hover();
  await page.waitForTimeout(450);
  assert(await tooltip.isVisible(), 'The explanation must remain readable while hovered');
  await page.mouse.move(2, 2);
  await tooltip.waitFor({ state: 'hidden' });

  await openExamples(page);
  await page.locator('#example-youtube').click();
  await page.locator('#url').focus();
  assert(await tooltip.isHidden(), 'Programmatic focus after a mouse click must not open help over the next control');
  await page.keyboard.press('Tab');
  await page.locator('#url').focus();
  await tooltip.waitFor({ state: 'visible' });
  assert.match(await tooltip.textContent(), /Cola o link/);
  assert.match(await page.locator('#url').getAttribute('aria-describedby'), /ui-tooltip/);
  await page.keyboard.press('Escape');
  await tooltip.waitFor({ state: 'hidden' });
  assert.equal(await page.locator('#url').getAttribute('aria-describedby'), null);

  // Disabled controls still explain their purpose, without changing their state.
  await goToPage(page,'production-cut');
  await page.locator('#render-selection').evaluate(element => element.setAttribute('aria-describedby', 'existing-help'));
  await page.locator('#render-selection').hover();
  await tooltip.waitFor({ state: 'visible' });
  assert.match(await tooltip.textContent(), /Cria um MP4/);
  assert(await page.locator('#render-selection').isDisabled());
  await page.mouse.move(2, 2);
  await tooltip.waitFor({ state: 'hidden' });
  assert.equal(await page.locator('#render-selection').getAttribute('aria-describedby'), 'existing-help');

  await goToPage(page,'analysis');
  await page.locator('#export-json').hover();
  await tooltip.waitFor({ state: 'visible' });
  assert(await fitsViewport());
  const footerBox = await page.locator('#export-json').boundingBox();
  const tooltipBox = await tooltip.boundingBox();
  assert(tooltipBox.y + tooltipBox.height <= footerBox.y, 'Bottom-edge tooltips must flip above the control');

  await page.evaluate(() => document.querySelector('#review-gallery').showModal());
  await page.keyboard.press('Tab');
  await page.locator('#gallery-date').focus();
  await tooltip.waitFor({ state: 'visible' });
  assert.match(await tooltip.textContent(), /Escolhe o dia/);
  assert(await tooltip.evaluate(element => element.closest('dialog')?.id === 'review-gallery'));
  await page.keyboard.press('Escape');
  await tooltip.waitFor({ state: 'hidden' });
  assert(await page.locator('#review-gallery').evaluate(element => element.open), 'Escape dismisses the tooltip before the modal');
  await page.locator('#gallery-source').focus();
  await tooltip.waitFor({ state: 'visible' });
  assert.match(await tooltip.textContent(), /Mostra todos os clips/);
  await page.keyboard.press('Tab');
  await tooltip.waitFor({ state: 'visible' });
  assert.match(await tooltip.textContent(), /Esconde os clips/);

  for (const viewport of [{ width: 900, height: 600 }, { width: 640, height: 800 }]) {
    await page.setViewportSize(viewport);
    await page.locator('#gallery-close').hover();
    await tooltip.waitFor({ state: 'visible' });
    assert(await fitsViewport(), 'Modal tooltips must fit compact windows');
  }
  await page.setViewportSize({ width: 1280, height: 860 });
  await page.locator('#review-gallery').evaluate(element => element.close());
  await goToPage(page,'settings-duration');
  await page.locator('#clip-pre-roll').scrollIntoViewIfNeeded();
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  await page.keyboard.press('Tab');
  await page.locator('#clip-pre-roll').evaluate(element => element.focus({preventScroll:true}));
  await page.waitForFunction(() => document.querySelector('#clip-pre-roll').getAttribute('aria-describedby')?.split(/\s+/).includes('ui-tooltip'));
  await tooltip.waitFor({ state: 'visible' });
  assert.match(await tooltip.textContent(), /preparação/);
  await page.locator('#clip-pre-roll').evaluate(element => element.dispatchEvent(new Event('scroll')));
  await tooltip.waitFor({ state: 'hidden' });

  // New controls can opt into the same behavior; help is always rendered as text.
  await page.evaluate(() => {
    const control = document.createElement('button');
    control.id = 'dynamic-help';
    control.dataset.tooltip = '<img src=x onerror=window.injected=true>';
    control.textContent = 'Dynamic';
    document.querySelector('.app-context').append(control);
  });
  await page.locator('#dynamic-help').focus();
  await tooltip.waitFor({ state: 'visible' });
  assert.equal(await tooltip.locator('img').count(), 0);
  assert.equal(await page.evaluate(() => window.injected), undefined);
  await page.locator('#dynamic-help').evaluate(element => element.remove());
  await page.locator('#open-review-gallery').focus();
  await tooltip.waitFor({ state: 'visible' });
  await mkdir(path.join(root, 'artifacts'), { recursive: true });
  await page.screenshot({ path: path.join(root, 'artifacts/ui-tooltip.png') });
  assert.deepEqual(errors, []);
  console.log('Tooltips: hover, keyboard, disabled controls, modal layer, Escape, edge placement, scrolling and safe dynamic help passed.');
} finally {
  await browser.close();
  await new Promise(resolve => server.close(resolve));
}

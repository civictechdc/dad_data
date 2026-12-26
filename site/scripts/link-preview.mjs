/**
 * Draws public/link-preview.png, the picture that LinkedIn, Slack and others show beside a link.
 * The tiles carry no numbers or colors from the data, so the picture never goes out of date.
 *
 *   npm run preview:image      (needs Playwright, like the browser tests)
 */
import { createRequire } from 'node:module';

const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_MODULE_PATH ?? 'playwright');

// One string per row, two letters per tile. The same places as the map on the home page.
const ROWS = [
  'AK                  ME',
  '                  VTNH',
  'WAIDMTNDMNILWIMINYMARI',
  'ORNVWYSDIAINOHPANJCT  ',
  'CAUTCONEMOKYWVVAMDDE  ',
  '  AZNMKSARTNNCSCDC    ',
  '      OKLAMSALGA      ',
  'HI    TX        FL    ',
];
const tiles = ROWS.flatMap((row, r) =>
  Array.from({ length: 11 }, (_, c) => ({ abbr: row.slice(c * 2, c * 2 + 2).trim(), r: r + 1, c: c + 1 })).filter((t) => t.abbr),
);
if (tiles.length !== 51) throw new Error(`Expected 50 states and D.C., got ${tiles.length}`);

const html = `<!doctype html><meta charset="utf-8">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@500&family=Inter:wght@400;600&family=Source+Serif+4:opsz,wght@8..60,600&display=block">
<style>
  * { box-sizing: border-box; margin: 0; }
  body { width: 1200px; height: 627px; background: #f6f4ee; color: #16181d; font-family: Inter, sans-serif;
         display: grid; grid-template-columns: 560px 1fr; gap: 44px; padding: 60px 56px; align-items: stretch; }
  .words { display: flex; flex-direction: column; }
  .name { display: flex; align-items: center; gap: 14px; font-size: 26px; font-weight: 600; }
  h1 { font: 600 70px/1.04 'Source Serif 4', serif; letter-spacing: -0.012em; margin: auto 0 24px; }
  p { font-size: 28px; line-height: 1.36; color: #3a3d45; }
  .address { font: 500 24px 'IBM Plex Mono', monospace; color: #9a3412; margin-top: auto; }
  .map { display: grid; grid-template-columns: repeat(11, 40px); grid-auto-rows: 40px; gap: 5px; align-content: center; justify-content: end; }
  .map span { background: #16181d; color: #f6f4ee; font: 500 15px/40px 'IBM Plex Mono', monospace; text-align: center; border-radius: 4px; }
</style>
<div class="words">
  <div class="name">
    <svg width="38" height="38" viewBox="4 4 24 24"><rect x="4" y="16" width="6" height="12" rx="1" fill="#16181d"/><rect x="13" y="10" width="6" height="18" rx="1" fill="#1d4ed8"/><rect x="22" y="4" width="6" height="24" rx="1" fill="#c2410c"/></svg>
    Data and Democracy
  </div>
  <h1>What happened in your local elections?</h1>
  <p>Not who won, but how the election was run. Look up your state or county.</p>
  <div class="address">vote.civictechdc.org</div>
</div>
<div class="map">${tiles.map((t) => `<span style="grid-row:${t.r};grid-column:${t.c}">${t.abbr}</span>`).join('')}</div>`;

const browser = await chromium.launch();
const page = await browser.newPage({ viewport: { width: 1200, height: 627 } });
await page.setContent(html, { waitUntil: 'networkidle' });
await page.evaluate(() => document.fonts.ready);
await page.screenshot({ path: new URL('../public/link-preview.png', import.meta.url).pathname });
await browser.close();

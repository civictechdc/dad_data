/**
 * Builds the site as plain files, so any web host can serve it without a server of ours.
 *
 *   1. Works out the answer for every page and saves it as JSON.
 *   2. Saves the tables behind those answers, so the browser can work out the rest.
 *   3. Bundles the site and writes one HTML file for each page, so links straight to a page work.
 *
 * Run with `npm run build:static`. The result is in dist/site.
 */
import { createHash } from 'node:crypto';
import fs from 'node:fs/promises';
import path from 'node:path';
import { gzipSync } from 'node:zlib';
import { build } from 'vite';
import { handleApi } from '../server/api-routes.js';
import { SHOW_LIVE_WAIT_TIMES, TOPICS } from '../server/topics.js';
import { SITE_PAGES } from '../site-pages.js';
import type { HomeSummaryResponse, StateDetailResponse, DataLibraryResponse, DistrictSummary, TopicDetailResponse } from '../server/types.js';
import { townPath } from '../places.js';
import { loadChanges } from '../server/changed-numbers.js';
import { loadMoreAnswers } from '../server/compared.js';
import { loadComments } from '../server/office-comments.js';
import { loadUnusual } from '../server/unusual-numbers.js';
import { getDdkCatalog, loadedTables } from '../server/ddk-client.js';
import type { SearchIndex } from '../server/search.js';
import { catalogFile, fits, savedAnswer, tableFile, type SavedTable } from './files.js';
import { hasPageText, pageText } from './page-text.js';
import { placeNotes, type PlaceNotes } from './place-notes.js';
import { packYears, pastYearsFile } from './past-years.js';

const OUT = path.resolve('dist/site');
const SITE_NAME = 'Data and Democracy';
const SITE_URL = (process.env.SITE_URL ?? '').replace(/\/+$/, '');

async function write(file: string, body: string | Buffer): Promise<void> {
  const target = path.join(OUT, file);
  await fs.mkdir(path.dirname(target), { recursive: true });
  await fs.writeFile(target, body);
}

/** Asks the site's own code for an answer and saves it under the name the browser will look for. */
async function save<T>(address: string): Promise<T> {
  const url = new URL(address, 'http://localhost');
  const [result, saved] = [await handleApi(url.pathname, url.searchParams), savedAnswer(url.pathname, url.searchParams)];
  if (!result || !('json' in result)) throw new Error(`No answer for ${address}`);
  if (!saved || Object.keys(saved.mustMatch).length > 0) throw new Error(`The browser would not look for ${address}`);
  await write(saved.file, JSON.stringify(result.json));
  return result.json as T;
}

/**
 * Saves the answers for a place's other elections, one file for each place. The year its page opens with has its own
 * file already: the latest for most, an earlier one for a few towns. Years without an answer are left out.
 * It goes year by year, because places of one state and year share most of the work.
 */
async function savePastYears(places: ReadonlyMap<string, number>, years: readonly number[]): Promise<void> {
  const files = new Map<string, Map<number, Record<string, unknown>>>();
  for (const year of years) {
    for (const [address, openingYear] of places) {
      if (year === openingYear) continue;
      const url = new URL(`${address}?year=${year}`, 'http://localhost');
      const saved = savedAnswer(url.pathname, url.searchParams);
      const file = saved && pastYearsFile(saved);
      if (!file) throw new Error(`The browser would not look for past years of ${address}`);
      const result = await handleApi(url.pathname, url.searchParams);
      if (!result || !('json' in result) || !fits(result.json, saved.mustMatch)) continue;
      files.set(file, (files.get(file) ?? new Map()).set(year, result.json));
    }
  }
  for (const [file, answers] of files) await write(file, gzipSync(JSON.stringify(packYears(answers))));
}

interface Page {
  path: string;
  title: string;
  description?: string;
  notes?: string;
  /** The address of the answer that the page opens with. */
  opensWith?: string;
}

const escapeHtml = (s: string) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

/** The picture that LinkedIn, Slack and others show beside a link. `npm run preview:image` draws it again. */
const PREVIEW = { file: 'link-preview.png', width: 1200, height: 627, alt: 'Data and Democracy: what happened in your local elections? A map of the United States with one tile for each state.' };

/** Tags that need the site's full address, so only a build for a known address has them. */
function addressTags(address: string): string {
  const image = `${SITE_URL}/${PREVIEW.file}`;
  return [
    `<link rel="canonical" href="${address}" />`,
    `<meta property="og:url" content="${address}" />`,
    `<meta property="og:image" content="${image}" />`,
    `<meta property="og:image:type" content="image/png" />`,
    `<meta property="og:image:width" content="${PREVIEW.width}" />`,
    `<meta property="og:image:height" content="${PREVIEW.height}" />`,
    `<meta property="og:image:alt" content="${escapeHtml(PREVIEW.alt)}" />`,
    `<meta name="twitter:card" content="summary_large_image" />`,
  ].join('\n    ');
}

/** Fills in the page's own title, description and address, for search engines and link previews. */
function pageHtml(shell: string, page: Page, address: string): string {
  let html = SITE_URL ? shell.replace('</head>', () => `  ${addressTags(address)}\n  </head>`) : shell;
  if (page.title) {
    html = html
      .replace(/<title>[^<]*<\/title>/, () => `<title>${escapeHtml(`${page.title} · ${SITE_NAME}`)}</title>`)
      .replace(/(property="og:title"\s+content=")[^"]*/, (_, start) => start + escapeHtml(page.title));
  }
  if (page.description) {
    const text = escapeHtml(page.description);
    html = html
      .replace(/(name="description"\s+content=")[^"]*/, (_, start) => start + text)
      .replace(/(property="og:description"\s+content=")[^"]*/, (_, start) => start + text);
  }
  if (page.notes) html = html.replace('</main>', () => page.notes + '</main>');
  return html;
}

/** The pages of `SITE_PAGES` that open with one answer. */
const OPENS_WITH: Record<string, string | undefined> = {
  '/topics': '/api/ddk/summary',
  '/findings': '/api/findings',
  '/places': '/api/places/states',
  '/data': '/api/data',
  '/how-we-know': '/api/method',
};

function answerFile(address: string): string {
  const { pathname, searchParams } = new URL(address, 'http://localhost');
  const saved = savedAnswer(pathname, searchParams);
  if (!saved) throw new Error(`Preload route "${address}" has no saved static answer`);
  return saved.file;
}

/** What index.html says first to readers without scripts. Each page has its own text there instead. */
const PLAIN_TITLE = `<h1>${SITE_NAME}</h1>`;

/** Adds what the page says, for readers that don't run scripts: all of it, or its title and summary. */
async function withText(html: string, page: Page): Promise<string> {
  if (!html.includes(PLAIN_TITLE)) throw new Error('index.html has no title for readers without scripts');
  const file = page.opensWith && answerFile(page.opensWith);
  const text = hasPageText(page.path)
    ? pageText(page.path, file && JSON.parse(await fs.readFile(path.join(OUT, file), 'utf-8')))
    : `<h1>${escapeHtml(page.title)}</h1>${page.description ? `\n<p>${escapeHtml(page.description)}</p>` : ''}`;
  const numbers = file ? `\n<p><a href="${escapeHtml(file)}">The numbers on this page as a data file (JSON)</a></p>` : '';
  return html.replace(PLAIN_TITLE, () => text + numbers);
}

/** A larger answer would hold up the script on a slow connection. */
const MAX_EARLY_BYTES = 500_000;

/** Lets the browser fetch the page's own answer beside the script, instead of only once the script asks for it. */
async function fetchEarly(html: string, { opensWith }: Page): Promise<string> {
  if (!opensWith) return html;
  const file = answerFile(opensWith);
  if ((await fs.stat(path.join(OUT, file))).size > MAX_EARLY_BYTES) return html;
  return html.replace(
    '</head>',
    () => `  <link rel="preload" as="fetch" href="${escapeHtml(file)}" crossorigin fetchpriority="low" />\n  </head>`,
  );
}

async function saveAnswers(): Promise<Page[]> {
  const pages: Page[] = [];
  const home = await save<HomeSummaryResponse>('/api/ddk/summary');
  await save('/api/findings');
  await save('/api/method');
  await save('/api/post-release-reviews.json');
  const postReleaseCsv = await handleApi('/api/post-release-reviews.csv', new URLSearchParams());
  if (postReleaseCsv && 'csv' in postReleaseCsv) {
    await write('/api/post-release-reviews.csv', postReleaseCsv.csv);
    await write('/data/post_release_reviews.csv', postReleaseCsv.csv);
  }
  await save('/api/wait-times');
  await save('/api/background/president');
  pages.push(
    { path: '/', title: '', opensWith: '/api/ddk/summary' },
    ...SITE_PAGES.map(({ path, title, description }) => ({ path, title, ...(description && { description }), opensWith: OPENS_WITH[path] })),
    { path: '/search', title: 'Search' },
  );

  for (const f of home.findings) {
    await save(`/api/findings/${f.id}`);
    pages.push({ path: `/findings/${f.id}`, title: f.title, description: f.plainSentence, opensWith: `/api/findings/${f.id}` });
  }
  for (const t of home.topics) {
    await save(`/api/findings?topic=${t.slug}`);
    const detail = await save<Pick<TopicDetailResponse, 'plainIntro' | 'notListed'>>(`/api/topics/${t.slug}`);
    pages.push({ path: `/topics/${t.slug}`, title: t.title, description: detail.plainIntro, opensWith: `/api/topics/${t.slug}` });
    // Looked into, but the checks disagree. The topic links to it, so it needs a page too.
    for (const f of detail.notListed) {
      await save(`/api/findings/${f.id}`);
      pages.push({ path: `/findings/${f.id}`, title: f.title, description: f.plainSentence, opensWith: `/api/findings/${f.id}` });
    }
  }
  for (const q of home.questions) {
    await save(`/api/questions/${q.slug}`);
    const lead = TOPICS.find((t) => t.leadQuestion === q.slug);
    pages.push({
      path: `/questions/${q.slug}`,
      title: q.title,
      description: q.shortDesc,
      opensWith: lead ? `/api/topics/${lead.slug}` : `/api/questions/${q.slug}`,
    });
  }

  const library = await save<DataLibraryResponse>('/api/data');
  for (const t of library.tables) {
    await save(`/api/data/${t.alias}`);
    pages.push({ path: `/data/${t.alias}`, title: t.name, description: t.description.slice(0, 200), opensWith: `/api/data/${t.alias}` });
  }

  // Every year and measure of the national map, and the first view of each measure in Explore.
  const map = await save<{ availableYears: number[]; measureOptions: Array<{ key: string }>; states: Array<{ stateAbbr: string }> }>(
    '/api/places/states',
  );
  for (const year of map.availableYears) {
    // Lists and charts for older elections are put together in the browser, from the tables read here.
    await loadChanges(year);
    await loadUnusual(year);
    await loadMoreAnswers(year);
    await loadComments(year);
    await save(`/api/places/states?year=${year}`);
    for (const m of map.measureOptions) await save(`/api/places/states?year=${year}&measure=${m.key}`);
  }
  const explore = await save<{ measureOptions: Array<{ key: string; levelSupport?: 'both' | 'state' }> }>('/api/explore');
  await save('/api/explore?level=town');
  const uniqueMeasures = new Map<string, { key: string; levelSupport?: 'both' | 'state' }>();
  for (const m of [...(map.measureOptions as Array<{ key: string; levelSupport?: 'both' | 'state' }>), ...explore.measureOptions]) {
    uniqueMeasures.set(m.key, m);
  }
  for (const m of uniqueMeasures.values()) {
    await save(`/api/places/states?measure=${m.key}`);
    await save(`/api/explore?measure=${m.key}`);
    await save(`/api/explore?measure=${m.key}&level=state`);
    await save(`/api/explore?measure=${m.key}&level=town`);
  }

  const results = await save<{ years: number[]; states: Array<{ abbr: string }> }>('/api/background/president');
  for (const { abbr } of results.states) {
    await save(`/api/background/president?state=${abbr}`);
    for (const year of results.years) await save(`/api/background/president?state=${abbr}&year=${year}`);
  }
  for (const year of results.years) await save(`/api/background/president?year=${year}`);

  const { districts } = await save<{ districts: DistrictSummary[] }>('/api/places/districts');
  const districtPages = new Map<string, number>();
  for (const d of districts) {
    const place = `${d.stateAbbr.toLowerCase()}/${d.code}`;
    const address = `/api/places/district/${place}`;
    districtPages.set(address, (await save<{ year: number }>(address)).year);
    pages.push({ path: `/places/${place.replace('/', '/districts/')}`, title: d.name, opensWith: address });
  }
  await savePastYears(districtPages, map.availableYears);
  // One small file for each first three digits, so looking up a ZIP code downloads only its neighbors.
  for (let n = 0; n < 1000; n++) await save(`/api/places/zips/${String(n).padStart(3, '0')}`);

  // The map shows the 50 states and D.C. Search also finds places in the territories, so they need pages too.
  const index = await save<SearchIndex>('/api/search-index');
  const allStates = [...new Set([...map.states.map((s) => s.stateAbbr), ...index.counties.map((c) => c.stateAbbr), ...(index.vcus ?? []).map((v) => v.stateAbbr)])];
  for (const stateAbbr of allStates) {
    const abbr = stateAbbr.toLowerCase();
    const opensWith = new Map<string, number>();
    const savePlace = async <T extends { year: number }>(address: string): Promise<T> => {
      const answer = await save<T>(address);
      opensWith.set(address, answer.year);
      return answer;
    };
    const state = await savePlace<StateDetailResponse>(`/api/places/state/${abbr}`);
    await save(`/api/places/state/${abbr}/vcus`);
    pages.push({ path: `/places/${abbr}`, title: state.stateName, description: state.summarySentence, opensWith: `/api/places/state/${abbr}` });
    for (const c of state.countyGrid) {
      const county = await savePlace<PlaceNotes & { summarySentence: string }>(`/api/places/county/${c.fips}`);
      pages.push({ path: `/places/${abbr}/${c.fips}`, title: `${c.countyName}, ${stateAbbr}`, description: county.summarySentence, notes: placeNotes(county), opensWith: `/api/places/county/${c.fips}` });
    }
    for (const t of (index.vcus ?? []).filter((v) => v.stateAbbr === stateAbbr)) {
      const address = `/api/places/town/${encodeURIComponent(t.geoId)}`;
      const town = await savePlace<PlaceNotes & { summarySentence: string }>(address);
      pages.push({ path: townPath(t.stateAbbr, t.geoId), title: `${t.name}, ${t.stateAbbr}`, description: town.summarySentence, notes: placeNotes(town), opensWith: address });
    }
    await savePastYears(opensWith, map.availableYears);
  }
  return pages;
}

async function saveTables(buildId: string): Promise<void> {
  for (const { key, rows, columns } of loadedTables()) {
    const names = rows.length > 0 ? Object.keys(rows[0] ?? {}) : columns;
    const table: SavedTable = { rowCount: rows.length, columns: Object.fromEntries(names.map((c) => [c, rows.map((r) => r[c] ?? null)])) };
    await write(tableFile(buildId, key), JSON.stringify(table));
  }
  // Pages about single tables are already saved, so the browser needs no column descriptions or download links.
  const { tableMap: _, ...catalog } = await getDdkCatalog();
  await write(
    catalogFile(buildId),
    JSON.stringify({
      ...catalog,
      datasets: catalog.datasets.map((d) => ({ ...d, columnDetails: [], files: [], fileCount: d.files.length })),
    }),
  );
}

async function savePages(pages: Page[]): Promise<void> {
  const shell = await fs.readFile(path.join(OUT, 'index.html'), 'utf-8');
  const parents = new Set(pages.map((p) => p.path.slice(0, p.path.lastIndexOf('/'))));
  // A page with its own folder is served with a slash at the end, so that is its address.
  const addressOf = (p: Page) => `${SITE_URL}${p.path === '/' || !parents.has(p.path) ? p.path : `${p.path}/`}`;
  for (const page of pages) {
    // A page with others under it needs its own folder. The rest are single files.
    const file = page.path === '/' ? '/index.html' : parents.has(page.path) ? `${page.path}/index.html` : `${page.path}.html`;
    await write(file, await withText(await fetchEarly(pageHtml(shell, page, addressOf(page)), page), page));
  }
  // The host sends this for any other address. The site then finds the page, or says there isn't one.
  await write('/404.html', shell);
  await write('/.nojekyll', '');
  // The rest of public/ isn't for visitors, so only these are copied.
  for (const icon of ['favicon.svg', 'favicon.ico', 'apple-touch-icon.png', PREVIEW.file]) await write(`/${icon}`, await fs.readFile(path.join('public', icon)));
  if (SITE_URL) {
    await write('/CNAME', `${new URL(SITE_URL).host}\n`);
    await write('/robots.txt', `User-agent: *\nAllow: /\nSitemap: ${SITE_URL}/sitemap.xml\n`);
    const urls = pages
      .filter((p) => p.path !== '/search' && (SHOW_LIVE_WAIT_TIMES || p.path !== '/wait-times'))
      .map((p) => `<url><loc>${addressOf(p)}</loc></url>`);
    await write('/sitemap.xml', `<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n${urls.join('\n')}\n</urlset>\n`);
  }
}

/**
 * A browser may hold a page from the last build for a few minutes, and that page asks for the last
 * build's scripts. This keeps them in place for one more build.
 */
async function keepLastScripts(current: string[]): Promise<void> {
  if (!SITE_URL) return;
  try {
    const last = (await (await fetch(`${SITE_URL}/version.json`)).json()) as { assets?: string[] };
    for (const name of last.assets ?? []) {
      if (current.includes(name) || !/^[\w.-]+$/.test(name)) continue;
      const res = await fetch(`${SITE_URL}/assets/${name}`);
      if (res.ok) await write(`/assets/${name}`, Buffer.from(await res.arrayBuffer()));
    }
  } catch {
    console.log('No earlier build to keep scripts from');
  }
}

const started = Date.now();
const { catalogVersion, activeReleaseId } = await getDdkCatalog();
const source = process.env.SOURCE_COMMIT ?? null;
// Tables from different builds must never mix, so each build's tables have their own folder.
const buildId = createHash('sha256').update(`${activeReleaseId} ${source ?? started}`).digest('hex').slice(0, 12);
await build({
  mode: 'static',
  logLevel: 'warn',
  publicDir: false,
  define: { __BUILD_ID__: JSON.stringify(buildId) },
  build: { outDir: OUT, emptyOutDir: true },
});
const assets = await fs.readdir(path.join(OUT, 'assets'));
await keepLastScripts(assets);
const pages = await saveAnswers();
await saveTables(buildId);
await savePages(pages);
await write(
  '/version.json',
  JSON.stringify({ release: activeReleaseId, catalogVersion, source, builtUtc: new Date().toISOString(), assets }),
);
console.log(`Saved ${pages.length} pages to ${OUT} in ${Math.round((Date.now() - started) / 1000)} seconds`);

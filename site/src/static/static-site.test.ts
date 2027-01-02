/**
 * Checks the built files in dist/site: that each address finds the right saved answer, and that every
 * page and answer the site links to is there.
 * Run `npm run build:static` first.
 */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import vm from 'node:vm';
import { townPath } from '../places.js';
import { TOPICS } from '../server/topics.js';
import type { CountyDetailResponse } from '../server/types.js';
import { EXPLORE_LEVELS } from '../server/explore-sheet.js';
import { createExploreFiles, EXPLORE_INDEX_FILE, sheetFile, type ExploreIndex } from './explore-files.js';
import { fits, savedAnswer } from './files.js';
import { answerFrom, pastYearsFile, readPastYears } from './past-years.js';

const SITE = path.resolve('dist/site');
const read = (file: string) => JSON.parse(fs.readFileSync(path.join(SITE, file), 'utf-8'));
const file = (address: string) => {
  const url = new URL(address, 'http://localhost');
  return savedAnswer(url.pathname, url.searchParams);
};

test('Addresses that mean the same thing share one saved answer', () => {
  const plain = file('/api/explore?measure=purge_rate')!.file;
  assert.equal(file('/api/explore?measure=purge_rate&level=county&sortBy=value&sortDir=desc&page=1&pageSize=50')!.file, plain);
  assert.equal(file('/api/places/county/1001')!.file, file('/api/places/county/01001')!.file);
  assert.equal(file('/api/places/state/TX')!.file, file('/api/places/state/tx')!.file);
  assert.equal(file('/api/background/president?state=tx&year=2020')!.file, file('/api/background/president?year=2020&state=TX')!.file);
  assert.equal(file('/api/explore?measure=mail_rejection_rate&level=town')!.file, '/api/explore~level=town~measure=mail_rejection_rate.json');
  assert.equal(file('/api/places/state/MA/vcus')!.file, '/api/places/state/ma/vcus.json');
  assert.equal(file('/api/vcu?state=MA'), null);
});

test('An answer for another year or measure is never shown in place of the one asked for', () => {
  const asked = file('/api/places/county/48157?year=2016')!;
  assert.equal(fits(read(asked.file), asked.mustMatch), false);
  const latest = file(`/api/places/county/48157?year=${read(asked.file).year}`)!;
  assert.equal(fits(read(latest.file), latest.mustMatch), true);
  assert.equal(file('/api/explore?measure=purge_rate&state=TX'), null);
  assert.equal(file('/api/explore?measure=purge_rate&page=2'), null);
  assert.equal(file('/api/explore?measure=purge_rate&year=2020'), null);
});

test('Every earlier election a place page offers opens from a saved file', async () => {
  const index = read('/api/search-index.json');
  const places = [
    ...[...new Set<string>(index.counties.map((c: any) => c.stateAbbr.toLowerCase()))].map((abbr) => `state/${abbr}`),
    ...index.counties.map((c: any) => `county/${c.fips}`),
    ...index.vcus.map((t: any) => `town/${t.geoId}`),
    ...index.districts.map((d: any) => `district/${d.stateAbbr.toLowerCase()}/${d.code}`),
  ];
  let checked = 0;
  for (const place of places) {
    const latest = read(file(`/api/places/${place}`)!.file);
    const earlier = (latest.availableYears as number[]).filter((year) => year !== latest.year);
    if (earlier.length === 0) continue;
    const packed = fs.readFileSync(path.join(SITE, pastYearsFile(file(`/api/places/${place}?year=${earlier[0]}`)!)!));
    const past = await readPastYears(new Uint8Array(packed));
    for (const year of earlier) {
      const answer = answerFrom(past, { year: String(year) });
      assert.equal(answer?.year, year, `${place} has no saved answer for ${year}`);
      checked++;
    }
  }
  assert.ok(checked > 40_000, `only ${checked} past years checked`);
});

test('"Chart and compare" answers a choice of state, year or measure from saved files', async () => {
  const asked: string[] = [];
  const explore = createExploreFiles((async (input) => {
    asked.push(String(input));
    return new Response(fs.readFileSync(path.join(SITE, String(input))));
  }) as typeof fetch);
  const { years } = read(EXPLORE_INDEX_FILE) as ExploreIndex;
  for (const level of EXPLORE_LEVELS) {
    for (const [measureKey, list] of Object.entries(years[level])) {
      for (const year of list) assert.ok(fs.existsSync(path.join(SITE, sheetFile({ measureKey, level, year }))), `${level} ${measureKey} ${year}`);
    }
  }
  // What the page opens with is saved apart, and is the same answer.
  const opensWith = read(file('/api/explore?measure=purge_rate')!.file);
  assert.deepEqual(JSON.parse(JSON.stringify(await explore.answer(new URLSearchParams('measure=purge_rate')))), opensWith);
  const georgia = await explore.answer(new URLSearchParams('measure=purge_rate&state=GA&year=2020'));
  assert.equal(georgia?.year, 2020);
  assert.equal(georgia.totalMatched, 159);
  assert.ok(georgia.rows.every((r) => r.stateAbbr === 'GA'));
  const table = await explore.csv(new URLSearchParams('measure=purge_rate&state=GA&compareWith=turnout_rate'));
  assert.equal(table?.csv.trim().split('\n').length, 160);
  assert.ok(!asked.some((f) => f.startsWith('/engine/')));
  // A phone downloads one of these for each choice.
  const largest = Math.max(...asked.map((f) => fs.statSync(path.join(SITE, f)).size));
  assert.ok(largest < 300_000, `${largest} bytes`);
});

test('Saved county answers keep the 2026 list, its scope and the reason for missing survey answers', () => {
  const county = (fips: string): CountyDetailResponse => read(`/api/places/county/${fips}.json`);
  const fairfax = county('51059');
  assert.equal(fairfax.registryPollingSiteCount, 230);
  assert.equal(fairfax.localContext.find((f) => f.label.includes('wheelchair-accessible'))?.value, '99.6%');
  const milwaukee = county('55079');
  const sites = milwaukee.localContext.find((f) => f.label === 'Polling places in official 2026 list');
  assert.equal(sites?.value, '187');
  assert.match(sites.detail, /city of Milwaukee.*saved.*Dec(?:ember)? 24, 2026/i);
  assert.ok(milwaukee.unknowns?.some((s) => /only the city of Milwaukee/.test(s)));
  assert.doesNotMatch(county('25025').unknowns!.join(' '), /registry feeds|2026 list/i);
  for (const [fips, excluded] of [['09120', true], ['17031', false]] as const) {
    const place = county(fips);
    assert.match(place.unknowns!.join(' '), excluded ? /left out because we found them wrong/ : /but some left questions blank/);
    assert.ok(place.measures.length > 0);
    for (const measure of place.measures) assert.equal(measure.partialAnswersExcluded, excluded);
  }
  assert.match(read('/api/topics/equal-access.json').about.limitations.join(' '), /Virginia.*2026.*133/);
  assert.match(read('/api/topics/polling-places.json').about.sources.join(' '), /Official 2026 lists.*414/);
});

test('Every place, topic, finding and table has a page and an answer', () => {
  const home = read('/api/ddk/summary.json');
  const has = (f: string) => assert.ok(fs.existsSync(path.join(SITE, f)), `${f} is missing`);
  for (const f of home.findings) [`/findings/${f.id}.html`, `/api/findings/${f.id}.json`].forEach(has);
  for (const t of home.topics) {
    [`/topics/${t.slug}.html`, `/api/topics/${t.slug}.json`].forEach(has);
    for (const f of read(`/api/topics/${t.slug}.json`).notListed) [`/findings/${f.id}.html`, `/api/findings/${f.id}.json`].forEach(has);
  }
  for (const t of read('/api/data.json').tables) [`/data/${t.alias}.html`, `/api/data/${t.alias}.json`].forEach(has);
  const states = read('/api/places/states.json').states;
  assert.equal(states.length, 51);
  // Search reaches the territories too, which the map leaves out.
  for (const c of read('/api/search-index.json').counties) {
    [`/places/${c.stateAbbr.toLowerCase()}/${c.fips}.html`, `/places/${c.stateAbbr.toLowerCase()}/index.html`, `/api/places/county/${c.fips}.json`].forEach(has);
  }
  for (const t of read('/api/search-index.json').vcus) {
    [`${townPath(t.stateAbbr, t.geoId)}.html`, file(`/api/places/town/${t.geoId}`)!.file].forEach(has);
  }
  let counties = 0;
  for (const s of states) {
    const abbr = s.stateAbbr.toLowerCase();
    [`/places/${abbr}/index.html`, `/api/places/state/${abbr}.json`, `/api/places/state/${abbr}/vcus.json`].forEach(has);
    for (const c of read(`/api/places/state/${abbr}.json`).countyGrid) {
      counties++;
      [`/places/${abbr}/${c.fips}.html`, `/api/places/county/${c.fips}.json`].forEach(has);
    }
  }
  assert.equal(counties, home.jurisdictionCount);
  has('/api/explore~level=town.json');
  has('/api/explore~level=town~measure=mail_rejection_rate.json');
  const idx = read('/api/search-index.json');
  assert.ok(Array.isArray(idx.vcus) && idx.vcus.length > 3000, 'search index must include > 3,000 VCUs');
  assert.ok(idx.vcus.some((v: any) => v.stateAbbr === 'MA' && /Boston/i.test(v.name)), 'search index must include Boston');
  assert.ok(Array.isArray(idx.districts) && idx.districts.length >= 435, 'search index must include >= 435 congressional districts');
  for (const d of idx.districts) {
    [`${d.path}.html`, `/api/places/district/${d.stateAbbr.toLowerCase()}/${d.code}.json`].forEach(has);
  }
  assert.ok(Array.isArray(idx.topics) && idx.topics.length === 9, 'search index must include all 9 topics');
  const headings = new Set(idx.answers.map((a: any) => `${a.to} ${a.title}`));
  for (const t of idx.topics) {
    for (const p of read(`/api/topics/${t.slug}.json`).panels) assert.ok(headings.has(`${t.path}#panel-${p.id}-heading ${p.heading}`), `search must know "${p.heading}"`);
  }
  for (const t of idx.topics) {
    [`${t.path}.html`, `/api/topics/${t.slug}.json`].forEach(has);
  }

  const middlesex = read('/api/places/county/25017.json');
  assert.equal(middlesex.isStatisticalCountyRollup, true);
  assert.ok(middlesex.peerCount < 50, `expected Middlesex peerCount < 50, got ${middlesex.peerCount}`);

  const milwaukee = read('/api/places/county/55079.json');
  assert.ok(milwaukee.constituentVcus?.some((v: any) => v.canonicalGeoId === 'WI_53000'));

  const vt = read('/api/places/state/vt.json');
  assert.ok(vt.measures.find((m: any) => m.key === 'purge_rate')?.value, 'VT state JSON must carry its removal rate');

  const nd = read('/api/places/state/nd.json');
  assert.equal(nd.kpis.shown.registered, 'Does not apply', 'ND state JSON must mark registered voters Does not apply');
  const cass = read('/api/places/county/38017.json');
  assert.equal(cass.shown.registered, 'Does not apply', 'ND county 38017 JSON must mark registered voters Does not apply');

  const medsl = read('/api/data/medsl-countypres-clean.json');
  assert.equal(medsl.tableCorrections?.count, 918, 'medsl-countypres-clean must expose 918 site_overlay corrections');
  assert.equal(medsl.tableCorrections?.scope, 'site_overlay');

  const lawsMaster = read('/api/data/law-in-force-master-panel.json');
  assert.equal(lawsMaster.tableCorrections?.count, 49, 'law-in-force-master-panel must expose 49 build_applied corrections');
  assert.equal(lawsMaster.tableCorrections?.scope, 'build_applied');

  const rawLaws = read('/api/data/law-in-force-elections.json');
  assert.equal(rawLaws.tableCorrections?.count, 29, 'law-in-force-elections must expose 29 applied_downstream warnings');
  assert.equal(rawLaws.tableCorrections?.scope, 'applied_downstream');
  assert.deepEqual(rawLaws.tableCorrections?.appliedInAliases, ['law-in-force-master-panel']);

  const method = read('/api/method.json');
  assert.ok(Array.isArray(method.tableCorrections), 'method.json must include tableCorrections summary array');
  assert.equal(method.tableCorrections.length, 8, 'method.json tableCorrections must cover 8 effective tables without double-counting');
  assert.equal(
    method.tableCorrections.reduce((sum: number, t: { count: number }) => sum + t.count, 0),
    1231,
    'method.json tableCorrections must total 1,231 entries',
  );
  has('/404.html');
  has('/.nojekyll');
});

test('A page asks for its own answer early, unless that is a large one', () => {
  const preloadTag = (page: string) =>
    /<link\b[^>]*\brel="preload"[^>]*\bas="fetch"[^>]*>/.exec(fs.readFileSync(path.join(SITE, page), 'utf-8'))?.[0];
  const early = (page: string) => {
    const tag = preloadTag(page);
    if (!tag) return undefined;
    const match = /^<link rel="preload" as="fetch" href="([^"]+)" crossorigin fetchpriority="low" \/>$/.exec(tag);
    assert.ok(match, `${page} preload tag must include crossorigin and fetchpriority="low": ${tag}`);
    return match[1];
  };
  const expected = (answer: string) => (fs.statSync(path.join(SITE, answer)).size > 500_000 ? undefined : answer);
  const home = read('/api/ddk/summary.json');
  const county = read('/api/search-index.json').counties[0];
  const place = `/places/${county.stateAbbr.toLowerCase()}`;
  const stateAnswer = `/api${place.replace('places', 'places/state')}.json`;
  const countyAnswer = `/api/places/county/${county.fips}.json`;
  assert.equal(early('/index.html'), expected('/api/ddk/summary.json'));
  assert.equal(early(`${place}/index.html`), expected(stateAnswer));
  assert.equal(early(`${place}/${county.fips}.html`), expected(countyAnswer));
  assert.ok(fs.statSync(path.join(SITE, '/api/method.json')).size > 500_000, '/api/method.json should exceed 500 KB');
  assert.equal(early('/how-we-know.html'), undefined);
  for (const t of home.topics) {
    assert.equal(early(`/topics/${t.slug}.html`), expected(`/api/topics/${t.slug}.json`), t.slug);
  }
  assert.notEqual(early('/questions/mail.html'), '/api/questions/mail.json');
  assert.equal(early('/questions/uocava.html'), expected('/api/questions/uocava.json'));
  for (const q of home.questions) {
    const lead = TOPICS.find((t) => t.leadQuestion === q.slug);
    const answer = lead ? `/api/topics/${lead.slug}.json` : `/api/questions/${q.slug}.json`;
    assert.equal(early(`/questions/${q.slug}.html`), expected(answer), q.slug);
  }
});

test('A shared link shows the page it leads to, with a picture', { skip: !process.env.SITE_URL && 'needs a build with SITE_URL' }, () => {
  const base = process.env.SITE_URL!.replace(/\/+$/, '');
  const picture = fs.readFileSync(path.join(SITE, 'link-preview.png'));
  assert.deepEqual([picture.readUInt32BE(16), picture.readUInt32BE(20)], [1200, 627], 'the picture must be as large as its tags say');
  const home = read('/api/ddk/summary.json');
  const finding = home.findings[0];
  for (const [html, address] of [
    ['index.html', '/'],
    [`findings/${finding.id}.html`, `/findings/${finding.id}`],
    ['places/tx/index.html', '/places/tx/'],
  ] as const) {
    const text = fs.readFileSync(path.join(SITE, html), 'utf-8');
    const tag = (name: string) => text.match(new RegExp(`property="${name}"\\s+content="([^"]*)"`))?.[1];
    assert.equal(tag('og:url'), `${base}${address}`);
    assert.equal(tag('og:image'), `${base}/link-preview.png`);
    assert.ok(tag('og:title') && tag('og:description'), `${html} needs a title and a description`);
    assert.ok(text.includes(`<link rel="canonical" href="${base}${address}" />`));
  }
});

test('static HTML and saved place answers carry the same reviewed figures and explanations', async () => {
  for (const [address, html, field, number, explanation] of [
    ['county/30047', 'mt/30047.html', 'unusual', '46,105', 'The office reported 46,105 notices'],
    ['town/5002321925', 'vt/towns/5002321925.html', 'unusual', '340', 'The town sent 438 notices'],
    ['state/nc', 'nc/index.html', 'unusualTotal', '649', 'The counties whose numbers we can use reported 649 poll workers'],
    ['state/mt', 'mt/index.html', 'unusual', '46,105', 'The office reported 46,105 notices'],
  ] as const) {
    const answer = read(file(`/api/places/${address}`)!.file);
    const page = fs.readFileSync(path.join(SITE, 'places', html), 'utf8');
    assert.match(page, /<noscript>[\s\S]*Unusual, not proven wrong[\s\S]*<\/noscript>/);
    for (const text of [page, JSON.stringify(answer[field])]) {
      assert.ok(text.includes(number), address);
      assert.equal(text.split(explanation).length, 2, address);
    }
  }
  const lake = read(file('/api/places/county/30047')!.file);
  assert.equal(lake.changed, null);
  assert.equal(lake.inconsistent, null);
  assert.deepEqual(lake.unusual.counts, []);
  const earlier = file('/api/places/county/39103?year=2006')!;
  const past = await readPastYears(new Uint8Array(fs.readFileSync(path.join(SITE, pastYearsFile(earlier)!))));
  const medina = answerFrom(past, earlier.mustMatch) as Pick<CountyDetailResponse, 'unusual' | 'inconsistent'>;
  assert.match(medina.unusual!.reasons.join(' '), /The office reported 220\./);
  assert.ok(medina.inconsistent);
  assert.ok(!medina.unusual!.counts.includes('removed'));
});

test('a reviewed numerator still counts and a county without unusual numbers stays quiet', () => {
  const escambia: CountyDetailResponse = read('/api/places/county/12033.json');
  const rate = escambia.measures.find((m) => m.key === 'mail_rejection_rate')!;
  assert.equal(escambia.unusual!.numbers.find((n) => n.label === 'Rejected mail ballots')!.filed, '230');
  assert.deepEqual([rate.numerator, rate.denominator, rate.value], [230, 29590, 230 / 29590]);
  assert.equal(escambia.inconsistent, null);
  assert.equal(escambia.changed, null);

  const autauga: CountyDetailResponse = read('/api/places/county/01001.json');
  assert.equal(autauga.unusual, null);
  assert.doesNotMatch(fs.readFileSync(path.join(SITE, 'places/al/01001.html'), 'utf8'), /Unusual, not proven wrong/);
});

test('Built static HTML gates Cloudflare Web Analytics strictly on vote.civictechdc.org', () => {
  for (const page of ['index.html', '404.html', 'places/tx/index.html']) {
    const html = fs.readFileSync(path.join(SITE, page), 'utf-8');
    assert.doesNotMatch(
      html,
      /<script\b[^>]*\bsrc\s*=\s*["'][^"']*cloudflareinsights\.com/i,
      `${page} must not emit an unguarded external Cloudflare beacon <script>`,
    );
    const head = html.match(/<head>([\s\S]*?)<\/head>/i)?.[1] ?? '';
    const loader = [...head.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/gi)].find(
      ([, attrs = '', scriptBody = '']) => !/\bsrc\s*=/i.test(attrs) && scriptBody.includes('cloudflareinsights.com'),
    );
    const body = loader?.[2] ?? '';
    assert.ok(body.length > 0, `${page} must include the inline Cloudflare Web Analytics loader in <head>`);
    assert.match(body, /location\.hostname\s*!==\s*['"]vote\.civictechdc\.org['"]/);
    assert.ok(body.includes('bd8848ae093e465c811c43492ceaebd4'));

    const runOn = (hostname: string) => {
      const appended: Array<{ tag: string; type?: string; src?: string; attrs: Record<string, string> }> = [];
      vm.runInNewContext(body, {
        location: { hostname },
        document: {
          createElement: (tag: string) => ({
            tag,
            attrs: {} as Record<string, string>,
            setAttribute(k: string, v: string) {
              this.attrs[k] = v;
            },
          }),
          head: {
            appendChild: (el: { tag: string; type?: string; src?: string; attrs: Record<string, string> }) => {
              appended.push(el);
            },
          },
        },
      });
      return appended;
    };

    for (const blocked of ['localhost', '127.0.0.1', 'preview.vote.civictechdc.org', 'vote.civictechdc.org.example']) {
      assert.deepEqual(runOn(blocked), [], `${page} must not load beacon on ${blocked}`);
    }
    const prod = runOn('vote.civictechdc.org');
    assert.equal(prod.length, 1, `${page} must append exactly one beacon script on vote.civictechdc.org`);
    const script = prod[0];
    assert.ok(script);
    assert.equal(script.tag, 'script');
    assert.equal(script.type, 'module');
    assert.equal(script.src, 'https://static.cloudflareinsights.com/beacon.min.js');
    assert.equal(script.attrs['data-cf-beacon'], '{"token":"bd8848ae093e465c811c43492ceaebd4"}');
  }
});

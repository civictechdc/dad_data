/**
 * What a page says, as plain headings, text, lists and tables, for readers that don't run scripts: many AI assistants, some search
 * engines, and browsers with scripts off. Entry points: hasPageText and pageText. The page's own component draws it from the page's own saved answer,
 * so no sentence or number is written twice. Charts give their descriptions, and what only works with a click is left out.
 */
import type { ComponentType, ReactElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { matchPath, MemoryRouter, Route, Routes } from 'react-router-dom';
import { AboutPage } from '../client/pages/AboutPage.js';
import { DataLibraryPage } from '../client/pages/DataLibraryPage.js';
import { DataTablePage } from '../client/pages/DataTablePage.js';
import { DistrictPage } from '../client/pages/DistrictPage.js';
import { FindingDetailPage } from '../client/pages/FindingDetailPage.js';
import { FindingsIndexPage } from '../client/pages/FindingsIndexPage.js';
import { HomePage } from '../client/pages/HomePage.js';
import { MethodPage } from '../client/pages/MethodPage.js';
import { PlacesIndexPage } from '../client/pages/PlacesIndexPage.js';
import { StatePage } from '../client/pages/StatePage.js';
import { TopicPage } from '../client/pages/TopicPage.js';
import { TopicsIndexPage } from '../client/pages/TopicsIndexPage.js';
import { SITE_PAGES } from '../site-pages.js';
import type { DistrictDetailResponse, FindingDetail } from '../server/types.js';

/** Draws a page from its answer. The build saved that answer for this address, so its type is the page's own. */
const from = <T,>(Page: ComponentType<{ initialData?: T | null }>) => (answer: unknown): ReactElement => <Page initialData={answer as T} />;

const PAGES: Array<{ path: string; draw: (answer: unknown) => ReactElement }> = [
  { path: '/', draw: from(HomePage) },
  { path: '/about', draw: () => <AboutPage /> },
  { path: '/data', draw: from(DataLibraryPage) },
  { path: '/data/:alias', draw: from(DataTablePage) },
  { path: '/findings', draw: from(FindingsIndexPage) },
  { path: '/findings/:id', draw: from<FindingDetail>((p) => <FindingDetailPage {...p} initialShowNumbers />) },
  { path: '/how-we-know', draw: from(MethodPage) },
  { path: '/places', draw: from(PlacesIndexPage) },
  { path: '/places/:state', draw: from(StatePage) },
  { path: '/places/:state/districts/:code', draw: from<DistrictDetailResponse>((p) => <DistrictPage {...p} initialShowNumbers />) },
  { path: '/questions/:slug', draw: from(TopicPage) },
  { path: '/topics', draw: from(TopicsIndexPage) },
  { path: '/topics/:slug', draw: from(TopicPage) },
];

/** "/places/compare" is a page of its own, and no state. */
const pageAt = (path: string) => PAGES.find((p) => (SITE_PAGES.some((own) => own.path === path) ? p.path === path : matchPath(p.path, path)));

/** Not every page has it: "Chart and compare" and the search only do something with scripts. */
export const hasPageText = (path: string): boolean => pageAt(path) !== undefined;

export function pageText(path: string, answer: unknown): string {
  const page = pageAt(path)!;
  const html = renderToStaticMarkup(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path={page.path} element={page.draw(answer)} />
      </Routes>
    </MemoryRouter>,
  );
  // Without an answer that fits, a page only says that it is loading.
  if (!html.includes('<h1')) throw new Error(`${path} can't be drawn from its saved answer`);
  return plainHtml(html);
}

const KEPT = new Set('a blockquote caption dd dl dt em h1 h2 h3 h4 h5 h6 li ol p strong table tbody td tfoot th thead tr ul'.split(' '));
/** Parts of a sentence, with the spaces they need around them. A "span" often stands apart only through its looks. */
const IN_SENTENCE = new Set('abbr b cite code i mark small sub sup time'.split(' '));
/** These only work with scripts, or draw something. A column's heading is a button too, which sorts the table, and stays. */
const DROPPED = new Set('button form label nav script select style svg textarea'.split(' '));
const WITHOUT_END = new Set('br col hr img input link meta wbr'.split(' '));
/** Where a dropped element began or ended, such as a "div". What follows starts on a line of its own. */
const LINE = '\u0001';
const INSIDE_LINES = new Set(['a', 'em', 'strong']);
/** What is out of sight at first and isn't a second copy of what shows: a topic's other tabs. */
const TAB = / role="tabpanel"/;
const UNSEEN = /\s(?:hidden|aria-hidden)="(?:true)?"| class="(?:[^"]* )?hidden group-open:/;
/** A long list shows its first rows, and a button such as "Show all 338" for the others. */
const MORE = /^[^>]*>(?:Show|See) all ([\d,]+)/;
const KEPT_BLOCK = `</?(?:${[...KEPT].filter((name) => !INSIDE_LINES.has(name)).join('|')})(?: [^>]*)?>`;

/** Keeps the headings, text, lists, tables and links of HTML that React has drawn, without their looks. */
export function plainHtml(html: string): string {
  let out = '';
  /** How deep inside a dropped element we are. */
  let dropped = 0;
  let inLink = false;
  let inHeadCell = false;
  // React writes "<" and quotes in text and attributes as entities, so every "<" here starts a tag.
  for (const { index, 1: end, 2: name = '', 3: attributes = '', 4: closed, 5: text } of html.matchAll(/<(\/?)([a-zA-Z][\w-]*)((?:\s+[^\s=>/]+(?:="[^"]*")?)*)\s*(\/?)>|([^<]+)/g)) {
    if (text !== undefined) {
      if (dropped === 0) out += text;
      continue;
    }
    if (closed || WITHOUT_END.has(name)) {
      if (dropped === 0) out += inLink ? ' ' : LINE;
      continue;
    }
    if (dropped > 0) {
      dropped += end ? -1 : 1;
      continue;
    }
    const isHeading = inHeadCell && name === 'button';
    if (!end && ((DROPPED.has(name) && !isHeading) || (UNSEEN.test(attributes) && !TAB.test(attributes)))) {
      const chart = name === 'svg' && / aria-label="([^"]*)"/.exec(attributes)?.[1];
      const total = name === 'button' && MORE.exec(html.slice(index, index + 1000))?.[1];
      if (chart) out += `<p>${chart}</p>`;
      if (total) out += `<p>That is only the start of this list. It has ${total} entries.</p>`;
      dropped = 1;
      continue;
    }
    if (KEPT.has(name)) {
      const kept = end ? [] : (attributes.match(/ (?:id|href|colSpan|colspan|rowspan|scope)="[^"]*"/g) ?? []);
      if (name === 'a') inLink = !end;
      if (name === 'th') inHeadCell = !end;
      out += `<${end}${name}${kept.join('')}>`;
    } else if (!IN_SENTENCE.has(name)) out += inLink || inHeadCell || name === 'span' ? ' ' : LINE;
  }
  return (
    out
      .replace(/\(opens in new tab\)/g, '')
      .replace(/<(a|em|li|p|strong)(?: [^>]*)?>\s*<\/\1>/g, '')
      .replace(/<\/a>(?=<a )/g, `</a>${LINE}`)
      .replace(new RegExp(`[\\s${LINE}]*(${KEPT_BLOCK})[\\s${LINE}]*`, 'g'), '\n$1\n')
      .replace(new RegExp(`\\s*${LINE}[\\s${LINE}]*`, 'g'), '<br>\n')
      .replace(/^(?:<br>|\s)+|(?:<br>|\s)+$/g, '')
      .replace(/\s*\n\s*/g, '\n')
      .replace(/ {2,}/g, ' ')
      .replace(/ (?=[.,;:!?)]+(?:[\s<]|$))|(?<=[(“]) /g, '')
      .replace(/(<a [^>]*>) | (?=<\/a>)/g, '$1')
      // A short element reads better on one line.
      .replace(new RegExp(`(<(${[...KEPT].join('|')})(?: [^>]*)?>)\\n([^<\\n]*)\\n(?=</\\2>)`, 'g'), '$1$3')
  );
}

import test from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { lawEventSource, safeHttpUrl } from '../safe-url';
import { buildPage } from '../server/question-pages';
import type { CoreStore } from '../server/core-store';
import type { QuestionDetailResponse } from '../server/types';
import { ChangesCard, RulesCard } from './components/PlaceSections';
import { TopicPage } from './pages/TopicPage';

function renderAt(element: React.ReactElement, initialEntry = '/', path = '*') {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={[initialEntry]}>
      <Routes>
        <Route path={path} element={element} />
      </Routes>
    </MemoryRouter>,
  );
}

test('safeHttpUrl and lawEventSource accept credential-free http(s) URLs and reject unsafe or empty inputs', () => {
  assert.equal(safeHttpUrl('https://example.org/act-1'), 'https://example.org/act-1');
  assert.equal(safeHttpUrl('http://legis.example.gov/bill?id=42'), 'http://legis.example.gov/bill?id=42');
  assert.equal(safeHttpUrl('javascript:alert(1)'), null);
  assert.equal(safeHttpUrl('data:text/html,<script>alert(1)</script>'), null);
  assert.equal(safeHttpUrl('https://user:pass@example.org/secret'), null);
  assert.equal(safeHttpUrl('https://example.org/has space'), null);
  assert.equal(safeHttpUrl(''), null);
  assert.equal(safeHttpUrl(null), null);

  assert.deepEqual(lawEventSource('HB 100', 'https://example.org/hb100'), {
    name: 'HB 100',
    url: 'https://example.org/hb100',
  });
  assert.deepEqual(lawEventSource('HB 100', 'javascript:alert(1)'), { name: 'HB 100', url: '' });
  assert.deepEqual(lawEventSource('HB 100', ''), { name: 'HB 100', url: '' });
  assert.deepEqual(lawEventSource('', 'https://example.org/hb100'), {
    name: '',
    url: 'https://example.org/hb100',
  });
  assert.equal(lawEventSource('', ''), undefined);
  assert.equal(lawEventSource('   ', 'javascript:alert(1)'), undefined);
});

test('question-pages buildPage validates lawEvent source URLs and omits empty sources', () => {
  const minimalStore = {
    latestYear: 2024,
    availableYears: [2024],
    statesByAbbr: new Map([['OH', { abbr: 'OH', name: 'Ohio', isTerritory: false }]]),
    countiesByYear: new Map(),
    lawEvents: [
      { event_id: 'e1', State_Abbr: 'OH', policy: 'drop_boxes', value: 'permitted', direction: 'expands', effective_date: '2024-04-01', is_judicial_override: false, source_name: 'HB 100', source_url: 'https://example.org/hb100', source_summary: 'Lets counties set up drop boxes.', notes: 'Since 2024.' },
      { event_id: 'e2', State_Abbr: 'OH', policy: 'drop_boxes', value: 'limited', direction: 'restricts', effective_date: '2024-03-01', is_judicial_override: false, source_name: 'HB 200', source_url: 'javascript:alert(1)', notes: '' },
      { event_id: 'e3', State_Abbr: 'OH', policy: 'drop_boxes', value: 'updated', direction: 'neutral', effective_date: '2024-02-01', is_judicial_override: false, source_name: 'HB 300', source_url: '', notes: '' },
      { event_id: 'e4', State_Abbr: 'OH', policy: 'drop_boxes', value: 'baseline', direction: 'neutral', effective_date: '2024-01-01', is_judicial_override: false, source_name: '', source_url: 'https://user:pass@example.org/secret', notes: '' },
    ],
    endedRules: new Map(),
    purcellCases: [],
    vvInventory: [],
    lawPanelByStateYear: new Map(),
  } as unknown as CoreStore;

  const detail = buildPage(minimalStore, {
    slug: 'mail',
    title: 'Mail voting',
    topic: 'Mail voting',
    whyItMatters: [],
    intro: '',
    kpis: [],
    findings: [],
    config: {
      tileMeasure: null,
      measureKeys: [],
      lawPattern: /^drop_boxes$/,
      courtPattern: /^$/,
      sources: () => [],
      limitations: [],
      methodNote: '',
    },
  });

  assert.deepEqual(detail.lawsAndCourts.lawEvents[0]!.source, { name: 'HB 100', url: 'https://example.org/hb100' });
  assert.deepEqual(detail.lawsAndCourts.lawEvents.slice(0, 2).map((e) => e.notes), ['Lets counties set up drop boxes. Since 2024.', '']);
  assert.deepEqual(detail.lawsAndCourts.lawEvents[1]!.source, { name: 'HB 200', url: '' });
  assert.deepEqual(detail.lawsAndCourts.lawEvents[2]!.source, { name: 'HB 300', url: '' });
  assert.equal(detail.lawsAndCourts.lawEvents[3]!.source, undefined);
  assert.equal(Object.hasOwn(detail.lawsAndCourts.lawEvents[3]!, 'source'), false);
});

test('ChangesCard renders safe source links and falls back to plain text or omits empty/unsafe sources', () => {
  const html = renderAt(
    <ChangesCard
      stateName="Ohio"
      courtCaseTotal={0}
      changes={[
        { date: '2024-04-01', category: 'law', title: 'Safe link', detail: '', source: { name: 'Act 1', url: 'https://example.org/act-1' } },
        { date: '2024-03-01', category: 'law', title: 'Unsafe link', detail: '', source: { name: 'Act 2', url: 'javascript:alert(1)' } },
        { date: '2024-02-01', category: 'law', title: 'Missing URL', detail: '', source: { name: 'Act 3', url: '' } },
        { date: '2024-01-01', category: 'law', title: 'Empty both', detail: '', source: { name: '', url: '' } },
        { date: '2023-12-01', category: 'law', title: 'Omitted source', detail: '' },
      ]}
    />,
  );

  assert.match(html, /href="https:\/\/example\.org\/act-1"[^>]*>Act 1 /);
  assert.match(html, />Act 2<\/div>/);
  assert.match(html, />Act 3<\/div>/);
  assert.doesNotMatch(html, /javascript:/i);
  assert.doesNotMatch(html, /href=""/);
  // Only the single valid https:// source renders the external-link arrow, next to the one for the list's authors.
  assert.equal((html.match(/↗/g) ?? []).length, 2);
  assert.match(html, /href="https:\/\/timesplacesandmanner\.org\/about".*with the help of AI tools/);
  const courtsOnly = renderAt(<ChangesCard stateName="Ohio" courtCaseTotal={1} changes={[{ date: '2024-04-01', category: 'court', title: 'A v. B', detail: '' }]} />);
  assert.doesNotMatch(courtsOnly, /AI tools/);
});

test('TopicPage law table rejects javascript: URLs, falls back to plain name, and renders em-dash when both are empty', () => {
  const initialData: QuestionDetailResponse = {
    slug: 'mail',
    title: 'Mail voting',
    topic: 'Mail voting',
    plainIntro: 'Intro.',
    whyItMatters: ['Matters.'],
    yearSpan: '2024',
    latestYear: 2024,
    kpis: [],
    findings: [],
    tileMap: null,
    measures: [],
    lawsAndCourts: {
      lawEventTotal: 4,
      courtCaseTotal: 0,
      lawEvents: [
        {
          id: 'ev-safe',
          stateAbbr: 'OH',
          stateName: 'Ohio',
          policy: 'Drop boxes',
          value: 'Permitted',
          direction: 'expands',
          effectiveDate: '2024-04-01',
          isJudicialOverride: false,
          ended: '',
          source: { name: 'HB 100', url: 'https://example.org/hb100' },
          notes: '',
        },
        {
          id: 'ev-js',
          stateAbbr: 'OH',
          stateName: 'Ohio',
          policy: 'Drop boxes',
          value: 'Limited',
          direction: 'restricts',
          effectiveDate: '2024-03-01',
          isJudicialOverride: false,
          ended: '',
          source: { name: 'HB 200', url: 'javascript:alert(1)' },
          notes: '',
        },
        {
          id: 'ev-no-url',
          stateAbbr: 'OH',
          stateName: 'Ohio',
          policy: 'Drop boxes',
          value: 'Updated',
          direction: 'neutral',
          effectiveDate: '2024-02-01',
          isJudicialOverride: false,
          ended: '',
          source: { name: 'HB 300', url: '' },
          notes: '',
        },
        {
          id: 'ev-empty',
          stateAbbr: 'OH',
          stateName: 'Ohio',
          policy: 'Drop boxes',
          value: 'Baseline',
          direction: 'neutral',
          effectiveDate: '2024-01-01',
          isJudicialOverride: false,
          ended: '',
          notes: '',
        },
      ],
      courtCases: [],
    },
    about: { sources: [], limitations: [], methodNote: '' },
  };

  const html = renderAt(<TopicPage kind="question" initialData={initialData} />, '/questions/mail', '/questions/:slug');
  assert.match(html, /href="https:\/\/example\.org\/hb100"[^>]*>HB 100 /);
  assert.match(html, />HB 200<\/td>/);
  assert.match(html, />HB 300<\/td>/);
  assert.match(html, />—<\/td>/);
  assert.doesNotMatch(html, /javascript:/i);
  assert.doesNotMatch(html, /href=""/);
  assert.equal((html.match(/↗/g) ?? []).length, 2, 'one for the law, one for the authors of the list');

  // A filter that would find nothing isn't there.
  const filters = (data: QuestionDetailResponse) =>
    [...renderAt(<TopicPage kind="question" initialData={data} />, '/questions/mail', '/questions/:slug').matchAll(/aria-pressed="\w+"[^>]*>([^<]+)</g)].map((m) => m[1]);
  assert.deepEqual(filters(initialData), []);
  const { lawsAndCourts } = initialData;
  const lawEvents = lawsAndCourts.lawEvents.map((ev, i) => ({ ...ev, isJudicialOverride: i === 0 }));
  assert.deepEqual(filters({ ...initialData, lawsAndCourts: { ...lawsAndCourts, lawEvents } }), ['All', 'Rules changed by a court']);
});

test('RulesCard links each rule to its law and each source to its table, and never an unsafe address', () => {
  const source = { source: 'A list of laws', table: 'law-in-force-elections' };
  const html = renderAt(
    <RulesCard
      stateName="Ohio"
      year={2024}
      rules={[
        { label: 'Voter ID rule', value: 'Photo ID asked for', law: { name: 'H.B. 458 (2022)', url: 'https://law.example.gov/hb458' }, ...source },
        { label: 'Drop boxes', value: 'Prohibited', law: { name: 'Directive 2', url: 'javascript:alert(1)' }, ...source },
        { label: 'Shares voter lists through ERIC', value: 'No', source: 'ERIC membership records' },
      ]}
    />,
  );
  assert.match(html, /<a href="https:\/\/law\.example\.gov\/hb458"[^>]*>H\.B\. 458 \(2022\)/);
  assert.match(html, />Directive 2<\/div>/);
  assert.doesNotMatch(html, /javascript:/);
  assert.match(html, /Each link goes to the law, order or court ruling behind the rule\./);
  assert.equal(html.match(/href="\/data\/law-in-force-elections"/g)!.length, 1);
  assert.match(html, /A list of laws<\/a>; ERIC membership records\./);
  const without = renderAt(<RulesCard stateName="Ohio" year={2024} rules={[{ label: 'Drop boxes', value: 'Prohibited', ...source }]} />);
  assert.doesNotMatch(without, /Each link goes/);
});

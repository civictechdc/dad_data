// The words that stand in a table in place of a number are explained below it, and only the ones in that table.

import test from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { DOES_NOT_ADD_UP, TOO_SMALL, UNUSUAL_NOTED, WORD_MEANINGS } from '../missing-words.js';
import { EAVS_SENTINEL_LABELS } from '../server/analytics.js';
import { MISSING_LABEL } from '../server/missing.js';
import type { AllStatesSummaryResponse } from './api.js';
import type { TownDetailResponse } from '../server/types.js';
import { WordsInTable } from './components/WordsInTable.js';
import { PlacesIndexPage } from './pages/PlacesIndexPage.js';
import { TownPage } from './pages/TownPage.js';

const textOf = (html: string) =>
  html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').replaceAll('&#x27;', "'").trim();

const read = (rows: Array<Record<string, string>>, columns = ['ballots', 'purge_rate']) =>
  textOf(renderToStaticMarkup(<WordsInTable rows={rows.map((shown) => ({ shown }))} columns={columns} open="Open a year for the details." />));

function renderAt(element: React.ReactElement, initialEntry = '/', path = '*') {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={[initialEntry]}>
      <Routes>
        <Route path={path} element={element} />
      </Routes>
    </MemoryRouter>,
  );
}

test('explains the words in the table, each once, with accessible list markup and Rule-3 phrasing', () => {
  const html = renderToStaticMarkup(
    <WordsInTable
      rows={[
        { shown: { ballots: '1,200', purge_rate: 'Inconsistent' } },
        { shown: { ballots: 'No number', purge_rate: 'Inconsistent' } },
        { shown: { ballots: '1,300', purge_rate: 'Too few reported' } },
      ]}
      columns={['ballots', 'purge_rate']}
      open="Open a year for the details."
    />,
  );
  assert.match(html, /<ul[^>]*role="list"[^>]*aria-label="What the words in this table mean"/);
  assert.equal(
    textOf(html),
    'Inconsistent: the federal survey conflicts with other records, so we leave it out of rates and totals. ' +
      'Too few reported: the offices with numbers we can use have less than 80% of the voters. Open a year for the details.',
  );

  const rule3 = renderToStaticMarkup(
    <WordsInTable
      rows={[
        { shown: { ballots: '14,029 (inconsistent)', purge_rate: DOES_NOT_ADD_UP }, unusualMeasures: ['purge_rate'] },
      ]}
      columns={['ballots', 'purge_rate']}
      open="Open a year for the details."
    />,
  );
  const rule3Text = textOf(rule3);
  assert.match(rule3Text, /Inconsistent: the federal survey conflicts with other records, so we leave it out of rates and totals\./);
  assert.match(rule3Text, /Doesn't add up: the counts behind this number can't all be right \(such as more ballots rejected than sent back\), so we don't show a rate\./);
  assert.match(rule3Text, /Unusual count noted: we doubt a number behind that year, but can't prove it wrong; we still show the numbers\./);
});

test('gives distinct explanations when Not available and Does not apply appear in the same table', () => {
  const out = read(
    [
      { ballots: EAVS_SENTINEL_LABELS.not_available, purge_rate: EAVS_SENTINEL_LABELS.not_applicable },
    ],
    ['ballots', 'purge_rate'],
  );
  assert.match(out, /Not available: the survey records “not available” here\. It is not the same as zero\./);
  assert.match(out, /Does not apply: this question does not apply here\. It is not the same as zero, or as no answer\./);
  const notAvailableMeaning = WORD_MEANINGS.find(([word]) => word === EAVS_SENTINEL_LABELS.not_available)?.[1];
  const notApplicableMeaning = WORD_MEANINGS.find(([word]) => word === EAVS_SENTINEL_LABELS.not_applicable)?.[1];
  assert.ok(notAvailableMeaning && notApplicableMeaning);
  assert.notEqual(notAvailableMeaning, notApplicableMeaning);
});

test('explains Too small to say when a table cell uses it', () => {
  assert.equal(
    read([{ ballots: '1,200', purge_rate: TOO_SMALL }]),
    'Too small to say: the counts are too small for a rate to mean much. Open a year for the details.',
  );
});

test('says nothing under a table with numbers only, or about a column that the table leaves out', () => {
  assert.equal(read([{ ballots: '1,200', purge_rate: '5.20%' }, { ballots: 'No number', purge_rate: 'Not asked' }]), '');
  assert.equal(read([{ ballots: '1,200', purge_rate: '5.20%', registered: 'Not available' }]), '');
});

test('the words are the ones that the server writes', () => {
  const labels = new Set(Object.values(MISSING_LABEL));
  assert.deepEqual(WORD_MEANINGS.map(([word]) => word).filter((word) => !labels.has(word)), [UNUSUAL_NOTED]);
});

test('PlacesIndexPage wires WordsInTable to the visible state table columns', () => {
  const payload: AllStatesSummaryResponse = {
    year: 2024,
    availableYears: [2024],
    yearToCome: null,
    measureKey: 'mail_rejection_rate',
    measureOptions: [
      { key: 'mail_rejection_rate', label: 'Mail ballots rejected', description: '', unit: 'percent', topicSlug: 'mail', levelSupport: 'both', years: [2024] },
    ],
    yearSpan: '2004 to 2024',
    countyCount: 3114,
    turnoutLabel: 'Ballots cast (share of voting-age)',
    tileMap: { measureKey: 'mail_rejection_rate', measureLabel: 'Mail ballots rejected', description: '', year: 2024, unit: 'percent', states: [], legend: [], note: '' },
    states: [
      {
        stateAbbr: 'ND',
        stateName: 'North Dakota',
        registeredVoters: null,
        turnoutTotal: 370000,
        turnoutRate: 0.65,
        mailRejectionRate: null,
        purgeRate: null,
        shown: {
          turnout_rate: '65.0%',
          mail_rejection_rate: TOO_SMALL,
          purge_rate: EAVS_SENTINEL_LABELS.not_applicable,
          registered: EAVS_SENTINEL_LABELS.not_available,
        },
        reportingPct: 0.98,
        countyCount: 53,
      },
      {
        stateAbbr: 'AL',
        stateName: 'Alabama',
        registeredVoters: 3500000,
        turnoutTotal: 2200000,
        turnoutRate: null,
        mailRejectionRate: 0.012,
        purgeRate: 0.04,
        shown: {
          turnout_rate: 'Inconsistent',
          mail_rejection_rate: '1.20%',
          purge_rate: '4.00%',
        },
        reportingPct: 0.95,
        countyCount: 67,
      },
    ],
  };
  const html = renderAt(<PlacesIndexPage initialData={payload} />, '/places', '/places');
  assert.match(html, /aria-label="What the words in this table mean"/);
  const text = textOf(html);
  assert.match(text, /Inconsistent: the federal survey conflicts with other records, so we leave it out of rates and totals\./);
  assert.match(text, /Too small to say: the counts are too small for a rate to mean much\./);
  assert.match(text, /Does not apply: this question does not apply here\. It is not the same as zero, or as no answer\./);
  assert.match(text, /Open a state for the details\./);
  assert.doesNotMatch(text, /Not available: the survey records/);
});

test('TownPage wires WordsInTable to its past elections columns', () => {
  const payload: TownDetailResponse = {
    id: '2500100000',
    name: 'Amherst town',
    kind: 'Town',
    stateAbbr: 'MA',
    stateName: 'Massachusetts',
    county: { fips: '25015', name: 'Hampshire County', crossesCountyLines: false },
    year: 2024,
    availableYears: [2024, 2022],
    yearToCome: null,
    missingYear: null,
    officeCount: 351,
    canCompare: true,
    registeredVoters: 18000,
    turnoutTotal: 12000,
    mailReturned: 4000,
    reportingPct: 0.99,
    summarySentence: 'Amherst town runs its own elections.',
    heldBack: null,
    inconsistent: null,
    changed: null,
    unusual: null,
    errata: [],
    shown: { registered: '18,000', ballots: '12,000', mailReturned: '4,000' },
    measures: [],
    history: [
      {
        year: 2024,
        registeredVoters: null,
        turnoutTotal: 12000,
        mailRejectionRate: null,
        purgeRate: null,
        shown: {
          registered: EAVS_SENTINEL_LABELS.not_available,
          ballots: '12,000',
          mail_rejection_rate: DOES_NOT_ADD_UP,
          purge_rate: EAVS_SENTINEL_LABELS.not_applicable,
        },
      },
    ],
  };
  const html = renderAt(<TownPage initialData={payload} />, '/places/ma/towns/2500100000', '/places/:state/towns/:id');
  assert.match(html, /aria-label="What the words in this table mean"/);
  const text = textOf(html);
  assert.match(text, /Doesn't add up: the counts behind this number can't all be right/);
  assert.match(text, /Not available: the survey records “not available” here\. It is not the same as zero\./);
  assert.match(text, /Does not apply: this question does not apply here\. It is not the same as zero, or as no answer\./);
  assert.match(text, /Open a year for the details\./);
});

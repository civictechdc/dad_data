import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { VendorLedger } from '../client/components/CountyPressKit.js';
import { NotFound } from '../client/components/UiPrimitives.js';
import { lateByDistance, type DeadlineDistanceCell } from './mail-essay-act1.js';
import { MIN_TOWN_BASE } from './core-store.js';
import { timesAs } from './narrative.js';
import type { Metric } from './offices.js';
import { areaOfStatewideReport, perMany, sayYears, summaryOf, tooFewToCompare } from './place-words.js';
import type { StateMeasureCompare } from './types.js';

const measure = (key: string, label: string, status: StateMeasureCompare['status']) => ({ key, label, status }) as StateMeasureCompare;
const metric = (numerator: number, denominator: number) => ({ value: numerator / denominator, numerator, denominator }) as Metric;

test('a headline never makes a number about a named office larger than it is', () => {
  assert.equal(timesAs(1.77, 1), 'about 1.8 times');
  assert.equal(timesAs(2.04, 1), 'about twice');
  assert.equal(timesAs(2.6, 1), 'about 2.6 times', 'not "about 3 times"');
  assert.equal(timesAs(10.4, 1), 'about 10 times');
  assert.equal(timesAs(1.2, 1), null);
  assert.equal(timesAs(5, 0), null);
});

test('a summary says what is higher and what is lower, and leaves doubtful numbers out', () => {
  const measures = [measure('a', 'Mail ballots rejected', 'higher'), measure('b', 'Wait to vote', 'lower'), measure('c', 'Drop boxes', 'higher')];
  const said = summaryOf('Test County', 2024, 'similar counties', measures, new Set(['c']), '');
  assert.equal(said, 'In 2024, Test County differed from similar counties. Higher than most: mail ballots rejected. Lower than most: wait to vote.');
  assert.match(summaryOf('Test County', 2024, 'similar counties', [], new Set(), ''), /looked typical next to similar counties on everything we could compare\.$/);
});

test('a share of only a few ballots is said as counts and not compared', () => {
  const one = tooFewToCompare('mail_return_rate', 'percent', metric(1, 1));
  assert.equal(one?.status, 'no_comparison');
  assert.match(one!.plainSentence, /^1 of 1 .*That is too few to compare\.$/);
  assert.match(tooFewToCompare('mail_rejection_rate', 'percent', metric(0, 1))!.plainSentence, /^0 of 1 /, 'none of one is no better known');
  assert.ok(tooFewToCompare('mail_return_rate', 'percent', metric(5, MIN_TOWN_BASE - 1)));
  assert.equal(tooFewToCompare('mail_return_rate', 'percent', metric(5, MIN_TOWN_BASE)), null, 'enough to compare');
  assert.equal(tooFewToCompare('wait_minutes', 'minutes', metric(5, 5)), null, 'only shares');
});

test('a small rate never reads as zero, and an area of a statewide report says what it has', () => {
  assert.deepEqual([perMany(0), perMany(0.01), perMany(1.25)], ['0.0', 'fewer than 0.1', '1.3']);
  assert.match(areaOfStatewideReport('Alaska', 'Bethel', 'state'), /as a whole.*only Alaska's average wait/);
  assert.match(areaOfStatewideReport('Alaska', 'Bethel', null), /no numbers of its own/);
});

test('the not-found page has ways on, and an old Connecticut county gets told why', () => {
  const html = (path: string) => {
    const before = Object.getOwnPropertyDescriptor(globalThis, 'window');
    Object.defineProperty(globalThis, 'window', { value: { location: { pathname: path } }, configurable: true });
    try {
      return renderToStaticMarkup(React.createElement(MemoryRouter, null, React.createElement(NotFound)));
    } finally {
      if (before) Object.defineProperty(globalThis, 'window', before);
      else delete (globalThis as { window?: unknown }).window;
    }
  };
  assert.match(html('/places/ct/09001'), /planning region.*href="\/places\/ct"/);
  const other = html('/places/tx/99999');
  assert.match(other, /We can&#x27;t find that page/);
  assert.match(other, /href="\/places"/);
  assert.doesNotMatch(other, /planning region/);
});

test('a payment never names its source by a file code', () => {
  const row = { year: 2025, payer: 'San Francisco', stateAbbr: 'CA', countyFips: null, vendorName: 'X Inc', canonicalCompany: 'X', amountKind: 'cash_disbursement' as const, amountUsd: 500, sourcePortalUrl: 'https://example.org/l' };
  const html = (sourcePortal: string) => renderToStaticMarkup(React.createElement(MemoryRouter, null, React.createElement(VendorLedger, { rows: [{ ...row, sourcePortal }] })));
  assert.match(html('sf_socrata_n9pm_xkyq'), /Public spending record/);
  assert.doesNotMatch(html('sf_socrata_n9pm_xkyq'), /sf_socrata/);
  assert.match(html('Open Checkbook'), /Open Checkbook/);
});

test('years of the survey read as spans', () => {
  assert.equal(sayYears('2004;2008;2010;2012;2014'), '2004, 2008–2014');
  assert.equal(sayYears('2016;2018;2022'), '2016, 2018, 2022');
  assert.equal(sayYears('2024'), '2024');
  assert.equal(sayYears(''), 'All');
});

test('the mail page answers its own question, from the rates it shows', () => {
  const cell = (deadlineRule: 'receipt' | 'postmark', far: boolean, rate: number | null) =>
    ({ deadlineRule, distanceBand: far ? 'over_50mi' : 'under_or_50mi', weightedLateRejectionRate: rate }) as DeadlineDistanceCell;
  const cells = (a: number, b: number, c: number, d: number | null) => [cell('receipt', true, a), cell('receipt', false, b), cell('postmark', true, c), cell('postmark', false, d)];
  assert.match(lateByDistance(cells(0.2, 0.25, 0.18, 0.21))!, /no more common.*either kind/);
  assert.match(lateByDistance(cells(0.3, 0.25, 0.3, 0.21))!, /were more common.*Other differences/);
  assert.match(lateByDistance(cells(0.3, 0.25, 0.1, 0.21))!, /one kind of deadline, but not/);
  assert.equal(lateByDistance(cells(0.2, 0.25, 0.18, null)), 'Late ballots were no more common in counties with long trips.');
  assert.equal(lateByDistance([]), null);
});

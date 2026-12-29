import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import type { TrendLine } from '../server/survey-series.js';
import { useArrowKeys } from './arrow-keys.js';
import { TrendChart } from './components/TrendChart.js';

const LINES: TrendLine[] = [
  { label: 'Asked every cycle', points: [{ year: 2020, value: 0.88, detail: '268 questions' }, { year: 2022, value: null, detail: 'too few offices' }, { year: 2024, value: 0.87, detail: '268 questions' }] },
  { label: 'Added since', open: true, points: [{ year: 2022, value: 0.73, detail: '36 questions' }] },
];
const chart = (showTable: boolean) => renderToStaticMarkup(<TrendChart lines={LINES} years={[2020, 2022, 2024]} label="Answers" showTable={showTable} />);

test('Left, Right, Home and End move along a row of buttons and pick the one they reach', () => {
  const [picked, focused]: [number[], number[]] = [[], []];
  let button!: ReturnType<typeof useArrowKeys>;
  const Row = () => {
    button = useArrowKeys(3, (i) => picked.push(i));
    return null;
  };
  renderToStaticMarkup(<Row />);
  for (const i of [0, 1, 2]) button(i).ref({ focus: () => focused.push(i) } as unknown as HTMLButtonElement);
  /** Presses a key on the button at `at`. Says whether the page still gets the key. */
  const press = (key: string, at: number) => {
    let passedOn = true;
    button(at).onKeyDown({ key, preventDefault: () => (passedOn = false) } as unknown as React.KeyboardEvent);
    return passedOn;
  };
  assert.deepEqual([press('ArrowLeft', 2), press('ArrowRight', 1), press('Home', 2), press('End', 0)], [false, false, false, false]);
  assert.deepEqual([press('ArrowRight', 2), press('ArrowLeft', 0)], [false, false], 'past either end it starts again at the other');
  assert.deepEqual(picked, [1, 2, 0, 2, 0, 2]);
  assert.deepEqual(focused, picked, 'the focus goes along');
  // Enter and Space press a button without help, and Tab leaves the row.
  assert.deepEqual([press('Enter', 1), press(' ', 1), press('Tab', 1)], [true, true, true]);
  assert.equal(picked.length, 6);
});

test('a chart says above itself what its newest year holds, and has a button for each year', () => {
  const html = chart(false);
  assert.deepEqual([...html.matchAll(/<button type="button" aria-pressed="(\w+)"[^>]*>(\d+)<\/button>/g)].map((m) => [m[2], m[1]]), [['2020', 'false'], ['2022', 'false'], ['2024', 'true']]);
  const key = /<ul aria-live="polite".*?<\/ul>/s.exec(html)![0];
  assert.match(key, /Asked every cycle: <strong[^>]*>87\.0%<\/strong> in 2024 \(268 questions\)/);
  assert.match(key, /Added since: no number for 2024/);
  assert.ok(html.indexOf('<button') < html.indexOf(key) && html.indexOf(key) < html.indexOf('role="img"'));
  assert.doesNotMatch(html, /Point at|<table/);
});

test('the table of a chart has a caption and every number, and says where there is none', () => {
  const table = /<table.*<\/table>/s.exec(chart(true))![0];
  assert.match(table, /<caption[^>]*>Answers, by year<\/caption>/);
  assert.deepEqual(['88.0%', '87.0%', '73.0%', 'No usable number', '—'].map((cell) => table.split(`>${cell}<`).length - 1), [1, 1, 1, 1, 2]);
});

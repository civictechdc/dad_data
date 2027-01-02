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

test('dots of small shares say how small, and nothing is cut off at the right edge', () => {
  const labels = (values: number[]) => {
    const lines: TrendLine[] = [{ label: 'Signature problems', points: values.map((value, i) => ({ year: 2020 + 2 * i, value, detail: '21 states' })) }];
    const html = renderToStaticMarkup(<TrendChart lines={lines} years={values.map((_, i) => 2020 + 2 * i)} label="Rejected" showTable={false} />);
    return [...html.matchAll(/text-anchor="(\w+)" font-size="12.5"[^>]*>([^<]+)</g)].map((m) => `${m[2]} ${m[1]}`);
  };
  assert.deepEqual(labels([0.0027, 0.0021, 0.0045]), ['0.27% start', '0.21% middle', '0.45% middle']);
  assert.deepEqual(labels([0.031, 0.045]), ['3.1% start', '4.5% middle']);
  assert.deepEqual(labels([0.88, 0.0003]), ['88% start', 'under 1% end']);
});

test('the lower of two numbers goes under its dot, unless it would cover the year below the axis', () => {
  const one = (label: string, value: number): TrendLine => ({ label, points: [{ year: 2020, value, detail: '' }, { year: 2022, value, detail: '' }] });
  /** How far the second line's first number stands below its dot. */
  const below = (upper: number, lower: number) => {
    const html = renderToStaticMarkup(<TrendChart lines={[one('By hand', upper), one('By machine', lower)]} years={[2020, 2022]} label="Ways" showTable={false} />);
    const dots = [...html.matchAll(/<circle cx="[\d.]+" cy="([\d.]+)" r="5.5"/g)].map((m) => Number(m[1]));
    const numbers = [...html.matchAll(/y="([\d.]+)" text-anchor="\w+" font-size="12.5"/g)].map((m) => Number(m[1]));
    return Math.round(numbers[2]! - dots[2]!);
  };
  assert.equal(below(0.7, 0.27), 21);
  assert.equal(below(0.7, 0), -11);
  assert.equal(below(0.7, 0.68), 21, 'two lines close together keep their numbers on either side');
});

test('non-finite point values never poison highest or SVG coordinates, and wide under-1% labels expand spacing (#354)', () => {
  const nanLines: TrendLine[] = [
    {
      label: 'Series A',
      points: [
        { year: 2020, value: 0.42, detail: 'valid' },
        { year: 2022, value: Number.NaN, detail: 'bad' },
        { year: 2024, value: Number.POSITIVE_INFINITY, detail: 'overflow' },
      ],
    },
  ];
  const nanHtml = renderToStaticMarkup(
    <TrendChart lines={nanLines} reference={{ label: 'Bad ref', value: Number.NaN }} years={[2020, 2022, 2024]} label="Resilience" showTable={true} />,
  );
  assert.doesNotMatch(nanHtml, /NaN|Infinity/);
  assert.doesNotMatch(nanHtml, /Bad ref/);
  assert.match(nanHtml, /42%/);
  assert.match(nanHtml, /No usable number/);

  // 10 points where highest is 88% ("88%", 3 chars) and last is 0.0003 ("under 1%", 8 chars):
  // labelWidth must use maxChars=8 (71.5px -> 715px > 606px plotWidth -> every 2nd label), never colliding horizontally.
  const mixedValues = [0.88, 0.87, 0.86, 0.85, 0.84, 0.83, 0.82, 0.81, 0.8, 0.0003];
  const mixedYears = mixedValues.map((_, i) => 2006 + 2 * i);
  const mixedHtml = renderToStaticMarkup(
    <TrendChart
      lines={[{ label: 'Mixed', points: mixedValues.map((value, i) => ({ year: mixedYears[i]!, value, detail: 'test' })) }]}
      years={mixedYears}
      label="Mixed width"
      showTable={false}
    />,
  );
  const renderedLabels = [...mixedHtml.matchAll(/text-anchor="(\w+)" font-size="12.5"[^>]*>([^<]+)</g)].map((m) => m[2]);
  assert.equal(renderedLabels.length, 5);
  assert.equal(renderedLabels.at(-1), 'under 1%');
});

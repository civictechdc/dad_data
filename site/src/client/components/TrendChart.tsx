// Shares over the years as lines, with an optional dashed line to read them against. Dots carry their numbers where they
// fit. The key above the chart says more about one year, which a reader picks with a button, the arrow keys or a pointer.

import React, { useState } from 'react';
import { formatMeasureValue } from '../../server/analytics';
import type { TrendLine, TrendView } from '../../server/survey-series';
import { useArrowKeys } from '../arrow-keys';
import { chartHeight, labelFits, useChartWidth, zeroAxis } from '../chart-scale';
import { formatTick } from './Charts';
import { SortableTable } from './SortableTable';
import { percent } from '../../percent';

const PAD = { left: 48, right: 26, top: 28, bottom: 34 };
const DOT = 4.5;
/** How far below its dot a number stands. */
const UNDER = 21;
/** The width of one character of a number next to its dot, and the gap to the next number. */
const [CHARACTER, GAP] = [7.5, 11.5];
/** The decimals that tell small shares apart. Without them, each dot of a line below 0.5% would say "under 1%". */
const digitsFor = (highest: number) => (highest < 0.02 ? 2 : highest < 0.1 ? 1 : 0);
/** Charts narrower than this are on a phone. */
const PHONE = 480;
const MONO = 'IBM Plex Mono, monospace';
const FENCE = { stroke: 'var(--ink-muted)', strokeWidth: 1.5, strokeDasharray: '6 4' };

const finiteVal = (v: number | null | undefined): number | null => (typeof v === 'number' && Number.isFinite(v) ? v : null);
const shown = (value: number | null) => (finiteVal(value) === null ? 'No usable number' : formatMeasureValue(value, 'percent'));
const colorOf = (i: number) => (i === 0 ? 'var(--blue)' : 'var(--orange)');

function Dot({ line, color, x, y }: { line: TrendLine; color: string; x: number; y: number }) {
  return line.open ? (
    <circle cx={x} cy={y} r={DOT} fill="var(--surface)" stroke={color} strokeWidth={2} />
  ) : (
    <circle cx={x} cy={y} r={DOT + 1} fill={color} stroke="var(--surface)" strokeWidth={2} />
  );
}

/** What a mark in the chart stands for. */
function Key({ mark, children }: { mark: React.ReactNode; children: React.ReactNode }) {
  return (
    <li className="flex gap-2">
      <svg width={24} height={12} aria-hidden="true" className="shrink-0 mt-1">
        {mark}
      </svg>
      <span>{children}</span>
    </li>
  );
}

/** The parts of a line between years without a usable number. */
function pieces(line: TrendLine): Array<Array<{ year: number; value: number }>> {
  const found: Array<Array<{ year: number; value: number }>> = [[]];
  for (const { year, value } of line.points) {
    const num = finiteVal(value);
    if (num === null) found.push([]);
    else found.at(-1)!.push({ year, value: num });
  }
  return found.filter((piece) => piece.length > 1);
}

export function TrendChart({
  lines,
  reference,
  years,
  label,
  showTable,
}: Pick<TrendView, 'lines' | 'reference'> & { years: number[]; label: string; showTable: boolean }) {
  const [box, W] = useChartWidth(680);
  const [firstYear, lastYear] = [years[0]!, years.at(-1)!];
  const [picked, setPicked] = useState(lastYear);
  const arrowKeys = useArrowKeys(years.length, (i) => setPicked(years[i]!));
  const H = chartHeight(W);
  const refVal = finiteVal(reference?.value);
  const highest = Math.max(
    refVal ?? 0,
    ...lines.flatMap((l) => l.points.map((p) => (p.value !== null && Number.isFinite(p.value) ? p.value : 0))),
    0.001,
  );
  const { max, ticks } = zeroAxis(highest, 'percent');
  const digits = digitsFor(highest);
  const maxChars = Math.max(
    percent(highest, digits).length,
    ...lines.flatMap((l) =>
      l.points
        .filter((p): p is typeof p & { value: number } => p.value !== null && Number.isFinite(p.value))
        .map((p) => percent(p.value, digits).length),
    ),
  );
  const labelWidth = maxChars * CHARACTER + GAP;
  const plotWidth = W - PAD.left - PAD.right;
  // An axis has four years at most on a phone. The buttons name them all.
  const yearWidth = W < PHONE ? plotWidth / 4 : undefined;
  const x = (year: number) => PAD.left + (lastYear === firstYear ? 0.5 : (year - firstYear) / (lastYear - firstYear)) * plotWidth;
  const y = (value: number) => PAD.top + (1 - value / max) * (H - PAD.top - PAD.bottom);
  const pointIn = (line: TrendLine, year: number) => line.points.find((p) => p.year === year);
  const point = (e: React.PointerEvent<SVGSVGElement>) => {
    const frame = e.currentTarget.getBoundingClientRect();
    const at = ((e.clientX - frame.left) / frame.width) * W;
    setPicked(years.reduce((near, year) => (Math.abs(x(year) - at) < Math.abs(x(near) - at) ? year : near)));
  };
  const spoken = lines.map((l) => `${l.label}: ${l.points.map((p) => `${shown(p.value)} in ${p.year}`).join(', ')}.`).join(' ');

  return (
    <div>
      <div className="flex flex-wrap gap-1 mb-2" role="group" aria-label="Year">
        {years.map((year, i) => (
          <button
            key={year}
            {...arrowKeys(i)}
            type="button"
            aria-pressed={year === picked}
            onClick={() => setPicked(year)}
            className={`min-w-11 min-h-11 px-2 bg-transparent border-0 border-b-[3px] cursor-pointer font-mono-data text-[13px] ${
              year === picked ? 'border-b-[var(--blue)] font-semibold text-[var(--ink)]' : 'border-b-transparent text-[var(--ink-soft)] hover:text-[var(--ink)]'
            }`}
          >
            {year}
          </button>
        ))}
      </div>
      <ul aria-live="polite" aria-atomic="true" className="list-none m-0 mb-3 p-0 grid gap-1 text-[13px] text-[var(--ink-soft)]">
        {lines.map((line, i) => {
          const p = pointIn(line, picked);
          return (
            <Key
              key={line.label}
              mark={
                <>
                  {!line.open && <line x1={0} x2={24} y1={6} y2={6} stroke={colorOf(i)} strokeWidth={2} />}
                  <circle cx={12} cy={6} r={4} fill={line.open ? 'var(--surface)' : colorOf(i)} stroke={colorOf(i)} strokeWidth={line.open ? 2 : 0} />
                </>
              }
            >
              {line.label}: {p ? <><strong className="font-mono-data text-[var(--ink)]">{shown(p.value)}</strong> in {picked} ({p.detail})</> : `no number for ${picked}`}
            </Key>
          );
        })}
        {reference && refVal !== null && <Key mark={<line x1={0} x2={24} y1={6} y2={6} {...FENCE} />}>{reference.label}</Key>}
      </ul>

      <div ref={box}>
        <svg
          viewBox={`0 0 ${W} ${H}`}
          role="img"
          aria-label={`${label}. ${spoken}`}
          className="w-full h-auto block"
          onPointerMove={point}
          onPointerDown={point}
        >
          {ticks.map((t) => (
            <g key={t}>
              <line x1={PAD.left} x2={W - PAD.right} y1={y(t)} y2={y(t)} stroke="var(--line)" />
              <text x={PAD.left - 8} y={y(t) + 4} textAnchor="end" fontSize="12" fontFamily={MONO} fill="var(--ink-muted)">
                {formatTick(t, 'percent')}
              </text>
            </g>
          ))}
          {years.map((year, i) => (
            <text key={year} x={x(year)} y={H - 10} textAnchor="middle" fontSize="12" fontFamily={MONO} fill="var(--ink-soft)">
              {labelFits(i, years.length, plotWidth, yearWidth) ? year : ''}
            </text>
          ))}
          {reference && refVal !== null && (
            <line x1={PAD.left} x2={W - PAD.right} y1={y(refVal)} y2={y(refVal)} {...FENCE} />
          )}
          <line x1={x(picked)} x2={x(picked)} y1={PAD.top} y2={H - PAD.bottom} stroke="var(--line-strong)" />
          {lines.map((line, i) =>
            line.open
              ? null
              : pieces(line).map((piece) => (
                  <polyline
                    key={`${line.label} ${piece[0]!.year}`}
                    points={piece.map((p) => `${x(p.year)},${y(p.value)}`).join(' ')}
                    fill="none"
                    stroke={colorOf(i)}
                    strokeWidth={2}
                    strokeLinejoin="round"
                  />
                )),
          )}
          {lines.map((line, i) => {
            const points = line.points.filter((p): p is typeof p & { value: number } => p.value !== null && Number.isFinite(p.value));
            return points.map((p) => {
              // The lower of two numbers goes under its dot, clear of the other line. Near zero it would cover the year
              // below the axis, so there it goes above its dot where the other line leaves room.
              const gaps = lines.map((other) => y(p.value) - y(finiteVal(pointIn(other, p.year)?.value) ?? 0)).filter((gap) => gap > 0);
              const under = gaps.length > 0 && (y(p.value) + UNDER < H - PAD.bottom + GAP || Math.min(...gaps) < 2 * UNDER);
              const number = percent(p.value, digits);
              // "under 1%" at the right edge ends at its dot, or the edge would cut it off.
              const wide = (number.length * CHARACTER) / 2 > PAD.right;
              return (
                <g key={`${line.label} ${p.year}`}>
                  <Dot line={line} color={colorOf(i)} x={x(p.year)} y={y(p.value)} />
                  {labelFits(years.indexOf(p.year), years.length, plotWidth, labelWidth) && (
                    <text
                      // At the left edge the number starts at its dot, clear of the axis.
                      x={x(p.year) - (p.year === firstYear ? DOT : 0)}
                      y={y(p.value) + (under ? UNDER : -11)}
                      textAnchor={p.year === firstYear ? 'start' : p.year === lastYear && wide ? 'end' : 'middle'}
                      fontSize="12.5"
                      fontWeight="600"
                      fontFamily={MONO}
                      fill="var(--ink)"
                      stroke="var(--surface)"
                      strokeWidth={4}
                      paintOrder="stroke"
                    >
                      {number}
                    </text>
                  )}
                </g>
              );
            });
          })}
        </svg>
      </div>

      {showTable && (
        <div className="table-scroll mt-4" tabIndex={0} role="region" aria-label={`Data table: ${label}`}>
          <SortableTable
            caption={`${label}, by year`}
            columns={[
              { label: 'Year', value: (year: number) => year },
              ...lines.map((line) => ({ label: line.label, value: (year: number) => finiteVal(pointIn(line, year)?.value) })),
            ]}
            rows={years}
            initialSort={{ key: 'Year', dir: 'asc' }}
          >
            {(year) => (
              <tr key={year}>
                <td className="font-mono-data font-medium">{year}</td>
                {lines.map((line) => {
                  const p = pointIn(line, year);
                  return (
                    <td key={line.label}>
                      <span className="font-mono-data font-semibold">{p ? shown(p.value) : '—'}</span>
                      {p && <span className="block text-[12px] text-[var(--ink-soft)]">{p.detail}</span>}
                    </td>
                  );
                })}
              </tr>
            )}
          </SortableTable>
        </div>
      )}
    </div>
  );
}

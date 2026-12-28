// Shares over the years as lines, with an optional dashed line to read them against. Dots carry their numbers where they
// fit. Pointing at a year says more about its numbers below the chart, where that can't cover a line on a phone.

import React, { useState } from 'react';
import { formatMeasureValue } from '../../server/analytics';
import type { TrendLine, TrendView } from '../../server/survey-series';
import { chartHeight, labelFits, useChartWidth, zeroAxis } from '../chart-scale';
import { formatTick } from './Charts';
import { SortableTable } from './SortableTable';

const PAD = { left: 48, right: 26, top: 28, bottom: 34 };
const DOT = 4.5;
const LABEL_WIDTH = 34;
const MONO = 'IBM Plex Mono, monospace';
const FENCE = { stroke: 'var(--ink-muted)', strokeWidth: 1.5, strokeDasharray: '6 4' };

const shown = (value: number | null) => (value === null ? 'No usable number' : formatMeasureValue(value, 'percent'));
/** An open dot is a part of the first line's number, so it keeps that line's color. */
const colorOf = (line: TrendLine, i: number) => (line.open || i === 0 ? 'var(--blue)' : 'var(--orange)');

function Dot({ line, color, x, y }: { line: TrendLine; color: string; x: number; y: number }) {
  return line.open ? (
    <circle cx={x} cy={y} r={DOT} fill="var(--surface)" stroke={color} strokeWidth={2} />
  ) : (
    <circle cx={x} cy={y} r={DOT + 1} fill={color} stroke="var(--surface)" strokeWidth={2} />
  );
}

function Key({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <span className="inline-flex items-center gap-2">
      <svg width={24} height={12} aria-hidden="true" className="shrink-0">
        {children}
      </svg>
      {label}
    </span>
  );
}

/** The parts of a line between years without a usable number. */
function pieces(line: TrendLine): Array<Array<{ year: number; value: number }>> {
  const found: Array<Array<{ year: number; value: number }>> = [[]];
  for (const { year, value } of line.points) {
    if (value === null) found.push([]);
    else found.at(-1)!.push({ year, value });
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
  const [pointed, setPointed] = useState<number | null>(null);
  const [firstYear, lastYear] = [years[0]!, years.at(-1)!];
  const H = chartHeight(W);
  const highest = Math.max(reference?.value ?? 0, ...lines.flatMap((l) => l.points.map((p) => p.value ?? 0)), 0.01);
  const { max, ticks } = zeroAxis(highest, 'percent');
  const plotWidth = W - PAD.left - PAD.right;
  const x = (year: number) => PAD.left + (lastYear === firstYear ? 0.5 : (year - firstYear) / (lastYear - firstYear)) * plotWidth;
  const y = (value: number) => PAD.top + (1 - value / max) * (H - PAD.top - PAD.bottom);
  const inYear = (year: number) =>
    lines.flatMap((line, i) => {
      const point = line.points.find((p) => p.year === year);
      return point ? [{ line, color: colorOf(line, i), point }] : [];
    });
  const point = (e: React.PointerEvent<SVGSVGElement>) => {
    const frame = e.currentTarget.getBoundingClientRect();
    const at = ((e.clientX - frame.left) / frame.width) * W;
    setPointed(years.reduce((near, year) => (Math.abs(x(year) - at) < Math.abs(x(near) - at) ? year : near)));
  };
  const spoken = lines.map((l) => `${l.label}: ${l.points.map((p) => `${shown(p.value)} in ${p.year}`).join(', ')}.`).join(' ');

  return (
    <div>
      <div className="flex flex-wrap gap-x-5 gap-y-1.5 mb-2 text-[13px] text-[var(--ink)]">
        {lines.map((line, i) => (
          <Key key={line.label} label={line.label}>
            {!line.open && <line x1={0} x2={24} y1={6} y2={6} stroke={colorOf(line, i)} strokeWidth={2} />}
            <circle cx={12} cy={6} r={4} fill={line.open ? 'var(--surface)' : colorOf(line, i)} stroke={colorOf(line, i)} strokeWidth={line.open ? 2 : 0} />
          </Key>
        ))}
        {reference && (
          <Key label={reference.label}>
            <line x1={0} x2={24} y1={6} y2={6} {...FENCE} />
          </Key>
        )}
      </div>

      <div ref={box}>
        <svg
          viewBox={`0 0 ${W} ${H}`}
          role="img"
          aria-label={`${label}. ${spoken}`}
          className="w-full h-auto block"
          onPointerMove={point}
          onPointerDown={point}
          onPointerLeave={() => setPointed(null)}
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
              {labelFits(i, years.length, plotWidth) ? year : ''}
            </text>
          ))}
          {reference && (
            <line x1={PAD.left} x2={W - PAD.right} y1={y(reference.value)} y2={y(reference.value)} {...FENCE} />
          )}
          {pointed !== null && <line x1={x(pointed)} x2={x(pointed)} y1={PAD.top} y2={H - PAD.bottom} stroke="var(--line-strong)" />}
          {lines.map((line, i) =>
            line.open
              ? null
              : pieces(line).map((piece) => (
                  <polyline
                    key={`${line.label} ${piece[0]!.year}`}
                    points={piece.map((p) => `${x(p.year)},${y(p.value)}`).join(' ')}
                    fill="none"
                    stroke={colorOf(line, i)}
                    strokeWidth={2}
                    strokeLinejoin="round"
                  />
                )),
          )}
          {lines.map((line, i) => {
            const points = line.points.filter((p): p is typeof p & { value: number } => p.value !== null);
            return points.map((p) => {
              // The lower of two numbers goes under its dot, clear of the other line.
              const under = inYear(p.year).some((other) => other.line !== line && (other.point.value ?? 0) > p.value);
              return (
                <g key={`${line.label} ${p.year}`}>
                  <Dot line={line} color={colorOf(line, i)} x={x(p.year)} y={y(p.value)} />
                  {labelFits(years.indexOf(p.year), years.length, plotWidth, LABEL_WIDTH) && (
                    <text
                      // At the left edge the number starts at its dot, clear of the axis.
                      x={x(p.year) - (p.year === firstYear ? DOT : 0)}
                      y={y(p.value) + (under ? 21 : -11)}
                      textAnchor={p.year === firstYear ? 'start' : 'middle'}
                      fontSize="12.5"
                      fontWeight="600"
                      fontFamily={MONO}
                      fill="var(--ink)"
                      stroke="var(--surface)"
                      strokeWidth={4}
                      paintOrder="stroke"
                    >
                      {`${Math.round(p.value * 100)}%`}
                    </text>
                  )}
                </g>
              );
            });
          })}
        </svg>
      </div>

      <div className="min-h-[24px] mt-1 text-[13px] text-[var(--ink-soft)]">
        {pointed === null ? (
          'Point at a year to see more about it.'
        ) : (
          <ul className="list-none m-0 p-0 flex flex-wrap gap-x-5 gap-y-1">
            <li className="font-mono-data font-semibold text-[var(--ink)]">{pointed}</li>
            {inYear(pointed).map(({ line, point: p }) => (
              <li key={line.label}>
                <strong className="font-mono-data text-[var(--ink)]">{shown(p.value)}</strong> {line.label} ({p.detail})
              </li>
            ))}
            {inYear(pointed).length === 0 && <li>No number for this year</li>}
          </ul>
        )}
      </div>

      {showTable && (
        <div className="table-scroll mt-4" tabIndex={0} role="region" aria-label={`Data table: ${label}`}>
          <SortableTable
            columns={[
              { label: 'Year', value: (year: number) => year },
              ...lines.map((line) => ({ label: line.label, value: (year: number) => line.points.find((p) => p.year === year)?.value ?? null })),
            ]}
            rows={years}
            initialSort={{ key: 'Year', dir: 'asc' }}
          >
            {(year) => (
              <tr key={year}>
                <td className="font-mono-data font-medium">{year}</td>
                {lines.map((line) => {
                  const p = line.points.find((q) => q.year === year);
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

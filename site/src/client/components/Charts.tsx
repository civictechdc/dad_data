import React, { useState } from 'react';
import { Link } from 'react-router-dom';
import type {
  MeasureUnit,
  PeerStatus,
  StateMultiplesSection,
  StateReportingBar,
  StateTileDatum,
  TimeSeriesPoint,
} from '../../server/types';
import { formatMeasureValue } from '../../server/analytics';
import { chartHeight, labelFits, logTicks, rangeTicks, useChartWidth, zeroAxis } from '../chart-scale';
import { SortableTable } from './SortableTable';
import { percent } from '../../percent';

/** A mark on an axis, with only the decimals that its step needs. */
export function formatTick(v: number, unit: string): string {
  const trim = (n: number) => String(Number(n.toFixed(2)));
  if (unit === 'percent' || unit === 'score') return `${trim(v * 100)}%`;
  if (unit === 'points') return trim(v * 100);
  if (unit === 'minutes') return `${trim(v)}m`;
  if (unit === 'dollars') return `$${v.toLocaleString('en-US')}`;
  return Number(v.toFixed(2)).toLocaleString('en-US');
}

export const formatPartialCoverageLabel = (share: number | null | undefined): string | null =>
  Number.isFinite(share) ? `Covers ~${Math.round(share! * 100)}% of voters` : null;
const PARTIAL_LEGEND = 'Covers only part of the voters';

// ============================================================================
// 1) BandChart — Place time series against shaded peer IQR band
// ============================================================================
export function BandChart({
  series,
  placeLabel,
  peerLabel,
  unit,
  showTable,
}: {
  series: TimeSeriesPoint[];
  placeLabel: string;
  peerLabel: string;
  unit: MeasureUnit;
  showTable: boolean;
}) {
  const [box, W] = useChartWidth(680);
  const valid = series.filter((s) => s.value !== null || s.peerMedian !== null);
  if (valid.length === 0) {
    return (
      <div className="dd-card p-6 text-[14px] text-[var(--ink-muted)]">
        No multi-year comparison series was reported for this measure.
      </div>
    );
  }

  const H = chartHeight(W);
  const padL = 56;
  const padR = 24;
  const padT = 20;
  const padB = 38;

  const allVals: number[] = [];
  for (const pt of valid) {
    if (pt.value !== null) allVals.push(pt.value);
    if (pt.peerMedian !== null) allVals.push(pt.peerMedian);
    if (pt.peerP25 !== null) allVals.push(pt.peerP25);
    if (pt.peerP75 !== null) allVals.push(pt.peerP75);
  }
  const { max: maxY, ticks } = zeroAxis(Math.max(...allVals, 0.01), unit);
  const minY = 0;

  const xPos = (i: number) =>
    valid.length === 1 ? (padL + W - padR) / 2 : padL + (i / (valid.length - 1)) * (W - padL - padR);
  const yPos = (v: number) => padT + (1 - (v - minY) / (maxY - minY)) * (H - padT - padB);

  // Shaded IQR polygon
  const bandPts = valid
    .map((pt, i) => ({ i, p25: pt.peerP25, p75: pt.peerP75 }))
    .filter((p) => p.p25 !== null && p.p75 !== null);
  const bandPath =
    bandPts.length >= 2
      ? [
          `M ${xPos(bandPts[0]!.i)} ${yPos(bandPts[0]!.p75!)}`,
          ...bandPts.slice(1).map((p) => `L ${xPos(p.i)} ${yPos(p.p75!)}`),
          ...bandPts
            .slice()
            .reverse()
            .map((p) => `L ${xPos(p.i)} ${yPos(p.p25!)}`),
          'Z',
        ].join(' ')
      : '';

  const peerLine = valid
    .map((pt, i) => (pt.peerMedian !== null ? `${xPos(i)},${yPos(pt.peerMedian)}` : null))
    .filter(Boolean)
    .join(' ');

  const placeLine = valid
    .map((pt, i) => (pt.value !== null ? `${xPos(i)},${yPos(pt.value)}` : null))
    .filter(Boolean)
    .join(' ');
  const hasPartial = valid.some((pt) => pt.partialCoverage !== null && pt.partialCoverage !== undefined);

  return (
    <div className="dd-card p-5">
      <div className="flex flex-wrap items-center gap-5 mb-3 text-[13px] text-[var(--ink-soft)]">
        <span className="inline-flex items-center gap-2 font-medium text-[var(--ink)]">
          <span className="inline-block w-4 h-[3px] bg-[var(--orange)] rounded" aria-hidden="true" />
          {placeLabel}
        </span>
        {peerLine && (
          <span className="inline-flex items-center gap-2">
            <span className="inline-block w-4 h-0 border-t-2 border-dashed border-[var(--ink-muted)]" aria-hidden="true" />
            Typical ({peerLabel})
          </span>
        )}
        {bandPath && (
          <span className="inline-flex items-center gap-2">
            <span className="inline-block w-4 h-3 rounded-xs bg-[var(--paper-sunk)] border border-[var(--line-strong)]" aria-hidden="true" />
            Where the middle half fall
          </span>
        )}
        {hasPartial && (
          <span className="inline-flex items-center gap-2 text-[var(--orange-deep)]">
            <span className="inline-block w-3 h-3 rounded-full border-2 border-dashed border-[var(--orange)]" aria-hidden="true" />
            {PARTIAL_LEGEND}
          </span>
        )}
      </div>

      <div ref={box}>
      <svg
        viewBox={`0 0 ${W} ${H}`}
        role="img"
        aria-label={
          peerLine
            ? `Line chart comparing ${placeLabel} against ${peerLabel} from ${valid[0]!.year} to ${valid[valid.length - 1]!.year}`
            : `Line chart showing ${placeLabel} from ${valid[0]!.year} to ${valid[valid.length - 1]!.year}`
        }
        className="w-full h-auto block"
      >
        {ticks.map((t, idx) => (
          <g key={idx}>
            <line
              x1={padL}
              y1={yPos(t)}
              x2={W - padR}
              y2={yPos(t)}
              stroke="#e5e1d7"
              strokeWidth="1"
            />
            <text
              x={padL - 8}
              y={yPos(t) + 4}
              textAnchor="end"
              fontSize="12"
              fontFamily="IBM Plex Mono, monospace"
              fill="#5b5f68"
            >
              {formatTick(t, unit)}
            </text>
          </g>
        ))}

        {bandPath && <path d={bandPath} fill="#e5e1d7" opacity="0.7" />}

        {peerLine && (
          <polyline
            points={peerLine}
            fill="none"
            stroke="#5b5f68"
            strokeWidth="2"
            strokeDasharray="5 4"
          />
        )}

        {placeLine && (
          <polyline points={placeLine} fill="none" stroke="#c2410c" strokeWidth="3" />
        )}

        {valid.map((pt, i) => (
          <g key={pt.year}>
            {labelFits(i, valid.length, W - padL - padR) && (
              <text
                x={xPos(i)}
                y={H - 12}
                textAnchor="middle"
                fontSize="12"
                fontFamily="IBM Plex Mono, monospace"
                fill="#3a3d45"
              >
                {pt.year}
              </text>
            )}
            {pt.value !== null && (
              <>
                {pt.partialCoverage !== null && pt.partialCoverage !== undefined && (
                  <circle
                    cx={xPos(i)}
                    cy={yPos(pt.value)}
                    r={i === valid.length - 1 ? 8.5 : 7}
                    fill="none"
                    stroke="#c2410c"
                    strokeWidth="1.5"
                    strokeDasharray="2 2"
                  />
                )}
                <circle
                  cx={xPos(i)}
                  cy={yPos(pt.value)}
                  r={i === valid.length - 1 ? 5.5 : 4}
                  fill="#c2410c"
                  stroke="#ffffff"
                  strokeWidth="1.5"
                >
                  {pt.partialCoverage !== null && pt.partialCoverage !== undefined && (
                    <title>{pt.coverageNote ?? formatPartialCoverageLabel(pt.partialCoverage)}</title>
                  )}
                </circle>
              </>
            )}
          </g>
        ))}
      </svg>
      </div>

      {showTable && (
        <div className="table-scroll mt-4" tabIndex={0} role="region" aria-label={`Data table for ${placeLabel}`}>
          <SortableTable
            columns={[
              { label: 'Year', value: (p) => p.year },
              { key: 'place', label: placeLabel, value: (p) => p.value },
              { label: 'Typical', value: (p) => p.peerMedian },
              { label: 'Middle half', value: (p) => p.peerP25 },
              { label: 'Counts', value: (p) => (p.denominator ? (p.numerator ?? null) : null) },
            ]}
            rows={valid}
            initialSort={{ key: 'Year', dir: 'asc' }}
            caption={
              <>
                Year-by-year values for {placeLabel} compared with {peerLabel}
              </>
            }
          >
            {(pt) => (
              <tr key={pt.year}>
                <td className="font-mono-data font-medium">{pt.year}</td>
                <td className="font-mono-data font-semibold text-[var(--orange-deep)]">
                  {pt.value !== null ? formatMeasureValue(pt.value, unit) : 'No usable number'}
                  {pt.partialCoverage !== null && pt.partialCoverage !== undefined && (
                    <span className="block text-[12px] font-normal text-[var(--ink-muted)]">
                      {formatPartialCoverageLabel(pt.partialCoverage)}
                    </span>
                  )}
                </td>
                <td className="font-mono-data">
                  {pt.peerMedian !== null ? formatMeasureValue(pt.peerMedian, unit) : '—'}
                </td>
                <td className="font-mono-data text-[var(--ink-muted)]">
                  {pt.peerP25 !== null && pt.peerP75 !== null
                    ? `${formatMeasureValue(pt.peerP25, unit)} – ${formatMeasureValue(pt.peerP75, unit)}`
                    : '—'}
                </td>
                <td className="font-mono-data text-[var(--ink-muted)]">
                  {pt.numerator !== null && pt.numerator !== undefined && pt.denominator
                    ? `${pt.numerator.toLocaleString('en-US')} / ${pt.denominator.toLocaleString('en-US')}`
                    : '—'}
                </td>
              </tr>
            )}
          </SortableTable>
        </div>
      )}
    </div>
  );
}

// ============================================================================
// 2) BeforeAfterChart — Two state groups across a policy event year
// ============================================================================
export function BeforeAfterChart({
  groupALabel,
  groupBLabel,
  eventYear,
  eventLabel,
  points,
  unit,
  showTable,
}: {
  groupALabel: string;
  groupBLabel: string;
  eventYear: number;
  eventLabel: string;
  points: Array<{
    year: number;
    groupA: number | null;
    groupB: number | null;
    groupACount: number;
    groupBCount: number;
  }>;
  unit: MeasureUnit;
  showTable: boolean;
}) {
  const [box, W] = useChartWidth(680);
  const H = chartHeight(W);
  const padL = 56;
  const padR = 24;
  const padT = 26;
  const padB = 38;

  const vals = points.flatMap((p) => [p.groupA, p.groupB]).filter((v): v is number => v !== null);
  const { max: maxY, ticks } = zeroAxis(Math.max(...vals, 0.05), unit);
  const minYear = points[0]?.year ?? eventYear;
  const maxYear = points[points.length - 1]?.year ?? eventYear;
  const xForYear = (yr: number) =>
    maxYear === minYear
      ? (padL + W - padR) / 2
      : padL + ((yr - minYear) / (maxYear - minYear)) * (W - padL - padR);
  const yPos = (v: number) => padT + (1 - v / maxY) * (H - padT - padB);

  const lineA = points
    .filter((p) => p.groupA !== null)
    .map((p) => `${xForYear(p.year)},${yPos(p.groupA!)}`)
    .join(' ');
  const lineB = points
    .filter((p) => p.groupB !== null)
    .map((p) => `${xForYear(p.year)},${yPos(p.groupB!)}`)
    .join(' ');

  return (
    <div className="dd-card p-5">
      <div className="flex flex-wrap items-center gap-5 mb-3 text-[13px] text-[var(--ink-soft)]">
        <span className="inline-flex items-center gap-2 font-medium text-[var(--ink)]">
          <span className="inline-block w-4 h-[3px] bg-[var(--orange)] rounded" aria-hidden="true" />
          {groupALabel}
        </span>
        <span className="inline-flex items-center gap-2 font-medium text-[var(--ink)]">
          <span className="inline-block w-4 h-[3px] bg-[var(--blue)] rounded" aria-hidden="true" />
          {groupBLabel}
        </span>
        <span className="inline-flex items-center gap-2 text-[var(--ink-muted)]">
          <span className="inline-block w-0 h-3.5 border-l-2 border-dashed border-[var(--ink)]" aria-hidden="true" />
          {eventLabel}
        </span>
      </div>

      <div ref={box}>
      <svg
        viewBox={`0 0 ${W} ${H}`}
        role="img"
        aria-label={`Before and after comparison chart of ${groupALabel} versus ${groupBLabel}`}
        className="w-full h-auto block"
      >
        {ticks.map((t, idx) => (
          <g key={idx}>
            <line x1={padL} y1={yPos(t)} x2={W - padR} y2={yPos(t)} stroke="#e5e1d7" strokeWidth="1" />
            <text
              x={padL - 8}
              y={yPos(t) + 4}
              textAnchor="end"
              fontSize="12"
              fontFamily="IBM Plex Mono, monospace"
              fill="#5b5f68"
            >
              {formatTick(t, unit)}
            </text>
          </g>
        ))}

        {/* Event marker */}
        <line
          x1={xForYear(eventYear)}
          y1={padT - 6}
          x2={xForYear(eventYear)}
          y2={H - padB}
          stroke="#16181d"
          strokeWidth="1.5"
          strokeDasharray="4 4"
        />
        <text
          x={xForYear(eventYear) - 6}
          y={padT + 2}
          textAnchor="end"
          fontSize="12"
          fontFamily="IBM Plex Mono, monospace"
          fill="#16181d"
        >
          {eventYear}
        </text>

        <polyline points={lineB} fill="none" stroke="#1d4ed8" strokeWidth="2.8" />
        <polyline points={lineA} fill="none" stroke="#c2410c" strokeWidth="3" />

        {points.map((p, i) => (
          <g key={p.year}>
            {labelFits(i, points.length, W - padL - padR) && (
              <text
                x={xForYear(p.year)}
                y={H - 12}
                textAnchor="middle"
                fontSize="12"
                fontFamily="IBM Plex Mono, monospace"
                fill="#3a3d45"
              >
                {p.year}
              </text>
            )}
            {p.groupB !== null && (
              <circle cx={xForYear(p.year)} cy={yPos(p.groupB)} r="4" fill="#1d4ed8" stroke="#fff" strokeWidth="1.5" />
            )}
            {p.groupA !== null && (
              <circle cx={xForYear(p.year)} cy={yPos(p.groupA)} r="4.5" fill="#c2410c" stroke="#fff" strokeWidth="1.5" />
            )}
          </g>
        ))}
      </svg>
      </div>

      {showTable && (
        <div className="table-scroll mt-4" tabIndex={0} role="region" aria-label="Group comparison table">
          <SortableTable
            columns={[
              { label: 'Year', value: (p) => p.year },
              { key: 'a', label: groupALabel, value: (p) => p.groupA },
              { key: 'b', label: groupBLabel, value: (p) => p.groupB },
              { label: 'States reporting', value: (p) => p.groupACount + p.groupBCount },
            ]}
            rows={points}
            initialSort={{ key: 'Year', dir: 'asc' }}
            caption={
              <>
                Median values by election year for {groupALabel} and {groupBLabel}
              </>
            }
          >
            {(p) => (
              <tr key={p.year}>
                <td className="font-mono-data font-medium">{p.year}</td>
                <td className="font-mono-data font-semibold text-[var(--orange-deep)]">
                  {p.groupA !== null ? formatMeasureValue(p.groupA, unit) : 'No usable number'}
                </td>
                <td className="font-mono-data font-semibold text-[var(--blue-deep)]">
                  {p.groupB !== null ? formatMeasureValue(p.groupB, unit) : 'No usable number'}
                </td>
                <td className="font-mono-data text-[var(--ink-muted)]">
                  {p.groupACount} / {p.groupBCount}
                </td>
              </tr>
            )}
          </SortableTable>
        </div>
      )}
    </div>
  );
}

// ============================================================================
// 3) StateTileMap — Accessible 50-state + DC cartogram with "Show as a list"
// ============================================================================
const US_TILE_GRID: Array<{ abbr: string; col: number; row: number }> = [
  { abbr: 'AK', col: 1, row: 1 }, { abbr: 'ME', col: 11, row: 1 },
  { abbr: 'VT', col: 10, row: 2 }, { abbr: 'NH', col: 11, row: 2 },
  { abbr: 'WA', col: 1, row: 3 }, { abbr: 'ID', col: 2, row: 3 }, { abbr: 'MT', col: 3, row: 3 }, { abbr: 'ND', col: 4, row: 3 }, { abbr: 'MN', col: 5, row: 3 }, { abbr: 'IL', col: 6, row: 3 }, { abbr: 'WI', col: 7, row: 3 }, { abbr: 'MI', col: 8, row: 3 }, { abbr: 'NY', col: 9, row: 3 }, { abbr: 'MA', col: 10, row: 3 }, { abbr: 'RI', col: 11, row: 3 },
  { abbr: 'OR', col: 1, row: 4 }, { abbr: 'NV', col: 2, row: 4 }, { abbr: 'WY', col: 3, row: 4 }, { abbr: 'SD', col: 4, row: 4 }, { abbr: 'IA', col: 5, row: 4 }, { abbr: 'IN', col: 6, row: 4 }, { abbr: 'OH', col: 7, row: 4 }, { abbr: 'PA', col: 8, row: 4 }, { abbr: 'NJ', col: 9, row: 4 }, { abbr: 'CT', col: 10, row: 4 },
  { abbr: 'CA', col: 1, row: 5 }, { abbr: 'UT', col: 2, row: 5 }, { abbr: 'CO', col: 3, row: 5 }, { abbr: 'NE', col: 4, row: 5 }, { abbr: 'MO', col: 5, row: 5 }, { abbr: 'KY', col: 6, row: 5 }, { abbr: 'WV', col: 7, row: 5 }, { abbr: 'VA', col: 8, row: 5 }, { abbr: 'MD', col: 9, row: 5 }, { abbr: 'DE', col: 10, row: 5 },
  { abbr: 'AZ', col: 2, row: 6 }, { abbr: 'NM', col: 3, row: 6 }, { abbr: 'KS', col: 4, row: 6 }, { abbr: 'AR', col: 5, row: 6 }, { abbr: 'TN', col: 6, row: 6 }, { abbr: 'NC', col: 7, row: 6 }, { abbr: 'SC', col: 8, row: 6 }, { abbr: 'DC', col: 9, row: 6 },
  { abbr: 'OK', col: 4, row: 7 }, { abbr: 'LA', col: 5, row: 7 }, { abbr: 'MS', col: 6, row: 7 }, { abbr: 'AL', col: 7, row: 7 }, { abbr: 'GA', col: 8, row: 7 },
  { abbr: 'HI', col: 1, row: 8 }, { abbr: 'TX', col: 4, row: 8 }, { abbr: 'FL', col: 9, row: 8 },
];

/** Missing data is hatched, so that it never looks like a low value. */
const HATCH = 'repeating-linear-gradient(135deg, transparent 0 4px, rgb(91 95 104 / 0.22) 4px 5px)';

/** Text on every color has a contrast of at least 4.5 to 1. */
const LEVEL_STYLES: Record<number, { bg: string; fg: string; border: string; hatch?: string }> = {
  0: { bg: 'var(--paper)', fg: 'var(--ink-soft)', border: '1.5px dashed var(--ink-muted)', hatch: HATCH },
  1: { bg: '#ede9df', fg: 'var(--ink)', border: '1px solid var(--line-strong)' },
  2: { bg: '#fed7aa', fg: '#431407', border: '1px solid #f5b97d' },
  3: { bg: 'var(--orange)', fg: '#ffffff', border: '1px solid var(--orange-deep)' },
  4: { bg: '#7c2d12', fg: '#ffffff', border: '1px solid #5f210c' },
};

function coverageNote(s: StateTileDatum): string {
  return s.partialCoverage ? `, from offices with ${Math.round(s.partialCoverage * 100)}% of its voters` : '';
}

export function StateTileMap({
  states,
  legend,
  measureLabel,
  header,
  note,
  year,
  bare = false,
}: {
  states: StateTileDatum[];
  legend?: Array<{ level: number; label: string }>;
  measureLabel: string;
  /** Replaces the measure's name at the top, for example with a menu of measures. */
  header?: React.ReactNode;
  /** What the measure counts, in a sentence or two. */
  note?: string;
  /** Keeps the reader in this year when they open a state. */
  year?: number;
  /** Leaves out the card. */
  bare?: boolean;
}) {
  const [asList, setAsList] = useState(false);
  const pagePath = (abbr: string) => `/places/${abbr.toLowerCase()}${year ? `?year=${year}` : ''}`;
  const [pointedAt, setPointedAt] = useState<string | null>(null);
  const byAbbr = new Map(states.map((s) => [s.stateAbbr, s]));
  const hovered = pointedAt ? byAbbr.get(pointedAt) : undefined;
  const hasPartial = states.some((s) => s.partialCoverage !== null && s.partialCoverage !== undefined);

  return (
    <div className={bare ? 'state-map-fit' : 'dd-card p-3 sm:p-5 state-map-fit'}>
      <div className="flex flex-wrap items-center justify-between gap-3 mb-4">
        {header ?? (
          <div>
            <p className="eyebrow m-0 mb-1">50 states and D.C.</p>
            <h3 className="font-serif text-[20px] font-semibold m-0 text-[var(--ink)]">{measureLabel}</h3>
          </div>
        )}
        <button
          type="button"
          onClick={() => setAsList((v) => !v)}
          aria-pressed={asList}
          className="dd-btn dd-btn-secondary"
        >
          {asList ? 'Show as a map' : 'Show as a list'}
        </button>
      </div>

      {note && <p className="mt-0 mb-3 text-[14px] text-[var(--ink-soft)]">{note}</p>}

      {((legend && legend.length > 0) || hasPartial) && !asList && (
        <div className="flex flex-wrap items-center gap-3 mb-4 text-[12px] font-mono-data text-[var(--ink-soft)]">
          {(legend ?? []).map((item) => {
            const st = LEVEL_STYLES[item.level] ?? LEVEL_STYLES[0]!;
            return (
              <span key={item.level} className="inline-flex items-center gap-1.5">
                <span
                  className="inline-block w-3.5 h-3.5 rounded-[2px]"
                  style={{ backgroundColor: st.bg, backgroundImage: st.hatch, border: st.border }}
                  aria-hidden="true"
                />
                {item.label}
              </span>
            );
          })}
          {hasPartial && (
            <span className="inline-flex items-center gap-1.5">
              <span
                className="inline-flex items-center justify-center w-3.5 h-3.5 rounded-[2px] text-[10px] font-bold leading-none text-[var(--orange-deep)]"
                style={{ backgroundColor: 'var(--paper)', border: '1.5px dashed var(--orange-deep)' }}
                aria-hidden="true"
              >
                *
              </span>
              * {PARTIAL_LEGEND}
            </span>
          )}
        </div>
      )}

      {!asList ? (
        <>
          <div className="min-h-[24px] mb-3 text-[13px] font-mono-data text-[var(--ink-soft)]" aria-live="polite">
            {hovered ? (
              <span>
                <strong>{hovered.stateName}</strong>: {hovered.formattedValue}
                {hovered.value !== null && ` (${hovered.statusLabel})`}
                {coverageNote(hovered)}
              </span>
            ) : (
              <span>
                Select a state to see its page.
                <span className="state-map-hint"> For the numbers, show it as a list.</span>
              </span>
            )}
          </div>

          <div>
            <div
              className="grid gap-[3px] sm:gap-1.5"
              style={{ gridTemplateColumns: 'repeat(11, minmax(0, 1fr))' }}
            >
              {US_TILE_GRID.map((cell) => {
                const datum = byAbbr.get(cell.abbr);
                const level = datum?.level ?? 0;
                const st = LEVEL_STYLES[level] ?? LEVEL_STYLES[0]!;
                const isPartial = datum?.partialCoverage !== null && datum?.partialCoverage !== undefined;
                const partialBorder = level >= 3 ? '2px dashed #ffffff' : '2px dashed var(--orange-deep)';
                return (
                  <Link
                    key={cell.abbr}
                    to={pagePath(cell.abbr)}
                    onMouseEnter={() => setPointedAt(cell.abbr)}
                    onFocus={() => setPointedAt(cell.abbr)}
                    onMouseLeave={() => setPointedAt(null)}
                    onBlur={() => setPointedAt(null)}
                    title={isPartial && datum ? coverageNote(datum).replace(/^, /, '') : undefined}
                    aria-label={`${cell.abbr}${isPartial ? '*' : ''} ${datum?.value !== null && datum ? `${datum.formattedValue.replace(' per 1,000', '')} — ${datum.stateName}${datum.formattedValue.includes(' per 1,000') ? `, ${datum.formattedValue}` : ''}${datum.usesUnusual ? ` (${datum.statusLabel})` : ''}${coverageNote(datum)}` : `— ${datum?.stateName ?? cell.abbr}: ${datum?.formattedValue ?? 'No usable number'}${datum ? coverageNote(datum) : ''}`}`}
                    className="flex flex-col items-center justify-center min-h-[46px] rounded-[4px] no-underline state-tile transition-transform hover:scale-[1.04]"
                    style={{
                      gridColumn: cell.col,
                      gridRow: cell.row,
                      backgroundColor: st.bg,
                      backgroundImage: st.hatch,
                      color: st.fg,
                      border: isPartial ? partialBorder : st.border,
                    }}
                  >
                    <span className="font-mono-data text-[13px] font-semibold leading-none">
                      {cell.abbr}
                      {isPartial ? '*' : ''}
                    </span>{' '}
                    <span className="state-tile-value font-mono-data text-[12px] tracking-tighter leading-tight">
                      {datum?.value !== null && datum ? datum.formattedValue.replace(' per 1,000', '') : '—'}
                    </span>
                  </Link>
                );
              })}
            </div>
          </div>
        </>
      ) : (
        <div
          className={`table-scroll${bare ? ' max-h-[440px] overflow-y-auto' : ''}`}
          tabIndex={0}
          role="region"
          aria-label={`State list for ${measureLabel}`}
        >
          <SortableTable
            columns={[
              { label: 'State', value: (s) => s.stateName },
              { key: 'value', label: measureLabel, value: (s) => s.value },
              ...(bare
                ? []
                : [
                    { label: states.some((s) => s.level > 1) ? 'Compared with other states' : states.every((s) => s.level === 0) ? 'Status' : 'Availability', value: (s: StateTileDatum) => s.level || null },
                    { label: 'Reporting score', value: (s: StateTileDatum) => s.reportingPct ?? null },
                  ]),
            ]}
            rows={states}
            initialSort={states.some((s) => s.level > 1) ? { key: 'value', dir: 'desc' } : { key: 'State', dir: 'asc' }}
          >
            {(s) => (
              <tr key={s.stateAbbr}>
                <td>
                  <Link
                    to={pagePath(s.stateAbbr)}
                    className="font-medium text-[var(--blue)] hover:underline"
                  >
                    {s.stateName} ({s.stateAbbr})
                  </Link>
                </td>
                <td className="font-mono-data font-semibold">
                  {s.formattedValue}
                  {s.partialCoverage ? (
                    <span className="font-normal text-[12px] text-[var(--orange-deep)]">{coverageNote(s)}</span>
                  ) : null}
                </td>
                {!bare && <td className="font-mono-data text-[12px] text-[var(--ink-muted)]">{s.statusLabel}</td>}
                {!bare && (
                  <td className="font-mono-data">
                    {s.reportingPct !== null && s.reportingPct !== undefined ? percent(s.reportingPct) : '—'}
                  </td>
                )}
              </tr>
            )}
          </SortableTable>
        </div>
      )}
    </div>
  );
}

// ============================================================================
// 4) ReportingBarsChart — 51-state reporting completeness bar strip
// ============================================================================
function BarState({ bar }: { bar: StateReportingBar }) {
  return (
    <Link to={`/places/${bar.stateAbbr.toLowerCase()}`} className="text-[var(--blue)] underline">
      {bar.stateName}
    </Link>
  );
}

export function ReportingBarsChart({
  bars,
  lowPct,
  highPct,
  showTable = false,
}: {
  bars: StateReportingBar[];
  lowPct: number;
  highPct: number;
  showTable?: boolean;
}) {
  const [active, setActive] = useState<StateReportingBar | null>(null);

  return (
    <div className="dd-card p-5">
      <div className="flex flex-wrap items-center justify-between gap-3 mb-3">
        <div className="flex flex-wrap items-center gap-4 text-[12px] font-mono-data text-[var(--ink-soft)]">
          <span className="inline-flex items-center gap-1.5">
            <span className="w-3 h-3 rounded-xs bg-[var(--ink)] inline-block" aria-hidden="true" />
            {highPct}% or more answered
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="w-3 h-3 rounded-xs bg-[var(--blue)] inline-block" aria-hidden="true" />
            {lowPct}% to {highPct}%
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="w-3 h-3 rounded-xs bg-[var(--orange)] inline-block" aria-hidden="true" />
            Below {lowPct}%
          </span>
        </div>
        <div className="font-mono-data text-[13px] text-[var(--ink)] min-h-[20px]" aria-live="polite">
          {active ? (
            <>
              <strong>{active.stateName}</strong>: {percent(active.reportedPct / 100, 1)} answered ({percent(active.notAvailablePct / 100, 1)} marked “not available”
              {active.notApplicablePct !== undefined && active.notApplicablePct > 0
                ? `; ${percent(active.notApplicablePct / 100, 1)} of asked items marked “does not apply”, excluded from score`
                : ''}
              )
            </>
          ) : (
            <span className="text-[var(--ink-muted)]">Select a bar to see the state</span>
          )}
        </div>
      </div>

      <div className="overflow-x-auto pb-2">
        <div className="flex items-end gap-[3px] min-w-[660px] h-[165px] pt-4 border-b border-[var(--line-strong)]">
          {bars.map((b) => {
            const color =
              b.reportedPct >= highPct
                ? 'var(--ink)'
                : b.reportedPct >= lowPct
                  ? 'var(--blue)'
                  : 'var(--orange)';
            return (
              <Link
                key={b.stateAbbr}
                to={`/places/${b.stateAbbr.toLowerCase()}`}
                onMouseEnter={() => setActive(b)}
                onFocus={() => setActive(b)}
                onMouseLeave={() => setActive(null)}
                aria-label={`${b.stateName}: ${percent(b.reportedPct / 100, 1)} of questions answered`}
                className="flex-1 flex flex-col items-center justify-end h-full group no-underline min-w-[11px]"
              >
                <div
                  className="w-full rounded-t-[2px] transition-opacity group-hover:opacity-80"
                  style={{
                    height: `${Math.max(4, Math.min(100, b.reportedPct))}%`,
                    backgroundColor: color,
                  }}
                />
              </Link>
            );
          })}
        </div>
        <div className="flex justify-between font-mono-data text-[12px] text-[var(--ink-muted)] mt-2 min-w-[660px]">
          <span>Highest: {bars[0] && <BarState bar={bars[0]} />} ({percent((bars[0]?.reportedPct ?? 0) / 100)})</span>
          <span>50 states and D.C. sorted highest to lowest</span>
          <span>Lowest: {bars.length > 0 && <BarState bar={bars[bars.length - 1]!} />} ({percent((bars[bars.length - 1]?.reportedPct ?? 0) / 100)})</span>
        </div>
      </div>

      {showTable && (
        <div className="table-scroll mt-4" tabIndex={0} role="region" aria-label="Reporting score by state">
          <SortableTable
            columns={[
              { label: 'State', value: (b) => b.stateName },
              { label: 'Answered', value: (b) => b.reportedPct },
              { label: 'Marked “not available”', value: (b) => b.notAvailablePct },
              { label: 'Blank or not usable', value: (b) => b.blankPct },
              { label: 'Does not apply (excluded)', value: (b) => b.notApplicablePct ?? 0 },
              { label: 'Election offices', value: (b) => b.jurisdictions },
            ]}
            rows={bars}
            initialSort={{ key: 'Answered', dir: 'desc' }}
          >
            {(b) => (
              <tr key={b.stateAbbr}>
                <td>
                  <Link to={`/places/${b.stateAbbr.toLowerCase()}`} className="text-[var(--blue)] font-medium hover:underline">
                    {b.stateName} ({b.stateAbbr})
                  </Link>
                </td>
                <td className="font-mono-data font-semibold">{percent(b.reportedPct / 100, 1)}</td>
                <td className="font-mono-data">{percent(b.notAvailablePct / 100, 1)}</td>
                <td className="font-mono-data">{percent(b.blankPct / 100, 1)}</td>
                <td className="font-mono-data text-[var(--ink-muted)]">
                  {b.notApplicablePct !== undefined ? percent(b.notApplicablePct / 100, 1) : '—'}
                </td>
                <td className="font-mono-data">{b.jurisdictions.toLocaleString('en-US')}</td>
              </tr>
            )}
          </SortableTable>
        </div>
      )}
    </div>
  );
}

// ============================================================================
// 5) MeasureRangeBar — Visual peer-band dot plot for State & County rows
// ============================================================================
export const statusColor = (status: PeerStatus): string =>
  status === 'higher' ? 'var(--orange)' : status === 'lower' ? 'var(--blue)' : 'var(--ink)';

export function MeasureRangeBar({
  value,
  low,
  high,
  peerMedian,
  peerP25,
  peerP75,
  status,
  partialCoverage,
  coverageNote,
}: {
  value: number | null;
  low?: number | null;
  high?: number | null;
  peerMedian: number | null;
  peerP25: number | null;
  peerP75: number | null;
  status: PeerStatus;
  partialCoverage?: number | null;
  coverageNote?: string | null;
}) {
  const hasBounds = low != null && high != null;
  const hasValue = value !== null;
  if ((!hasValue && !hasBounds) || peerMedian === null || (status === 'no_comparison' && peerP25 === null && peerP75 === null)) {
    return (
      <div className="h-6 flex items-center">
        <div className="w-full h-2 rounded border border-dashed border-[var(--ink-muted)]" />
      </div>
    );
  }
  const minVal = Math.min(0, hasValue ? value : 0, hasBounds ? Math.min(low, high) : 0, peerP25 ?? peerMedian, peerMedian);
  const lo = minVal < 0 ? minVal * 1.15 : 0;
  const hi = Math.max(hasValue ? value : 0, hasBounds ? Math.max(low, high) : 0, peerP75 ?? peerMedian, peerMedian * 1.5, 0.001) * 1.15;
  const pctNum = (v: number) => Math.max(2, Math.min(98, ((v - lo) / Math.max(hi - lo, 0.001)) * 100));
  const pct = (v: number) => `${pctNum(v)}%`;
  const dotColor = statusColor(status);
  const isPartial = partialCoverage !== null && partialCoverage !== undefined;

  const boundLo = hasBounds ? Math.min(low, high) : null;
  const boundHi = hasBounds ? Math.max(low, high) : null;

  return (
    <div
      className="relative h-6 flex items-center"
      aria-hidden="true"
      title={isPartial ? (coverageNote ?? formatPartialCoverageLabel(partialCoverage) ?? undefined) : undefined}
    >
      <div className="w-full h-1.5 rounded bg-[var(--paper-sunk)] relative">
        {peerP25 !== null && peerP75 !== null && (
          <div
            className="absolute top-0 bottom-0 rounded bg-[#d5d0c3]"
            style={{
              left: pct(peerP25),
              width: `max(6px, calc(${pct(peerP75)} - ${pct(peerP25)}))`,
            }}
          />
        )}
        <div
          className="absolute -top-1 w-[2px] h-3.5 bg-[var(--ink-muted)]"
          style={{ left: pct(peerMedian) }}
        />
        {boundLo !== null && boundHi !== null && (
          <>
            <div
              data-testid="manski-range-bar"
              className="absolute top-1/2 -translate-y-1/2 h-2 rounded-full opacity-80"
              style={{
                left: pct(boundLo),
                width: `max(6px, ${Math.abs(pctNum(boundHi) - pctNum(boundLo))}%)`,
                backgroundColor: dotColor,
              }}
            />
            <div
              className="absolute top-1/2 -translate-y-1/2 w-[2px] h-3.5 rounded-full"
              style={{ left: pct(boundLo), backgroundColor: dotColor }}
            />
            <div
              className="absolute top-1/2 -translate-y-1/2 w-[2px] h-3.5 rounded-full"
              style={{ left: pct(boundHi), backgroundColor: dotColor }}
            />
          </>
        )}
        {hasValue && (
          <>
            {isPartial && (
              <div
                className="absolute top-1/2 -translate-y-1/2 -translate-x-1/2 w-5 h-5 rounded-full border border-dashed border-[var(--orange-deep)]"
                style={{ left: pct(value) }}
              />
            )}
            <div
              className="absolute top-1/2 -translate-y-1/2 -translate-x-1/2 w-3.5 h-3.5 rounded-full border-2 border-white shadow-xs"
              style={{ left: pct(value), backgroundColor: dotColor }}
            />
          </>
        )}
      </div>
    </div>
  );
}

// ============================================================================
// 6) ScatterPlot — Explore the Data interactive SVG scatter plot
// ============================================================================
export function ScatterPlot({
  points,
  xLabel,
  yLabel,
  yUnit,
  xUnit,
  pagePath,
}: {
  points: Array<{
    id: string;
    name: string;
    stateAbbr: string;
    countyFips: string | null;
    x: number;
    y: number;
    status: PeerStatus;
    size: number;
    partialCoverage?: number | null;
  }>;
  xLabel: string;
  yLabel: string;
  yUnit: MeasureUnit;
  xUnit: MeasureUnit | 'log10';
  pagePath: (point: { id: string; stateAbbr: string; countyFips: string | null }) => string;
}) {
  const [selected, setSelected] = useState<(typeof points)[number] | null>(null);
  const [box, W] = useChartWidth(720);
  if (points.length === 0) {
    return (
      <div className="dd-card p-8 text-center text-[var(--ink-muted)]">
        No places with reported values matched these filters.
      </div>
    );
  }

  const H = Math.max(300, chartHeight(W));
  const padL = 62;
  const padR = 38;
  const padT = 20;
  const padB = 46;

  const formatLog10Tick = (v: number): string => {
    const n = Math.round(10 ** v);
    if (n >= 1_000_000) return `${n / 1_000_000}M`;
    return n >= 1_000 ? `${n / 1_000}k` : String(n);
  };

  const xs = points.map((p) => p.x);
  const ys = points.map((p) => p.y);
  const minX = Math.min(...xs);
  const maxX = Math.max(...xs) || minX + 1;
  const minY = 0;
  const { max: maxY, ticks: yTicks } = zeroAxis(Math.max(...ys, 0.01), yUnit);

  const xPos = (v: number) =>
    maxX === minX ? (padL + W - padR) / 2 : padL + ((v - minX) / (maxX - minX)) * (W - padL - padR);
  const yPos = (v: number) => padT + (1 - (v - minY) / (maxY - minY)) * (H - padT - padB);

  const xTicks = xUnit === 'log10' ? logTicks(minX, maxX) : rangeTicks(minX, maxX);
  const hasPartial = points.some((pt) => pt.partialCoverage !== null && pt.partialCoverage !== undefined);

  return (
    <div className="dd-card p-5">
      <div className="flex flex-wrap items-center justify-between gap-2 mb-3 text-[13px]">
        <div className="flex flex-wrap items-center gap-4 font-mono-data text-[12px] text-[var(--ink-soft)]">
          <span className="inline-flex items-center gap-1.5">
            <span className="w-2.5 h-2.5 rounded-full bg-[var(--orange)] inline-block" aria-hidden="true" />
            Higher than most
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="w-2.5 h-2.5 rounded-full bg-[var(--ink-muted)] inline-block" aria-hidden="true" />
            Typical
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="w-2.5 h-2.5 rounded-full bg-[var(--blue)] inline-block" aria-hidden="true" />
            Lower than most
          </span>
          {hasPartial && (
            <span className="inline-flex items-center gap-1.5 text-[var(--orange-deep)]">
              <span className="w-3 h-3 rounded-full border border-dashed border-[var(--orange-deep)] inline-block" aria-hidden="true" />
              {PARTIAL_LEGEND}
            </span>
          )}
        </div>
        <div className="font-mono-data text-[12px]" aria-live="polite">
          {selected ? (
            <span>
              <Link to={pagePath(selected)} className="font-semibold text-[var(--blue)] underline">
                {selected.name}
              </Link>
              : {formatMeasureValue(selected.y, yUnit)}
              {selected.partialCoverage !== null && selected.partialCoverage !== undefined
                ? ` (${formatPartialCoverageLabel(selected.partialCoverage)})`
                : ''}
            </span>
          ) : (
            <span className="text-[var(--ink-muted)]">Select a point to see the place (or switch to Table view)</span>
          )}
        </div>
      </div>

      <div ref={box}>
      <svg
        viewBox={`0 0 ${W} ${H}`}
        role="img"
        aria-label={`Scatter plot of ${yLabel} versus ${xLabel}`}
        className="w-full h-auto block"
      >
        {yTicks.map((t, idx) => (
          <g key={idx}>
            <line x1={padL} y1={yPos(t)} x2={W - padR} y2={yPos(t)} stroke="#e5e1d7" strokeWidth="1" />
            <text x={padL - 8} y={yPos(t) + 4} textAnchor="end" fontSize="12" fontFamily="IBM Plex Mono, monospace" fill="#5b5f68">
              {formatTick(t, yUnit)}
            </text>
          </g>
        ))}

        {xTicks.map((t, idx) => (
          <text key={idx} x={xPos(t)} y={H - 22} textAnchor="middle" fontSize="12" fontFamily="IBM Plex Mono, monospace" fill="#5b5f68">
            {xUnit === 'log10' ? formatLog10Tick(t) : formatTick(t, xUnit)}
          </text>
        ))}

        <text x={(padL + W - padR) / 2} y={H - 4} textAnchor="middle" fontSize="12" fontFamily="Inter, sans-serif" fill="#3a3d45">
          {xLabel}
        </text>

        {points.map((pt) => {
          const fill =
            pt.status === 'higher'
              ? '#c2410c'
              : pt.status === 'lower'
                ? '#1d4ed8'
                : '#5b5f68';
          const isSel = selected?.id === pt.id;
          const isPartial = pt.partialCoverage !== null && pt.partialCoverage !== undefined;
          const r = isSel ? 6.5 : pt.status === 'higher' ? 4.5 : 3.5;
          return (
            <g key={pt.id}>
              {isPartial && (
                <circle
                  cx={xPos(pt.x)}
                  cy={yPos(pt.y)}
                  r={r + 2.5}
                  fill="none"
                  stroke="#c2410c"
                  strokeWidth="1.2"
                  strokeDasharray="2 1.5"
                />
              )}
              <circle
                cx={xPos(pt.x)}
                cy={yPos(pt.y)}
                r={r}
                fill={fill}
                fillOpacity={isSel ? 1 : pt.status === 'higher' ? 0.85 : 0.45}
                stroke={isSel ? '#16181d' : '#ffffff'}
                strokeWidth={isSel ? 2 : 0.7}
                className="cursor-pointer focus:outline-2 focus:outline-[var(--ink)]"
                tabIndex={0}
                role="button"
                aria-label={`${pt.name}: ${formatMeasureValue(pt.y, yUnit)}${isPartial ? ` (${formatPartialCoverageLabel(pt.partialCoverage)})` : ''}`}
                onMouseEnter={() => setSelected(pt)}
                onFocus={() => setSelected(pt)}
                onClick={() => setSelected(pt)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    setSelected(pt);
                  }
                }}
              >
                {isPartial && <title>{formatPartialCoverageLabel(pt.partialCoverage)}</title>}
              </circle>
            </g>
          );
        })}
      </svg>
      </div>
    </div>
  );
}

// ============================================================================
// 7) StateMultiplesGrid — "Did every state follow the pattern?" small charts
// ============================================================================
export function StateMultiplesGrid({ section }: { section: StateMultiplesSection }) {
  const [expanded, setExpanded] = useState(false);

  if (!section || section.items.length === 0) return null;

  const allVals = section.items.flatMap((item) =>
    item.points.map((p) => p.value).filter((v): v is number => v !== null),
  );
  const maxY = Math.max(...allVals, 0.05) * 1.15;
  const visible = expanded ? section.items : section.items.slice(0, section.initialVisibleCount);
  const hasMore = section.items.length > section.initialVisibleCount;

  const W = 210;
  const H = 96;
  const padL = 8;
  const padR = 8;
  const padT = 18;
  const padB = 20;

  return (
    <section aria-labelledby="state-multiples-heading" className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h2 id="state-multiples-heading" className="font-serif text-[26px] font-semibold m-0 mb-1.5">
            {section.heading}
          </h2>
          <p className="text-[15px] text-[var(--ink-soft)] m-0 max-w-[70ch]">
            {section.description}
          </p>
        </div>
        {hasMore && (
          <button
            type="button"
            onClick={() => setExpanded((v) => !v)}
            aria-expanded={expanded}
            className="dd-btn dd-btn-secondary shrink-0"
          >
            {expanded ? `Show first ${section.initialVisibleCount} states` : `See all ${section.items.length} states`}
          </button>
        )}
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3.5">
        {visible.map((item) => {
          const pts = item.points;
          const minYear = Math.min(...pts.map((p) => p.year));
          const maxYear = Math.max(...pts.map((p) => p.year));
          const xForYear = (yr: number) =>
            maxYear === minYear
              ? (padL + W - padR) / 2
              : padL + ((yr - minYear) / (maxYear - minYear)) * (W - padL - padR);
          const yPos = (v: number) => padT + (1 - Math.min(v, maxY) / maxY) * (H - padT - padB);

          const validPts = pts.filter((p): p is { year: number; value: number } => p.value !== null);
          const polyline = validPts.map((p) => `${xForYear(p.year)},${yPos(p.value)}`).join(' ');

          const strokeColor =
            item.tone === 'orange' ? '#c2410c' : item.tone === 'blue' ? '#1d4ed8' : '#5b5f68';
          const tagBg =
            item.tone === 'orange'
              ? 'var(--orange-soft)'
              : item.tone === 'blue'
                ? 'var(--blue-soft)'
                : 'var(--neutral-tag)';
          const tagFg =
            item.tone === 'orange'
              ? 'var(--orange-deep)'
              : item.tone === 'blue'
                ? 'var(--blue-deep)'
                : 'var(--ink-soft)';

          const eventX = item.eventYear !== null ? xForYear(item.eventYear) : null;
          const eventLabelAnchor = eventX !== null && eventX > W - 56 ? 'end' : 'middle';
          const eventLabelX = eventX !== null ? (eventLabelAnchor === 'end' ? eventX - 4 : eventX) : 0;

          return (
            <Link
              key={item.stateAbbr}
              to={`/places/${item.stateAbbr.toLowerCase()}`}
              className="dd-card p-3.5 no-underline hover:border-[var(--ink)] transition-colors flex flex-col justify-between"
            >
              <div>
                <div className="flex items-start justify-between gap-2 mb-1.5">
                  <span className="font-serif text-[17px] font-semibold text-[var(--ink)] leading-tight">
                    {item.stateName}
                  </span>
                  <span className="font-mono-data text-[12px] font-semibold text-[var(--ink)] shrink-0">
                    {item.headline ?? item.formattedAfter}
                  </span>
                </div>

                {item.tag && <div className="mb-2">
                  <span
                    className="inline-block font-mono-data text-[12px] font-semibold tracking-wide px-1.5 py-0.5 rounded"
                    style={{ backgroundColor: tagBg, color: tagFg }}
                  >
                    {item.tag}
                  </span>
                </div>}

                {validPts.length > 0 && <svg
                  viewBox={`0 0 ${W} ${H}`}
                  role="img"
                  aria-label={`${item.stateName}: ${item.tag.toLowerCase()}, ${item.formattedBefore} to ${item.formattedAfter}`}
                  className="w-full h-auto block"
                >
                  <line
                    x1={padL}
                    y1={H - padB}
                    x2={W - padR}
                    y2={H - padB}
                    stroke="#e5e1d7"
                    strokeWidth="1"
                  />
                  {item.eventYear !== null && eventX !== null && item.eventYear >= minYear && item.eventYear <= maxYear && (
                    <>
                      <line
                        x1={eventX}
                        y1={padT - 3}
                        x2={eventX}
                        y2={H - padB}
                        stroke="#16181d"
                        strokeWidth="1.2"
                        strokeDasharray="3 3"
                      />
                      <text
                        x={eventLabelX}
                        y={11}
                        textAnchor={eventLabelAnchor}
                        fontSize="10"
                        fontFamily="IBM Plex Mono, monospace"
                        fill="#5b5f68"
                      >
                        {section.eventWord ?? 'Changed'} {item.eventYear}
                      </text>
                    </>
                  )}
                  {polyline && (
                    <polyline points={polyline} fill="none" stroke={strokeColor} strokeWidth="2.4" />
                  )}
                  {validPts.map((p) => (
                    <circle
                      key={p.year}
                      cx={xForYear(p.year)}
                      cy={yPos(p.value)}
                      r={p.year === maxYear ? 3.5 : 2.5}
                      fill={strokeColor}
                      stroke="#ffffff"
                      strokeWidth="1"
                    />
                  ))}
                  <text
                    x={padL}
                    y={H - 5}
                    textAnchor="start"
                    fontSize="10"
                    fontFamily="IBM Plex Mono, monospace"
                    fill="#5b5f68"
                  >
                    {minYear}
                  </text>
                  <text
                    x={W - padR}
                    y={H - 5}
                    textAnchor="end"
                    fontSize="10"
                    fontFamily="IBM Plex Mono, monospace"
                    fill="#5b5f68"
                  >
                    {maxYear}
                  </text>
                </svg>}
              </div>

              {validPts.length > 0 && <div className="font-mono-data text-[12px] text-[var(--ink-muted)] pt-2 mt-1 border-t border-[var(--line)] flex justify-between gap-2">
                <span>Before: {item.formattedBefore}</span>
                <span>Latest: {item.formattedAfter}</span>
              </div>}
            </Link>
          );
        })}
      </div>
    </section>
  );
}

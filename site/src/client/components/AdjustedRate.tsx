// A county's raw rate next to the same rate adjusted for the county's size: both numbers, the counts behind them, and a
// small chart on a scale that all rows of the table share.

import React from 'react';
import { Link } from 'react-router-dom';
import { formatCounts, formatMeasureValue } from '../../server/analytics';
import type { ExploreResponse, ExploreRow, MeasureUnit } from '../../server/types';
import { statusColor } from './Charts';

const WIDTH = 168;
const HEIGHT = 16;
const MIDDLE = HEIGHT / 2;
const DOT = 4.5;
/** Room at both ends for half a dot. */
const EDGE = DOT + 1;
const HEAD = 5;

/** Where the small charts of a table end. One tiny county's range would flatten the other rows, so it runs off the end. */
export function chartEnd(rows: readonly ExploreRow[]): number {
  const highest = (values: Array<number | null>) => Math.max(0, ...values.filter((v) => v !== null));
  return Math.min(highest(rows.map((r) => r.wilsonHigh)), highest(rows.flatMap((r) => [r.value, r.adjusted])) * 1.5);
}

/** A hollow dot at the raw rate, an arrow, and a solid dot at the adjusted rate, over the likely range. */
function RateChart({ raw, adjusted, low, high, end, color }: { raw: number; adjusted: number; low: number; high: number; end: number; color: string }) {
  const x = (v: number) => EDGE + (Math.min(v, end) / end) * (WIDTH - 2 * EDGE);
  const [from, to] = [x(raw), x(adjusted)];
  const forward = Math.sign(to - from);
  const tip = to - forward * (DOT + 1.5);
  const tail = from + forward * DOT;
  const runsOff = high > end;
  return (
    <svg width={WIDTH} height={HEIGHT} viewBox={`0 0 ${WIDTH} ${HEIGHT}`} className="block mt-1 max-w-full" aria-hidden="true">
      <line x1={0} x2={WIDTH} y1={MIDDLE} y2={MIDDLE} stroke="var(--line)" />
      <rect x={x(low)} width={(runsOff ? WIDTH : x(high)) - x(low)} y={MIDDLE - 3} height={6} fill={color} opacity={0.22} />
      <circle cx={from} cy={MIDDLE} r={DOT - 0.75} fill="var(--surface)" stroke={color} strokeWidth={1.5} />
      {/* Dots this close touch, and an arrow between them would only hide them. */}
      {(tip - tail) * forward > HEAD && (
        <>
          <line x1={tail} x2={tip - forward * HEAD} y1={MIDDLE} y2={MIDDLE} stroke="var(--ink-soft)" strokeWidth={1.5} />
          <path d={`M${tip} ${MIDDLE}l${-forward * HEAD} -3.5v7z`} fill="var(--ink-soft)" />
        </>
      )}
      <circle cx={to} cy={MIDDLE} r={DOT} fill={color} stroke="var(--surface)" />
    </svg>
  );
}

/** A county's cell. The rate that ranks the table comes first, and the official counts always stand by the raw rate. */
export function AdjustedRate({ row, unit, end, byRaw }: { row: ExploreRow; unit: MeasureUnit; end: number; byRaw: boolean }) {
  const { value, adjusted, wilsonLow, wilsonHigh, numerator, denominator } = row;
  if (value === null || adjusted === null) return <>{row.formattedValue}</>;
  const counts = numerator !== null && denominator !== null && (
    <span className="whitespace-nowrap">({formatCounts(numerator, denominator, unit)})</span>
  );
  const small = 'text-[12px] font-normal text-[var(--ink-soft)]';
  return (
    // On a phone, the counts of a large county go on a line of their own.
    <div className="w-[210px] sm:w-[240px]">
      {byRaw ? (
        <>
          {row.formattedValue} <span className={small}>raw rate {counts}</span>
          <div className={small}>Adjusted {row.formattedAdjusted}</div>
        </>
      ) : (
        <>
          {row.formattedAdjusted} <span className={small}>adjusted</span>
          <div className={small}>
            Raw rate {row.formattedValue} {counts}
          </div>
        </>
      )}
      {wilsonLow !== null && wilsonHigh !== null && end > 0 && (
        <RateChart raw={value} adjusted={adjusted} low={wilsonLow} high={wilsonHigh} end={end} color={statusColor(row.status)} />
      )}
    </div>
  );
}

function Key({ children }: { children: React.ReactNode }) {
  return (
    <svg width={18} height={12} className="inline-block align-[-1px] mr-1" aria-hidden="true">
      {children}
    </svg>
  );
}

const RANKS = [
  { sortBy: 'value', label: 'Adjusted rate' },
  { sortBy: 'raw', label: 'Raw rate' },
] as const;

/** What the two rates are, in one line and in full, and which of them orders the table. */
export function AdjustedRateKey({ data, end, onRank }: { data: ExploreResponse; end: number; onRank: (sortBy: string) => void }) {
  const { adjustment, measureUnit, sortBy } = data;
  if (!adjustment) return null;
  const more = adjustment.weight < 10 ? adjustment.weight.toFixed(1) : Math.round(adjustment.weight).toLocaleString('en-US');
  return (
    <div className="dd-card p-4 grid gap-2.5">
      <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-3">
        <p className="m-0 text-[14px] font-medium text-[var(--ink)] flex flex-wrap gap-x-4 gap-y-1">
          <span>
            <Key>
              <circle cx={9} cy={6} r={DOT - 0.75} fill="var(--surface)" stroke="var(--ink)" strokeWidth={1.5} />
            </Key>
            Raw rate →{' '}
            <Key>
              <circle cx={9} cy={6} r={DOT} fill="var(--ink)" />
            </Key>
            Adjusted for small county size
          </span>
          <span>
            <Key>
              <rect y={3} width={18} height={6} fill="var(--ink)" opacity={0.22} />
            </Key>
            Likely range
          </span>
        </p>
        <div className="flex flex-wrap items-center gap-2" role="group" aria-label="Rank by">
          <span className="text-[13px] text-[var(--ink-soft)]" aria-hidden="true">
            Rank by
          </span>
          {RANKS.map((r) => (
            <button
              key={r.sortBy}
              type="button"
              aria-pressed={sortBy === r.sortBy}
              onClick={() => onRank(r.sortBy)}
              className={`dd-btn ${sortBy === r.sortBy ? 'dd-btn-primary' : 'dd-btn-secondary'}`}
            >
              {r.label}
            </button>
          ))}
        </div>
      </div>
      <p className="m-0 text-[14px] text-[var(--ink-soft)] max-w-[80ch]">
        In a small county, a few cases can move a rate a lot. The adjusted rate is what the county's would be with {more} more{' '}
        {adjustment.cases}, at the rate of all counties together ({adjustment.rate}). It is an estimate for ranking. The raw rate and
        its likely range come from the county's own numbers alone, so the adjusted rate can fall outside that range.{' '}
        <Link to="/how-we-know#small-counties" className="text-[var(--blue)] underline">
          How this works
        </Link>
      </p>
      {end > 0 && (
        <p className="m-0 font-mono-data text-[12px] text-[var(--ink-muted)]">Each small chart runs from 0 to {formatMeasureValue(end, measureUnit)}.</p>
      )}
    </div>
  );
}

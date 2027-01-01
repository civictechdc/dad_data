// The table that sets two to four places side by side, and the rule that every turnout in it divides by the same people.

import React from 'react';
import { Link } from 'react-router-dom';
import { standing } from '../../server/analytics';
import type { TOPICS } from '../../server/topics';
import { BASIS_WORDS, commonBasis } from '../../server/turnout';
import type { StateMeasureCompare } from '../../server/types';
import { isWithinState } from '../../within-state';
import { compareSortValues, type SortDir, type SortState } from '../sort';
import { MeasureLink } from './PlaceText';
import { SortHeader } from './SortableTable';
import { StatusChip } from './UiPrimitives';

/** What this page uses of a place's measure. */
type Cell = Pick<StateMeasureCompare, 'key' | 'topicSlug' | 'label' | 'value' | 'formattedValue' | 'status' | 'statusLabel' | 'zScore' | 'denominatorBasis' | 'partialCoverage' | 'coverageNote' | 'activeOnly' | 'usesUnusual'> & {
  unit?: StateMeasureCompare['unit'];
};

export interface Place {
  id: string;
  name: string;
  to: string;
  year: number;
  comparedWith: string;
  measures: Cell[];
  /** A state's turnout on each basis that it has a number for. Counties have none. */
  turnouts: Cell[];
}

/** A topic with its measures, each by its key and name. There is no topic where the reader sorted the measures. */
export interface Group {
  topic: (typeof TOPICS)[number] | null;
  rows: Array<[string, string]>;
}

/**
 * Puts the turnouts of these places on one basis. On its own page a state shows the best rate that it has, and in some years
 * that is of eligible citizens for one state and of voting-age citizens for the next. A state without a rate on the common
 * basis gets none here, because its other rate would only look like a higher or lower turnout. Its rank goes too, because the
 * page sorts by that.
 */
export function onOneBasis(places: Place[]): Place[] {
  const basis = commonBasis((b) => places.flatMap((p) => p.turnouts.filter((t) => t.denominatorBasis === b)));
  const why = `No rate of ${BASIS_WORDS[basis].nounPlural}`;
  const same = (p: Place, { key, topicSlug, label }: Cell): Cell =>
    p.turnouts.find((t) => t.denominatorBasis === basis) ?? { key, topicSlug, label, value: null, formattedValue: why, status: 'not_reported', statusLabel: why, zScore: null };
  return places.map((p) => ({ ...p, measures: p.measures.map((m) => (m.key === 'turnout_rate' && m.value !== null ? same(p, m) : m)) }));
}

/**
 * The measures by name, or by how far a place is from typical in each, because they come in different units. One without a
 * number there goes last either way.
 */
export function sortMeasures(rows: Group['rows'], place: Place | undefined, dir: SortDir): Group['rows'] {
  const standings = new Map(place?.measures.map((m) => [m.key, standing(m)]));
  const by = ([key, label]: [string, string]) => (place ? (standings.get(key) ?? null) : label);
  return [...rows].sort((a, b) => compareSortValues(by(a), by(b), dir));
}

interface Props {
  places: Place[];
  groups: Group[];
  sort: SortState | null;
  onSort: (id: string, highestFirst: boolean) => void;
  onRemove: (id: string) => void;
  year?: number;
}

export function CompareTable({ places, groups, sort, onSort, onRemove, year }: Props) {
  return (
    <div className="table-scroll" tabIndex={0} role="region" aria-label="Places side by side">
      <table className="dd-table">
        <caption className="sr-only">{places.map((p) => p.name).join(', ')}: each measure, and how it compares</caption>
        <thead>
          <tr>
            <SortHeader
              label="Measure"
              dir={sort?.key === 'measure' ? sort.dir : null}
              onSort={() => onSort('measure', false)}
            />
            {places.map((p) => (
              <SortHeader
                key={p.id}
                label={p.name}
                sortName={`how ${p.name} compares with ${p.comparedWith}`}
                dir={sort?.key === p.id ? sort.dir : null}
                onSort={() => onSort(p.id, true)}
                className="!whitespace-normal min-w-[132px] sm:min-w-[160px] align-top"
                below={
                  <>
                    <span className="block font-normal text-[var(--ink-muted)] normal-case">
                      {p.year}, against {p.comparedWith}
                      {p.comparedWith === 'similar counties' &&
                        p.measures.some((m) => isWithinState(m.key) && m.value !== null) &&
                        ' (spending: own state)'}
                    </span>
                    <button
                      type="button"
                      onClick={() => onRemove(p.id)}
                      className="bg-transparent border-0 p-0 min-h-11 text-[13px] text-[var(--ink-soft)] underline cursor-pointer normal-case"
                      aria-label={`Remove ${p.name}`}
                    >
                      Remove
                    </button>
                  </>
                }
              >
                <Link to={p.to} className="text-[15px] font-semibold text-[var(--blue)] hover:underline normal-case">
                  {p.name}
                </Link>
              </SortHeader>
            ))}
          </tr>
        </thead>
        {groups.map((g) => (
          <tbody key={g.topic?.slug ?? 'sorted'}>
            {g.topic && (
              <tr>
                <th scope="rowgroup" colSpan={places.length + 1} className="text-left bg-[var(--paper-sunk)]">
                  <Link to={`/topics/${g.topic.slug}`} className="text-[var(--ink)] hover:underline">
                    {g.topic.name}
                  </Link>
                </th>
              </tr>
            )}
            {g.rows.map(([mk, label]) => (
              <tr key={mk}>
                <th
                  scope="row"
                  className="min-w-[116px] sm:min-w-[200px]"
                >
                  <MeasureLink
                    measure={mk}
                    view={{ level: places.every((p) => /^\d/.test(p.id) && p.measures.some((m) => m.key === mk)) ? 'county' : 'state', year }}
                  >
                    {label}
                  </MeasureLink>
                  {isWithinState(mk) && (
                    <span className="block text-[12px] font-normal text-[var(--ink-muted)] mt-0.5">
                      Compared within each county&apos;s own state (not across states)
                    </span>
                  )}
                </th>
                {places.map((p) => {
                  const m = p.measures.find((x) => x.key === mk);
                  return (
                    <td key={p.id}>
                      {!m ? (
                        <span className="text-[13px] text-[var(--ink-muted)]">States only</span>
                      ) : m.value === null ? (
                        <span className="text-[13px] text-[var(--ink-muted)]">{m.formattedValue}</span>
                      ) : (
                        <>
                          <span className="block font-mono-data text-[16px] font-semibold mb-1">{m.formattedValue}</span>
                          {m.denominatorBasis && <span className="block text-[13px] text-[var(--ink-soft)] mb-1">of {BASIS_WORDS[m.denominatorBasis].nounPlural}</span>}
                          {!m.denominatorBasis && m.activeOnly && (
                            <span className="block text-[12px] text-[var(--ink-muted)] mb-1">
                              {m.unit === 'dollars'
                                ? 'per active registered voter'
                                : m.unit === 'per100k'
                                  ? 'per 100,000 active voters'
                                  : 'of active registered voters'}
                            </span>
                          )}
                          <StatusChip status={m.status} label={m.statusLabel} />
                          {isWithinState(mk) && p.comparedWith === 'similar counties' && (
                            <span className="block text-[12px] text-[var(--ink-muted)] mt-0.5">
                              in its own state
                            </span>
                          )}
                          {m.partialCoverage !== null && m.partialCoverage !== undefined && (
                            <span
                              title={m.coverageNote ?? undefined}
                              className="block font-mono-data text-[12px] text-[var(--orange-deep)] mt-1"
                            >
                              ~{Math.round(m.partialCoverage * 100)}% of voters
                            </span>
                          )}
                        </>
                      )}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        ))}
      </table>
    </div>
  );
}

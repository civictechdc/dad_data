import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { api, type CountyOption } from '../api';
import { joinWords } from '../../server/narrative';
import { TERRITORIES, TOPICS } from '../../server/topics';
import { isWithinState } from '../../within-state';
import { CompareTable, onOneBasis, sortMeasures, type Group, type Place } from '../components/CompareTable';
import { ErrorState, LoadingState } from '../components/UiPrimitives';
import { nextSort, type SortState } from '../sort';
import { usePageTitle } from '../site';
import { useLatest } from '../use-latest';

const MAX_PLACES = 4;

/** A place is a state's two letters or a county's five-digit code. */
async function loadPlace(id: string, year?: number): Promise<Place> {
  if (/^\d{5}$/.test(id)) {
    const c = await api.getCountyDetail(id, year);
    return {
      id,
      name: `${c.countyName}, ${c.stateAbbr}`,
      to: `/places/${c.stateAbbr.toLowerCase()}/${c.fips}?year=${c.year}`,
      year: c.year,
      comparedWith: 'similar counties',
      measures: c.measures,
      turnouts: [],
    };
  }
  const s = await api.getStateDetail(id, year);
  return {
    id,
    name: s.stateName,
    to: `/places/${s.stateAbbr.toLowerCase()}?year=${s.year}`,
    year: s.year,
    comparedWith: 'other states',
    measures: s.measures,
    turnouts: s.turnouts,
  };
}

/** Null when no place has this code, so one bad code in a link doesn't stop the others. */
async function findPlace(id: string, year?: number): Promise<Place | null> {
  try {
    return await loadPlace(id, year);
  } catch (e) {
    if (e instanceof Error && /not found/i.test(e.message)) return null;
    throw e;
  }
}

export function ComparePage() {
  const [params, setParams] = useSearchParams();
  const ids = useMemo(
    () => [...new Set((params.get('p') ?? '').split(',').map((x) => x.trim().toUpperCase()).filter((x) => /^(\d{5}|[A-Z]{2})$/.test(x)))].slice(0, MAX_PLACES),
    [params],
  );
  const year = Number(params.get('year')) || undefined;
  const key = ids.join(',');

  const [states, setStates] = useState<Awaited<ReturnType<typeof api.getAllStates>> | null>(null);
  const [places, setPlaces] = useState<Place[] | null>(null);
  const [unknown, setUnknown] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);
  const latest = useLatest();
  const [pickState, setPickState] = useState('');
  const [counties, setCounties] = useState<CountyOption[]>([]);
  const [sort, setSort] = useState<SortState | null>(null);
  usePageTitle('Compare places');
  // The buttons that add or remove a place disappear when used, so focus moves to the list of places.
  const heading = useRef<HTMLHeadingElement>(null);
  const [changed, setChanged] = useState('');
  useEffect(() => {
    if (!changed || !places) return;
    heading.current?.focus();
    setChanged('');
  }, [places]);

  const load = () => {
    setError(null);
    latest(
      api.getAllStates().then(async (all) => {
        const known = new Set([...all.states.map((s) => s.stateAbbr), ...TERRITORIES]);
        const loaded = await Promise.all(ids.map((id) => (/^\d/.test(id) || known.has(id) ? findPlace(id, year) : null)));
        return { all, loaded };
      }),
      ({ all, loaded }) => {
        setStates(all);
        setPlaces(onOneBasis(loaded.filter((p) => p !== null)));
        setUnknown(ids.filter((_, i) => loaded[i] === null));
      },
      setError,
    );
  };

  useEffect(() => {
    load();
  }, [key, year]);

  useEffect(() => {
    setCounties([]);
    if (!pickState) return;
    let current = true;
    api
      .getCounties(pickState)
      .then((list) => current && setCounties(list))
      .catch((e) => current && setError(e instanceof Error ? e.message : String(e)));
    return () => {
      current = false;
    };
  }, [pickState]);

  if (error) return <ErrorState message={error} onRetry={load} />;
  if (!states || !places) return <LoadingState message="Loading the places..." />;

  const setIds = (next: string[]) => {
    const sp = new URLSearchParams(params);
    if (next.length > 0) sp.set('p', next.join(','));
    else sp.delete('p');
    setChanged(next.join(',') || 'none');
    setParams(sp);
  };
  // An address can name a place that we don't have. It takes nobody's seat.
  const found = ids.filter((id) => !unknown.includes(id));
  const isFull = found.length === MAX_PLACES;
  const add = (id: string) => {
    if (id && !found.includes(id) && !isFull) setIds([...found, id]);
    setPickState('');
  };

  const rowsByTopic = TOPICS.map((t) => {
    const labels = new Map<string, string>();
    for (const p of places) for (const m of p.measures) if (m.topicSlug === t.slug) labels.set(m.key, m.label);
    return { topic: t, rows: [...labels.entries()] };
  }).filter((g) => g.rows.length > 0);
  const sortPlace = places.find((p) => p.id === sort?.key);
  const sortedRows = sort && (sortPlace || sort.key === 'measure') ? sortMeasures(rowsByTopic.flatMap((g) => g.rows), sortPlace, sort.dir) : null;
  const groups: Group[] = sortedRows
    ? [{ topic: null, rows: sortedRows }]
    : rowsByTopic;
  const years = new Set(places.map((p) => p.year));

  return (
    <div className="py-10 sm:py-12">
      <div className="dd-container space-y-8">
        <header className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <p className="eyebrow m-0 mb-2">Compare places</p>
            <h1 className="font-serif text-[clamp(30px,4vw,42px)] font-semibold m-0">How do these places compare?</h1>
            <p className="text-[17px] text-[var(--ink-soft)] mt-2 mb-0 max-w-[68ch]">
              Pick two to four counties or states. The tag under each number says how the place compares
              with similar counties (or other counties in its own state for election spending), or with other states.
            </p>
          </div>
          <div>
            <label htmlFor="compare-year" className="sr-only">
              Election year
            </label>
            <select
              id="compare-year"
              value={year ?? states.year}
              onChange={(e) => {
                const sp = new URLSearchParams(params);
                sp.set('year', e.target.value);
                setParams(sp);
              }}
              className="dd-select font-mono-data"
            >
              {states.availableYears.map((y) => (
                <option key={y} value={y}>
                  {y} election
                </option>
              ))}
            </select>
          </div>
        </header>
        {unknown.length > 0 && (
          <p role="status" className="dd-card p-4 m-0 text-[15px]">
            We could not find {unknown.join(' or ')}, so {unknown.length === 1 ? 'it is' : 'they are'} not shown.
          </p>
        )}

        <section aria-labelledby="pick-heading" className="dd-card p-5">
          <h2 id="pick-heading" ref={heading} tabIndex={-1} className="font-serif text-[20px] font-semibold m-0 mb-3">
            {places.length > 0 && <span className="sr-only">Now comparing {joinWords(places.map((p) => p.name))}. </span>}
            {isFull ? `That's all ${MAX_PLACES}. Remove one to add another.` : 'Add a place'}
          </h2>
          {!isFull && (
            <div className="flex flex-wrap items-end gap-3">
              <div>
                <label htmlFor="pick-state" className="block text-[14px] font-medium text-[var(--ink-soft)] mb-1">
                  State
                </label>
                <select id="pick-state" value={pickState} onChange={(e) => setPickState(e.target.value)} className="dd-select">
                  <option value="">Pick a state</option>
                  {states.states.map((s) => (
                    <option key={s.stateAbbr} value={s.stateAbbr}>
                      {s.stateName}
                    </option>
                  ))}
                </select>
              </div>
              {pickState && (
                <>
                  <div>
                    <label htmlFor="pick-county" className="block text-[14px] font-medium text-[var(--ink-soft)] mb-1">
                      County
                    </label>
                    <select id="pick-county" value="" onChange={(e) => add(e.target.value)} className="dd-select max-w-full">
                      <option value="">{counties.length > 0 ? 'Pick a county' : 'Loading...'}</option>
                      {counties.map((c) => (
                        <option key={c.fips} value={c.fips}>
                          {c.name}
                        </option>
                      ))}
                    </select>
                  </div>
                  <button type="button" onClick={() => add(pickState)} className="dd-btn dd-btn-secondary">
                    Add the whole state
                  </button>
                </>
              )}
            </div>
          )}
        </section>

        {places.length === 0 ? (
          <p className="text-[16px] text-[var(--ink-soft)] m-0">
            No places yet. Try{' '}
            <Link to="/places/compare?p=PA,GA,AZ" className="text-[var(--blue)] underline">
              Pennsylvania, Georgia and Arizona
            </Link>
            .
          </p>
        ) : (
          <>
            {years.size > 1 && (
              <p role="status" className="text-[15px] text-[var(--ink-soft)] m-0">
                These places have data for different years. The year is under each name.
              </p>
            )}
            <div className="flex flex-wrap items-center gap-x-4 gap-y-2 min-h-[44px]">
              <p role="status" className="text-[15px] text-[var(--ink-soft)] m-0">
                {!sortedRows
                  ? 'Grouped by topic. Sort by a place to see where it stands out most.'
                  : sortPlace
                    ? `Sorted by how ${sortPlace.name} compares with ${sortPlace.comparedWith}${sortPlace.comparedWith === 'similar counties' && sortPlace.measures.some((m) => isWithinState(m.key) && m.value !== null) ? ' (and other counties in its state on election spending)' : ''}, ${sort?.dir === 'asc' ? 'lowest' : 'highest'} first.`
                    : `Sorted by measure name, ${sort?.dir === 'asc' ? 'A to Z' : 'Z to A'}.`}
              </p>
              {sortedRows && (
                <button type="button" onClick={() => setSort(null)} className="dd-btn dd-btn-secondary">
                  Group by topic
                </button>
              )}
            </div>
            <CompareTable places={places} groups={groups} sort={sort} onSort={(id, highestFirst) => setSort(nextSort(sort, id, highestFirst))} onRemove={(id) => setIds(ids.filter((x) => x !== id))} year={year} />
          </>
        )}
      </div>
    </div>
  );
}

import React, { useEffect, useState } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import { api } from '../api';
import type { DistrictDetailResponse, DistrictManskiBounds } from '../../server/types';
import { SortableTable } from '../components/SortableTable';
import { MeasureLink, type MeasureView } from '../components/PlaceText';
import { countyPath } from '../../places';
import { roughShare } from '../zip';
import { MeasureRangeBar } from '../components/Charts';
import { CountyBroadsheet } from '../components/CountyBroadsheet';
import { CompanionDatasets } from '../components/DataPanels';
import { ErrorState, LoadingState, ShowNumbersToggle, StatusChip, UnknownsBox } from '../components/UiPrimitives';
import { YearOptions } from '../components/YearOptions';
import { WordsInTable } from '../components/WordsInTable';
import { formatMeasureValue } from '../../server/analytics';
import { TOPIC_BY_SLUG } from '../../server/topics';
import { usePageTitle } from '../site';
import { useLatest } from '../use-latest';

/** A county wholly in one district has a share of exactly 1. */
const sharePart = (share: number) => (share === 1 ? 'All' : roughShare(share));
const pct = (v: number | null | undefined) => formatMeasureValue(v ?? null, 'percent');
const n = (v: number) => v.toLocaleString('en-US');

/** Why a number by ZIP code gives only a range for the district. */
function zipGaps(z: DistrictManskiBounds): string {
  return [
    z.splitZctas > 0 && (z.splitZctas === 1 ? '1 ZIP code crosses its border' : `${n(z.splitZctas)} ZIP codes cross its border`),
    z.unassignedVapShare > 0 && `${pct(z.unassignedVapShare)} of its adults live outside any ZIP code area on the Census map`,
  ].filter(Boolean).join(', and ');
}

function zipFit(z: DistrictManskiBounds): string {
  const inside = z.splitZctas > 0
    ? `${pct(z.exactUnsplitVapShare)} of its adults live in ZIP codes that lie wholly inside it.`
    : `No ZIP code crosses its border.`;
  const gaps = zipGaps(z);
  return gaps
    ? `${inside} But ${gaps}, so a number that we only have by ZIP code gives a range here, not one answer.`
    : `${inside} So numbers by ZIP code add up exactly.`;
}

function zipRange(z: DistrictManskiBounds): string {
  return [...new Set([pct(z.manskiLbP50), pct(z.manskiUbP50)])].join(' to ');
}

export function DistrictPage({
  initialData = null,
  initialShowNumbers = false,
}: {
  initialData?: DistrictDetailResponse | null;
  initialShowNumbers?: boolean;
} = {}) {
  const { state = '', code = '' } = useParams();
  const [params, setParams] = useSearchParams();
  const yearParam = Number(params.get('year')) || undefined;
  const [data, setData] = useState<DistrictDetailResponse | null>(initialData);
  const [error, setError] = useState<string | null>(null);
  const [showNumbers, setShowNumbers] = useState(initialShowNumbers);
  const latest = useLatest();
  usePageTitle(data?.name ?? null);

  const load = () => {
    setError(null);
    latest(api.getDistrict(state, code, yearParam), setData, setError);
  };

  useEffect(() => {
    load();
  }, [state, code, yearParam]);

  if (error) return <ErrorState message={error} onRetry={load} />;
  if (!data || data.stateAbbr.toLowerCase() !== state.toLowerCase() || data.code !== code.toLowerCase()) {
    return <LoadingState message="Loading this district..." />;
  }

  const statePath = `/places/${data.stateAbbr.toLowerCase()}`;
  const { kind, count } = data.offices;
  const split = data.offices.splitCount ?? 0;
  const [place, places] = kind === 'town' ? ['city or town', 'cities and towns'] : ['county', 'counties'];
  const exactness = data.measures.every((m) => m.isExact || m.value === null)
    ? 'The numbers we have are counts, not estimates.'
    : `Where some ${places} left a number out, we estimate and show how far off we could be.`;
  const view: MeasureView = { level: 'county', state: data.stateAbbr, year: data.year };
  const hasNumber = data.measures.some((m) => m.formattedValue !== null || m.formattedRange !== null);
  // One district for the whole state has had the same edges in every year.
  const hasOtherLines = data.usesLaterLines && kind !== 'whole';
  const hasRates = data.counties.some((c) => c.mailRejectionRate !== null || c.purgeRate !== null);
  const manski = data.manskiBounds ?? null;
  const companionTables = data.companionTables ?? [];

  return (
    <div>
      <header className="border-b border-[var(--line)] py-10 sm:py-12">
        <div className="dd-container">
          <nav aria-label="Breadcrumb" className="text-[13px] font-mono-data text-[var(--ink-muted)] mb-4 flex flex-wrap items-center gap-x-2">
            <Link to="/places" className="inline-flex items-center min-h-[44px] text-[var(--blue)] underline underline-offset-2">
              Places
            </Link>
            <span aria-hidden="true">/</span>
            <Link to={statePath} className="inline-flex items-center min-h-[44px] text-[var(--blue)] underline underline-offset-2">
              {data.stateName}
            </Link>
            <span aria-hidden="true">/</span>
            <span aria-current="page">{data.name}</span>
          </nav>
          <div className="flex flex-wrap items-start justify-between gap-4">
            <div className="min-w-0">
              <p className="eyebrow m-0 mb-2">Congressional district · {data.stateName}</p>
              <h1 className="font-serif text-[clamp(30px,4.5vw,44px)] font-semibold m-0 mb-3">{data.name}</h1>
              <p className="text-[17px] text-[var(--ink-soft)] m-0 max-w-[68ch]">
                {kind === 'whole'
                  ? `${data.stateName}’s one district covers the whole state. ${exactness}`
                  : split === 0
                    ? `Election offices report by ${place}, and no ${place} here is split between districts. ${exactness}`
                    : `Election offices report by ${place}, not by district. This district includes ${
                        count === 1
                          ? `part of 1 ${place}, which is split with other districts`
                          : split === count
                            ? `parts of ${count} ${places}, all split with other districts`
                            : `all or part of ${count} ${places}, and ${split === 1 ? '1 is' : `${split} are`} split with other districts`
                      }. ${hasNumber ? 'So we estimate, and show how far off we could be.' : `So we can't tell what happened in just this district in ${data.year}. The ${places}' own numbers are below.`}`}
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-3">
              {data.availableYears.length > 0 && (
                <div>
                  <label htmlFor="district-year" className="sr-only">
                    Election year
                  </label>
                  <select
                    id="district-year"
                    value={data.year}
                    onChange={(e) => setParams({ year: e.target.value })}
                    className="dd-select font-mono-data"
                  >
                    <YearOptions years={data.availableYears} />
                  </select>
                </div>
              )}
              <ShowNumbersToggle open={showNumbers} onToggle={() => setShowNumbers((v) => !v)} />
            </div>
          </div>
        </div>
      </header>

      <div className="dd-container py-10 space-y-12">
        <CountyBroadsheet
          stateAbbr={data.stateAbbr}
          stateName={data.stateName}
          districtCode={data.code}
          districtName={data.name}
          congress={data.congress}
          year={data.year}
          hasSplitCounties={split > 0}
          allCountiesHref="#district-counties-heading"
          usesLaterLines={hasOtherLines}
          localMetrics={!hasNumber ? [] : data.measures.map((m) => ({
            key: m.key,
            label: m.label,
            formattedValue: m.formattedValue
              ? `${m.isExact ? '' : 'About '}${m.formattedValue}`
              : (m.formattedRange ?? "Can't tell"),
            formattedRange: m.formattedValue ? m.formattedRange : null,
            peerMedian: m.formattedMedian,
            isEstimatedRange: !m.isExact && (m.formattedValue !== null || m.formattedRange !== null),
          }))}
          counties={data.counties.map((c) => ({
            fips: c.fips,
            name: c.name,
            stateAbbr: data.stateAbbr,
            detail: `${sharePart(c.shareOfDistrict)} of district`,
          }))}
        />

        {hasNumber && <section aria-labelledby="district-compare-heading">
          <h2 id="district-compare-heading" className="font-serif text-[28px] font-semibold m-0 mb-2">
            How does it compare in {data.year}?
          </h2>
          <p className="text-[15px] text-[var(--ink-soft)] m-0 mb-5 max-w-[72ch]">
            The shaded bar is where the middle half of districts fall. The line is the typical one. We
            call a district high or low only when its whole range is.
          </p>
          <div className="dd-card divide-y divide-[var(--line)]">
            {data.measures.map((m) => (
              <div key={m.key} className="p-4 sm:p-5 grid grid-cols-1 md:grid-cols-[1.4fr_1fr_auto] gap-4 items-center">
                <div>
                  <p className="eyebrow m-0 mb-1">
                    <Link to={`/topics/${m.topicSlug}`} className="text-inherit hover:underline">
                      {TOPIC_BY_SLUG[m.topicSlug]?.name}
                    </Link>
                  </p>
                  <div className="flex flex-wrap items-center gap-2 mb-1">
                    <h3 className="font-semibold text-[15px] text-[var(--ink)] m-0">{m.label}</h3>
                    <StatusChip status={m.status} label={m.statusLabel} />
                  </div>
                  <p className="text-[14px] text-[var(--ink-soft)] m-0">{m.plainSentence}</p>
                  <p className="text-[13px] text-[var(--ink-muted)] m-0 mt-1">Typical district: {m.formattedMedian}</p>
                  {showNumbers && (
                    <p className="font-mono-data text-[12px] text-[var(--ink-muted)] m-0 mt-1 break-words">
                      {m.p25 !== null && m.p75 !== null ? `Middle half of districts: ${pct(m.p25)} to ${pct(m.p75)}` : 'Middle half not available'}
                      {m.low !== null && m.high !== null ? ` · Range: ${pct(m.low)} to ${pct(m.high)}` : ''}
                      {' · Source: mart-8-cd-rollups-cvr-forensics'}
                    </p>
                  )}
                </div>
                <MeasureRangeBar value={m.value} low={m.low} high={m.high} peerMedian={m.median} peerP25={m.p25} peerP75={m.p75} status={m.status} />
                <div className="font-mono-data md:text-right min-w-[120px]">
                  <div className="text-[18px] font-semibold text-[var(--ink)]">
                    {m.formattedValue ? `${m.isExact ? '' : 'About '}${m.formattedValue}` : (m.formattedRange ?? "Can't tell")}
                  </div>
                  {m.formattedValue && m.formattedRange && (
                    <div className="text-[13px] text-[var(--ink-muted)]">{m.formattedRange}</div>
                  )}
                </div>
              </div>
            ))}
          </div>
        </section>}

        {data.counties.length > 0 && (
          <section aria-labelledby="district-counties-heading">
            <h2 id="district-counties-heading" className="font-serif text-[28px] font-semibold m-0 mb-2">
              Which counties is it in?
            </h2>
            <p className="text-[15px] text-[var(--ink-soft)] m-0 mb-5 max-w-[72ch]">
              Shares are of people 18 and older in the 2020 Census.
              {hasRates && ` The rates are each county's own for ${data.year}, and cover the whole county, not just the part in this district.`}
            </p>
            <div className="table-scroll" tabIndex={0} role="region" aria-label={`Counties in ${data.name}`}>
              <SortableTable
                columns={[
                  { label: 'County', value: (county) => county.name },
                  { label: 'Share of the district', value: (county) => county.shareOfDistrict },
                  { label: 'How much of the county is in it', value: (county) => county.shareOfCounty },
                  ...(hasRates
                    ? [
                        { label: 'Mail ballots rejected', value: (county: DistrictDetailResponse['counties'][number]) => county.mailRejectionRate, link: <MeasureLink measure="mail_rejection_rate" view={view}>Mail ballots rejected</MeasureLink> },
                        { label: 'Taken off the voter list', value: (county: DistrictDetailResponse['counties'][number]) => county.purgeRate, link: <MeasureLink measure="purge_rate" view={view}>Taken off the voter list</MeasureLink> },
                      ]
                    : []),
                ]}
                rows={data.counties}
                initialSort={{ key: 'Share of the district', dir: 'desc' }}
              >
                {(c) => (
                  <tr key={c.fips}>
                    <td className="font-medium">
                      <Link to={`${countyPath(data.stateAbbr, c.fips)}?year=${data.year}`} className="text-[var(--blue)] hover:underline">
                        {c.name}
                      </Link>
                    </td>
                    <td className="font-mono-data">{sharePart(c.shareOfDistrict)}</td>
                    <td className="font-mono-data">{sharePart(c.shareOfCounty)}</td>
                    {hasRates && (
                      <>
                        <td className="font-mono-data">{c.shown.mail_rejection_rate}</td>
                        <td className="font-mono-data">{c.shown.purge_rate}</td>
                      </>
                    )}
                  </tr>
                )}
              </SortableTable>
            </div>
            {hasRates && <WordsInTable rows={data.counties} columns={['mail_rejection_rate', 'purge_rate']} open="Open a county for the details." />}
          </section>
        )}

        {manski && (
          <section aria-labelledby="district-manski-heading" className="dd-card p-5 sm:p-6 space-y-4 min-w-0">
            <div>
              <p className="eyebrow m-0 mb-1">{manski.congressLabel} · ZIP code areas and adults from the 2020 Census</p>
              <h2 id="district-manski-heading" className="font-serif text-[24px] font-semibold m-0 mb-2">
                How well do ZIP codes fit this district?
              </h2>
              <p className="text-[15px] text-[var(--ink-soft)] m-0 max-w-[72ch]">{zipFit(manski)}</p>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
              <div className="bg-[var(--paper-sunk)] border border-[var(--line)] rounded-[6px] p-4 min-w-0">
                <div className="eyebrow">Adults in ZIP codes wholly inside</div>
                <div className="font-serif text-[26px] font-semibold text-[var(--ink)] mt-1">{pct(manski.exactUnsplitVapShare)}</div>
                <div className="font-mono-data text-[12px] text-[var(--ink-muted)] mt-1">{n(manski.unsplitZctas)} of {n(manski.zctasTotal)} ZIP codes</div>
              </div>
              <div className="bg-[var(--paper-sunk)] border border-[var(--line)] rounded-[6px] p-4 min-w-0">
                <div className="eyebrow">Example: half of the adults in every ZIP code</div>
                <div className="font-serif text-[26px] font-semibold text-[var(--ink)] mt-1">{zipRange(manski)}</div>
                <div className="font-mono-data text-[12px] text-[var(--ink-muted)] mt-1">If half of them voted by mail, the district’s own share would be {zipRange(manski).includes(' to ') ? 'somewhere in this range' : 'exactly this'}</div>
              </div>
              <div className="bg-[var(--paper-sunk)] border border-[var(--line)] rounded-[6px] p-4 min-w-0">
                <div className="eyebrow">ZIP codes that two lists place differently</div>
                <div className="font-serif text-[26px] font-semibold text-[var(--ink)] mt-1">{n(manski.hudContradictedZctaCount)}</div>
                <div className="font-mono-data text-[12px] text-[var(--ink-muted)] mt-1">The housing department’s list (HUD, third quarter of 2026) doesn’t fit the Census</div>
              </div>
            </div>

            {showNumbers && (
              <dl
                data-testid="district-manski-numbers"
                className="m-0 pt-3 border-t border-[var(--line)] grid gap-x-4 gap-y-1.5 sm:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)] font-mono-data text-[12px]"
              >
                <dt className="text-[var(--ink-muted)]">Adults in the district (18 and older)</dt>
                <dd className="m-0 text-[var(--ink)]">{n(manski.totalVap)}</dd>
                <dt className="text-[var(--ink-muted)]">In ZIP codes that cross its border</dt>
                <dd className="m-0 text-[var(--ink)]">{pct(manski.splitVapShare)}</dd>
                <dt className="text-[var(--ink-muted)]">Outside any ZIP code area</dt>
                <dd className="m-0 text-[var(--ink)]">{pct(manski.unassignedVapShare)}</dd>
                <dt className="text-[var(--ink-muted)]">Widest range a number by ZIP code can leave</dt>
                <dd className="m-0 text-[var(--ink)]">{(manski.manskiMaxSharpWidth * 100).toFixed(1)} points</dd>
                <dt className="text-[var(--ink-muted)]">ZIP codes where HUD’s list doesn’t fit its own list by Census tract</dt>
                <dd className="m-0 text-[var(--ink)]">{n(manski.hudTractDisagreeZctaCount)}</dd>
                <dt className="text-[var(--ink-muted)]">Source table</dt>
                <dd className="m-0 text-[var(--ink)] break-words">cd-zcta-manski-bounds ({manski.congressLabel})</dd>
              </dl>
            )}

            <Link
              to="/data/cd-zcta-manski-bounds"
              className="inline-flex items-center min-h-[44px] text-[14px] font-medium text-[var(--blue)] underline underline-offset-2"
            >
              Open the table on ZIP codes and districts
            </Link>
          </section>
        )}

        <UnknownsBox
          items={[
            ...(hasNumber ? ['Only four measures can be worked out for districts. For the other topics, see the counties in your state.'] : []),
            ...(split > 0 && hasNumber
              ? [`We share out a split ${place} by where its adults live. Voters in one part of it may have had a different experience from the rest.`]
              : []),
            ...(hasOtherLines
              ? [`We use the district lines of the ${data.congress}th Congress for every year. In ${data.year}, this area may have been in a different district.`]
              : []),
            ...(manski?.requiresManskiBounds
              ? [`A number by ZIP code can’t say exactly what happened in this district, because ${zipGaps(manski)}.`]
              : []),
            ...(manski && manski.hudContradictedZctaCount > 0
              ? [`For ${manski.hudContradictedZctaCount === 1 ? '1 ZIP code' : `${n(manski.hudContradictedZctaCount)} ZIP codes`} here, the housing department’s list and the 2020 Census don’t agree on the district. We use the Census.`]
              : []),
          ]}
        />

        <CompanionDatasets
          id="district-companion-tables"
          tables={companionTables}
          heading={`More tables covering ${data.name}`}
          intro="The tables behind the numbers above, to read or download."
        />

        <section aria-labelledby="district-next-heading" className="border-t border-[var(--line)] pt-8">
          <h2 id="district-next-heading" className="font-serif text-[24px] font-semibold m-0 mb-4">
            Where next?
          </h2>
          <div className="flex flex-wrap gap-3 mb-6">
            <Link to={`${statePath}?year=${data.year}`} className="dd-btn dd-btn-secondary">
              See the counties in {data.stateName}
            </Link>
          </div>
          {data.neighbors.length > 0 && (
            <>
              <h3 className="font-serif text-[19px] font-semibold m-0 mb-3">Other districts in {data.stateName}</h3>
              <div className="flex flex-wrap gap-2">
                {data.neighbors.map((d) => (
                  <Link
                    key={d.geoid}
                    to={`${statePath}/districts/${d.code}`}
                    aria-label={d.name}
                    className="dd-btn dd-btn-secondary font-mono-data !px-3 min-w-[48px]"
                  >
                    {d.code}
                  </Link>
                ))}
              </div>
            </>
          )}
        </section>
      </div>
    </div>
  );
}

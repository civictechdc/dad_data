import { notListedWords } from '../../checks-words';
import React, { useEffect, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { api } from '../api';
import type { QuestionDetailResponse, TopicDetailResponse } from '../../server/types';
import { TOPICS, topicOfQuestion } from '../../server/topics';
import { CompanionDatasets, DataPanels, PanelQuestions, TableCards } from '../components/DataPanels';
import { ElectionResultsBox } from '../components/ElectionResultsBox';
import { LawListCredit } from '../components/LawListCredit';
import { EricEssayAct2, MailEssayAct1 } from '../components/MailVoterRollEssay';
import { VendorLedger } from '../components/CountyPressKit';
import { isFutureDate } from '../components/PlaceSections';
import { HIGH_REPORTING_THRESHOLD, LOW_REPORTING_THRESHOLD, SURVEY_ITEM_YEAR } from '../../server/thresholds';
import { SortableTable } from '../components/SortableTable';
import { PlaceText } from '../components/PlaceText';
import { STATE_NAME_BY_ABBR, statePath } from '../../places';
import { usePageTitle } from '../site';
import { useLatest } from '../use-latest';
import { percent } from '../../percent';
import { safeHttpUrl } from '../../safe-url';
import {
  AccessibleTabs,
  Breadcrumb,
  ErrorState,
  FindingCard,
  LoadingState,
  NewTabLink,
  QuestionCard,
  ShowNumbersToggle,
  UnknownsBox,
} from '../components/UiPrimitives';
import { ReportingBarsChart, StateTileMap } from '../components/Charts';

const REPORTING_LOW_PCT = Math.round(LOW_REPORTING_THRESHOLD * 100);
const REPORTING_HIGH_PCT = Math.round(HIGH_REPORTING_THRESHOLD * 100);

/**
 * One topic, or one of the narrower questions inside a topic. Both have the same parts. A topic
 * adds its data panels, its narrower questions and the tables behind it.
 */
/** Rule changes shown before the reader asks for all of them. */
/** Why ballots were rejected comes before whether a rule or a distance made a difference. */
const isReasons = (p: { id: string }) => p.id === 'reasons';
const RULES_AT_FIRST = 60;

export function TopicPage({
  kind = 'topic',
  initialData = null,
}: {
  kind?: 'topic' | 'question';
  initialData?: QuestionDetailResponse | TopicDetailResponse | null;
} = {}) {
  const slug = (useParams().slug ?? '').toLowerCase();
  const [data, setData] = useState<QuestionDetailResponse | TopicDetailResponse | null>(initialData);
  const [error, setError] = useState<string | null>(null);
  const latest = useLatest();
  const [activeTab, setActiveTab] = useState('stands-out');
  const [showNumbers, setShowNumbers] = useState(false);
  const [lawSearch, setLawSearch] = useState('');
  const [allRules, setAllRules] = useState(false);
  const [lawFilter, setLawFilter] = useState<'all' | 'override' | 'emergency'>('all');

  usePageTitle(data?.title ?? null);

  const load = () => {
    setError(null);
    setData(null);
    latest((kind === 'topic' ? api.getTopic(slug) : api.getQuestion(slug)), setData, setError);
  };

  useEffect(() => {
    setActiveTab('stands-out');
    setLawSearch('');
    setLawFilter('all');
    if (!initialData || (slug && initialData.slug !== slug)) {
      load();
    } else {
      setData(initialData);
    }
  }, [slug, kind, initialData]);

  if (error) return <ErrorState message={error} onRetry={load} />;
  if (!data) return <LoadingState message={kind === 'topic' ? 'Loading this topic...' : 'Loading this question...'} />;

  const lawQ = lawSearch.trim().toLowerCase();
  const filteredLawEvents = data.lawsAndCourts.lawEvents.filter((ev) => {
    if (lawFilter === 'override' && !ev.isJudicialOverride) return false;
    if (lawFilter === 'emergency') return false;
    if (
      lawQ &&
      !`${ev.stateName} ${ev.stateAbbr} ${ev.policy} ${ev.value} ${ev.source?.name ?? ''} ${ev.notes} ${ev.ended}`
        .toLowerCase()
        .includes(lawQ)
    ) {
      return false;
    }
    return true;
  });
  const shownLawEvents = allRules ? filteredLawEvents : filteredLawEvents.slice(0, RULES_AT_FIRST);
  const filteredCourtCases = data.lawsAndCourts.courtCases.filter((c) => {
    if (lawFilter === 'override') return false;
    if (lawFilter === 'emergency' && !c.emergencyRelief) return false;
    if (
      lawQ &&
      !`${c.stateAbbr} ${c.caseName} ${c.courtName} ${c.summary} ${c.year}`.toLowerCase().includes(lawQ)
    ) {
      return false;
    }
    return true;
  });

  // A filter that finds nothing on this page isn't offered.
  const lawFilters = [
    { id: 'all' as const, label: 'All' },
    ...(data.lawsAndCourts.lawEvents.some((ev) => ev.isJudicialOverride) ? [{ id: 'override' as const, label: 'Rules changed by a court' }] : []),
    ...(data.lawsAndCourts.courtCases.some((c) => c.emergencyRelief) ? [{ id: 'emergency' as const, label: 'Urgent requests' }] : []),
  ];

  const topic = 'panels' in data ? data : null;
  const parentTopic = topic ? null : topicOfQuestion(data.slug);
  const topicSlug = parentTopic?.slug ?? data.slug;
  const hasLaws = data.lawsAndCourts.lawEvents.length > 0;

  const tabs = [
    data.findings.length > 0
      ? { id: 'stands-out', label: 'What stands out', count: data.findings.length }
      : { id: 'stands-out', label: 'What the records show' },
    ...(data.measures.length > 0 ? [{ id: 'measures', label: 'Measures', count: data.measures.length }] : []),
    {
      id: 'laws',
      label: 'Laws and court cases',
      count: data.lawsAndCourts.lawEventTotal + data.lawsAndCourts.courtCaseTotal,
    },
    ...(topic ? [{ id: 'data', label: 'Data', count: topic.tables.length }] : []),
    { id: 'about', label: kind === 'topic' ? 'About this topic' : 'About this question' },
  ];

  return (
    <div>
      {/* Night hero */}
      <section className="night-band py-10 sm:py-12">
        <div className="dd-container">
          <Breadcrumb
            dark
            parents={[
              { to: '/topics', label: 'Topics' },
              ...(parentTopic ? [{ to: `/topics/${parentTopic.slug}`, label: parentTopic.name }] : []),
            ]}
            current={topic?.name ?? data.title}
          />
          <nav aria-label="Switch topic" className="flex flex-wrap gap-2 mb-6">
            {TOPICS.map((t) => {
              const current = t.slug === topicSlug;
              return (
                <Link
                  key={t.slug}
                  to={`/topics/${t.slug}`}
                  aria-current={current ? (kind === 'topic' ? 'page' : 'true') : undefined}
                  className={`inline-flex items-center min-h-[44px] px-3.5 rounded-[4px] text-[14px] font-medium no-underline transition-colors ${
                    current
                      ? 'bg-[var(--orange)] text-white font-semibold'
                      : 'bg-[var(--night-raised)] text-[var(--on-night-muted)] border border-[var(--night-line)] hover:text-white'
                  }`}
                >
                  {t.name}
                </Link>
              );
            })}
          </nav>

          <div className="flex flex-wrap items-start justify-between gap-4 mb-6">
            <div>
              <p className="eyebrow m-0 mb-2">
                {data.topic} · {data.yearSpan}
              </p>
              {topic && <p className="text-[14px] text-[var(--on-night-muted)] m-0 mb-2">From {topic.sources}</p>}
              <h1 className="font-serif text-[clamp(32px,4.5vw,46px)] font-semibold m-0 mb-3">
                {data.title}
              </h1>
              <p className="text-[17px] text-[var(--on-night-muted)] m-0 max-w-[68ch] leading-relaxed">
                {data.plainIntro}
              </p>
            </div>
            <ShowNumbersToggle
              open={showNumbers}
              onToggle={() => setShowNumbers((v) => !v)}
              dark
            />
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
            {data.kpis.map((kpi, idx) => (
              <div key={idx} className="dd-card-dark p-4">
                <div className="eyebrow">{kpi.label}</div>
                <div className="font-serif text-[28px] font-semibold text-[var(--on-night)] mt-1">
                  {kpi.value}
                </div>
                <div className="text-[13px] text-[var(--on-night-muted)] mt-1">
                  <PlaceText text={kpi.detail} dark />
                </div>
                {showNumbers && (
                  <div className="font-mono-data text-[12px] text-[var(--orange-on-night)] mt-2 pt-2 border-t border-[var(--night-line)]">
                    <PlaceText text={kpi.technical} dark />
                  </div>
                )}
              </div>
            ))}
          </div>
        </div>
      </section>

      {/* Sticky WAI-ARIA tablist */}
      <div className="dd-container">
        <AccessibleTabs
          tabs={tabs}
          activeId={activeTab}
          onChange={setActiveTab}
          label="Parts of this page"
        />

        {/* Tab 1: What stands out */}
        <div
          id="panel-stands-out"
          role="tabpanel"
          aria-labelledby="tab-stands-out"
          hidden={activeTab !== 'stands-out'}
          className="py-8 space-y-10"
        >
          {/* Laws are listed, not measured, so nothing on that page could stand out. */}
          {(data.findings.length > 0 || data.measures.length > 0) && (
          <section aria-labelledby="question-findings-heading">
            <h2 id="question-findings-heading" className="font-serif text-[26px] font-semibold m-0 mb-4">
              {data.findings.length > 0 ? 'What stands out?' : 'What do the records show?'}
            </h2>
            {data.findings.length === 0 ? (
              <p className="text-[16px] text-[var(--ink-soft)] m-0">
                We have too few checks to say whether any place stands out, so here are the numbers we have.
              </p>
            ) : (
              <div className="grid grid-cols-1 md:grid-cols-2 gap-5">
                {data.findings.map((f) => (
                  <FindingCard key={f.id} finding={f} showNumbers={showNumbers} />
                ))}
              </div>
            )}
            {topic && topic.notListed.length > 0 && (
              <div className="mt-6 max-w-[75ch]">
                <h3 className="text-[16px] font-semibold m-0 mb-1">What else did we look into?</h3>
                <ul className="list-none m-0 p-0 space-y-2 text-[15px] text-[var(--ink-soft)]">
                  {topic.notListed.map((f) => (
                    <li key={f.id}>
                      <Link to={`/findings/${f.id}`} className="text-[var(--blue)] underline">
                        {f.title}
                      </Link>
                      {`. ${notListedWords(f)}`}
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </section>
          )}

          {topic && topic.reportingBars.length > 0 && (
            <section aria-labelledby="reporting-heading">
              <h2 id="reporting-heading" className="font-serif text-[26px] font-semibold m-0 mb-2">
                What's missing from the record?
              </h2>
              <p className="text-[15px] text-[var(--ink-soft)] m-0 mb-5 max-w-[70ch]">
                Every state gets a score for how many of the survey's main questions it answered. We
                never fill in a blank with a guess.
              </p>
              <ReportingBarsChart
                bars={topic.reportingBars}
                lowPct={REPORTING_LOW_PCT}
                highPct={REPORTING_HIGH_PCT}
                showTable={showNumbers}
              />
            </section>
          )}

          {data.tileMap && (
            <section aria-labelledby="question-where-heading" className="space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <h2 id="question-where-heading" className="font-serif text-[26px] font-semibold m-0">
                  How do states compare?
                </h2>
                <Link
                  to={`/explore?measure=${data.tileMap.measureKey}&year=${data.tileMap.year}`}
                  className="dd-btn dd-btn-secondary"
                >
                  Chart and compare
                </Link>
              </div>
              <StateTileMap
                states={data.tileMap.states}
                legend={data.tileMap.legend}
                note={data.tileMap.note}
                measureLabel={`${data.tileMap.measureLabel} (${data.tileMap.year})`}
                year={data.tileMap.year}
              />
            </section>
          )}

          {data.history && data.history.length > 0 && <DataPanels panels={data.history} showNumbers={showNumbers} />}

          {topic && <PanelQuestions groups={topic.mailEssay ? [topic.panels.filter(isReasons), topic.panels.filter((p) => !isReasons(p))] : [topic.panels]} />}
          {topic?.mailEssay && <>
            <DataPanels panels={topic.panels.filter(isReasons)} showNumbers={showNumbers} />
            <MailEssayAct1 input={topic.mailEssay} />
          </>}
          {topic?.voterRollEssay && <EricEssayAct2 input={topic.voterRollEssay} />}
          {topic && <DataPanels panels={topic.mailEssay ? topic.panels.filter((p) => !isReasons(p)) : topic.panels} showNumbers={showNumbers} />}

          {topic?.vendorLedger && (
            <VendorLedger
              rows={topic.vendorLedger.rows}
              portalCount={topic.vendorLedger.portalCount}
              grantLinks={topic.vendorLedger.grantLinks}
              courtCases={topic.vendorLedger.courtCases}
            />
          )}

          {data.equipmentBreakdown && (
            <section aria-labelledby="equip-share-heading" className="space-y-6">
              <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
                <div className="dd-card p-5">
                  <p className="eyebrow m-0 mb-1">Verified Voting, {data.equipmentBreakdown.year}</p>
                  <h2 id="equip-share-heading" className="font-serif text-[22px] font-semibold m-0 mb-4">
                    What did people vote on?
                  </h2>
                  <p className="text-[14px] text-[var(--ink-soft)] m-0 mb-4">
                    How most voters mark their ballots in {data.equipmentBreakdown.totalJurisdictions.toLocaleString('en-US')} places. Some places have
                    other machines too, so machines without paper are in more places than their rows show.
                  </p>
                  <div className="space-y-3">
                    {data.equipmentBreakdown.markingMethods.map((m) => (
                      <div key={m.label}>
                        <div className="flex justify-between text-[14px] mb-1 gap-2">
                          <span className="font-medium text-[var(--ink)]">{m.label}</span>
                          <span className="font-mono-data text-[13px] text-[var(--ink-soft)] shrink-0">
                            {percent(m.sharePct / 100, 1)} ({m.count.toLocaleString('en-US')})
                          </span>
                        </div>
                        <div className="h-2.5 rounded bg-[var(--paper-sunk)] overflow-hidden">
                          <div
                            className="h-full rounded bg-[var(--ink)]"
                            style={{ width: `${Math.max(2, m.sharePct)}%` }}
                          />
                        </div>
                      </div>
                    ))}
                  </div>
                </div>

                <div className="dd-card p-5">
                  <p className="eyebrow m-0 mb-1">Verified Voting, {data.equipmentBreakdown.year}</p>
                  <h3 className="font-serif text-[22px] font-semibold m-0 mb-4">
                    Who makes the machines?
                  </h3>
                  <div className="space-y-3">
                    {data.equipmentBreakdown.manufacturers.map((m) => (
                      <div key={m.label}>
                        <div className="flex justify-between text-[14px] mb-1 gap-2">
                          <span className="font-medium text-[var(--ink)]">{m.label}</span>
                          <span className="font-mono-data text-[13px] text-[var(--ink-soft)] shrink-0">
                            {percent(m.sharePct / 100, 1)} ({m.count.toLocaleString('en-US')})
                          </span>
                        </div>
                        <div className="h-2.5 rounded bg-[var(--paper-sunk)] overflow-hidden">
                          <div
                            className="h-full rounded bg-[var(--blue)]"
                            style={{ width: `${Math.max(2, m.sharePct)}%` }}
                          />
                        </div>
                      </div>
                    ))}
                  </div>
                  <p className="text-[13px] text-[var(--ink-muted)] mt-4 mb-0">
                    A few places count paper ballots by hand. For those, this is the maker of the machine for voters with
                    disabilities.
                  </p>
                </div>
              </div>

              {data.equipmentBreakdown.paperlessDiscrepancies.length > 0 && (
                <div className="dd-card p-5">
                  <h3 className="font-serif text-[20px] font-semibold m-0 mb-2">
                    Do two sources agree on machines without paper? ({data.equipmentBreakdown.year})
                  </h3>
                  <p className="text-[14px] text-[var(--ink-soft)] m-0 mb-4">
                    We compare what offices told the federal survey with Verified Voting's own list. A
                    machine without a paper record leaves nothing to check by hand. An office counts
                    even if only a few voters used one. Ballot scanners with a part that takes votes
                    without paper, mainly for voters with disabilities, are counted separately.
                  </p>
                  <div className="table-scroll" tabIndex={0} role="region" aria-label="Machines without paper, by source">
                    <SortableTable
                      columns={[
                        { label: 'State', value: (d) => d.stateName },
                        { label: 'Federal survey', value: (d) => d.eavsPaperless },
                        { label: 'Verified Voting', value: (d) => d.verifiedStandalone },
                        { label: 'Part of a scanner', value: (d) => d.verifiedHybrid },
                        { label: "Don't match", value: (d) => (d.comparableJurisdictions === 0 && d.eavsMissing > 0 ? null : d.discrepancyCount) },
                        { label: 'Match', value: (d) => d.agreementPct },
                      ]}
                      rows={data.equipmentBreakdown.paperlessDiscrepancies}
                    >
                      {(d) => (
                        <tr key={d.stateAbbr}>
                          <td>
                            <Link
                              to={`/places/${d.stateAbbr.toLowerCase()}`}
                              className="font-medium text-[var(--blue)] hover:underline"
                            >
                              {d.stateName} ({d.stateAbbr})
                            </Link>
                          </td>
                          <td className="font-mono-data">
                            {d.eavsPaperless !== null ? d.eavsPaperless : (
                              <span className="text-[var(--ink-muted)]">No number</span>
                            )}
                          </td>
                          <td
                            className={`font-mono-data ${
                              d.verifiedStandalone > 0
                                ? 'font-semibold text-[var(--orange-deep)]'
                                : 'text-[var(--ink-soft)]'
                            }`}
                          >
                            {d.verifiedStandalone}
                          </td>
                          <td className="font-mono-data text-[var(--ink-soft)]">
                            {d.verifiedHybrid}
                          </td>
                          <td className="font-mono-data">
                            {d.comparableJurisdictions === 0 && d.eavsMissing > 0 ? (
                              <span className="text-[var(--ink-muted)]">
                                {d.eavsMissing} left blank
                              </span>
                            ) : d.discrepancyCount > 0 ? (
                              <span>
                                <strong className="text-[var(--ink)]">{d.discrepancyCount}</strong>{' '}
                                <span className="text-[12px] text-[var(--ink-muted)]">
                                  ({d.eavsOnly} survey only · {d.verifierOnly} list only)
                                </span>
                              </span>
                            ) : (
                              '0'
                            )}
                          </td>
                          <td className="font-mono-data">
                            {d.agreementPct !== null ? percent(d.agreementPct / 100, 1) : (
                              <span className="text-[var(--ink-muted)]">Not comparable</span>
                            )}
                          </td>
                        </tr>
                      )}
                    </SortableTable>
                  </div>
                </div>
              )}
            </section>
          )}

          {topic && topic.companionTables.length > 0 && (
            <CompanionDatasets
              id="topic-companion-tables"
              tables={topic.companionTables}
              heading="More tables on this topic"
            />
          )}

          {topic && topic.narrower.length > 0 && (
            <section aria-labelledby="narrower-heading">
              <h2 id="narrower-heading" className="font-serif text-[26px] font-semibold m-0 mb-4">
                Looking for something narrower?
              </h2>
              <div className="grid grid-cols-1 md:grid-cols-2 gap-5">
                {topic.narrower.map((q) => (
                  <QuestionCard key={q.slug} question={q} />
                ))}
              </div>
            </section>
          )}

          {topic?.showElectionResults && <ElectionResultsBox />}
        </div>

        {/* Tab 2: Measures */}
        <div
          id="panel-measures"
          role="tabpanel"
          aria-labelledby="tab-measures"
          hidden={activeTab !== 'measures'}
          className="py-8 space-y-4"
        >
          <h2 className="font-serif text-[26px] font-semibold m-0">What do we measure?</h2>
          <p className="text-[15px] text-[var(--ink-soft)] m-0 mb-4">
            Every measure comes from public records. A blank answer never counts as zero.
          </p>
          {data.measures.map((m) => (
            <div key={m.key} className="dd-card p-5 flex flex-col md:flex-row md:items-center justify-between gap-4">
              <div className="space-y-1.5">
                <div className="flex flex-wrap items-center gap-2">
                  <h3 className="font-serif text-[21px] font-semibold m-0 text-[var(--ink)]">
                    {m.exploreKey ? (
                      <Link to={`/explore?measure=${m.exploreKey}`} className="text-[var(--blue)] hover:underline">
                        {m.plainName}
                      </Link>
                    ) : (
                      m.plainName
                    )}
                  </h3>
                  <span className="font-mono-data text-[12px] px-2 py-0.5 rounded bg-[var(--paper-sunk)] text-[var(--ink-soft)]">
                    {m.coveragePct}% of places reported in {data.latestYear}
                  </span>
                </div>
                <p className="text-[15px] text-[var(--ink-soft)] m-0">{m.description}</p>
                <div className="font-mono-data text-[12px] text-[var(--ink-muted)] pt-1">
                  {m.formula} · {SURVEY_ITEM_YEAR} survey items: {m.eavsItems} · {m.source}
                </div>
              </div>
              {m.exploreKey && (
                <Link
                  to={`/explore?measure=${m.exploreKey}`}
                  className="dd-btn dd-btn-secondary shrink-0"
                >
                  Chart and compare
                </Link>
              )}
            </div>
          ))}
        </div>

        {/* Tab 3: Laws and court cases */}
        <div
          id="panel-laws"
          role="tabpanel"
          aria-labelledby="tab-laws"
          hidden={activeTab !== 'laws'}
          className="py-8 space-y-8"
        >
          <div>
            <h2 className="font-serif text-[26px] font-semibold m-0 mb-2">
              Which laws and court cases matter?
            </h2>
            <p className="text-[15px] text-[var(--ink-soft)] m-0">
              A change near a finding is a clue, not a cause. Courts often avoid changing rules right
              before a vote. Lawyers call this the Purcell rule.
            </p>
          </div>
          <div className="dd-card p-4 flex flex-wrap items-center justify-between gap-3">
            {lawFilters.length > 1 && (
              <div className="flex flex-wrap gap-2" role="group" aria-label="Filter laws and court cases">
                {lawFilters.map((pill) => (
                  <button
                    key={pill.id}
                    type="button"
                    aria-pressed={lawFilter === pill.id}
                    onClick={() => setLawFilter(pill.id)}
                    className={`dd-btn !py-1.5 text-[13px] ${lawFilter === pill.id ? 'dd-btn-primary' : 'dd-btn-secondary'}`}
                  >
                    {pill.label}
                  </button>
                ))}
              </div>
            )}
            <div className="w-full sm:w-72">
              <label htmlFor="laws-filter-input" className="sr-only">
                Filter laws and court cases by state or keyword
              </label>
              <input
                id="laws-filter-input"
                type="search"
                value={lawSearch}
                onChange={(e) => setLawSearch(e.target.value)}
                placeholder="State, rule or case"
                className="dd-input w-full"
              />
            </div>
          </div>

          {hasLaws && lawFilter !== 'emergency' && (
            <section aria-labelledby="laws-sub-heading">
              <h2 id="laws-sub-heading" className="font-serif text-[24px] font-semibold m-0 mb-3">
                Rule changes
              </h2>
              <p className="text-[14px] text-[var(--ink-soft)] m-0 mb-3">
                {filteredLawEvents.length === data.lawsAndCourts.lawEventTotal
                  ? `All ${data.lawsAndCourts.lawEventTotal.toLocaleString('en-US')} on record.`
                  : `${filteredLawEvents.length.toLocaleString('en-US')} of ${data.lawsAndCourts.lawEventTotal.toLocaleString('en-US')} on record match.`}
                {shownLawEvents.length < filteredLawEvents.length && ` These are the ${shownLawEvents.length} newest.`}
              </p>
              <LawListCredit className="text-[14px] text-[var(--ink-soft)] m-0 mb-3" />
              {filteredLawEvents.length === 0 ? (
                <p className="text-[var(--ink-muted)]">No rule changes match.</p>
              ) : (
                <div className="table-scroll" tabIndex={0} role="region" aria-label="Rule changes">
                  <SortableTable
                    columns={[
                      { label: 'When', value: (ev) => ev.effectiveDate || null },
                      { label: 'State', value: (ev) => ev.stateName },
                      { label: 'Rule', value: (ev) => ev.policy },
                      { label: 'Change', value: (ev) => ev.value || null },
                      { label: 'Source', value: (ev) => ev.source?.name || null },
                    ]}
                    rows={shownLawEvents}
                    initialSort={{ key: 'When', dir: 'desc' }}
                  >
                    {(ev) => (
                      <tr key={ev.id}>
                        <td className="font-mono-data whitespace-nowrap">{isFutureDate(ev.effectiveDate) ? `Takes effect ${ev.effectiveDate}` : ev.effectiveDate || 'No date'}</td>
                        <td className="whitespace-nowrap">
                          <Link
                            to={`/places/${ev.stateAbbr.toLowerCase()}`}
                            className="font-medium text-[var(--blue)] hover:underline"
                          >
                            {ev.stateName}
                          </Link>
                        </td>
                        <td className="font-medium">{ev.policy}</td>
                        <td className="font-mono-data text-[13px]">
                          {ev.value}
                          {ev.isJudicialOverride && (
                            <span className="ml-2 px-1.5 py-0.5 rounded bg-[var(--orange-soft)] text-[var(--orange-deep)] text-[12px]">
                              Court order
                            </span>
                          )}
                          {ev.ended && (
                            <div className="font-sans font-medium text-[var(--orange-deep)] mt-1">{ev.ended}.</div>
                          )}
                        </td>
                        <td className="text-[13px] text-[var(--ink-soft)] min-w-[26ch] max-w-[34ch]">
                          {(() => {
                            const sourceUrl = safeHttpUrl(ev.source?.url);
                            if (sourceUrl) {
                              return (
                                <NewTabLink href={sourceUrl} className="text-[var(--blue)] underline underline-offset-2 break-words">
                                  {ev.source?.name || sourceUrl}
                                </NewTabLink>
                              );
                            }
                            return ev.source?.name || '—';
                          })()}
                          {ev.notes && <div className="mt-1">{ev.notes}</div>}
                        </td>
                      </tr>
                    )}
                  </SortableTable>
                </div>
              )}
              {filteredLawEvents.length > RULES_AT_FIRST && (
                <button type="button" onClick={() => setAllRules((v) => !v)} aria-expanded={allRules} className="dd-btn dd-btn-secondary mt-3">
                  {allRules ? 'Show fewer' : `Show all ${filteredLawEvents.length.toLocaleString('en-US')}`}
                </button>
              )}
            </section>
          )}

          {lawFilter !== 'override' && (
            <section aria-labelledby="courts-sub-heading">
              <h2 id="courts-sub-heading" className="font-serif text-[24px] font-semibold m-0 mb-3">
                Court cases ({filteredCourtCases.length})
              </h2>
              <p className="text-[14px] text-[var(--ink-soft)] m-0 mb-3">
                The {data.lawsAndCourts.courtCases.length} most recent of {data.lawsAndCourts.courtCaseTotal.toLocaleString('en-US')} on record. The filters search only these. Many summaries come from{' '}
                <a href="https://www.democracydocket.com/about/" target="_blank" rel="noopener noreferrer" className="text-[var(--blue)] underline">
                  Democracy Docket
                </a>
                , a news site founded by Marc Elias, a lawyer for the Democratic Party. It labels cases “pro-voting” or
                “anti-voting”. We take those labels out.
              </p>
              {filteredCourtCases.length === 0 ? (
                <p className="text-[var(--ink-muted)]">No court cases match.</p>
              ) : (
                <div className="space-y-3">
                  {filteredCourtCases.map((c) => (
                    <div key={c.id} className="dd-card p-4">
                      <div className="flex flex-wrap items-center justify-between gap-2 mb-1">
                        <span className="font-mono-data text-[12px] text-[var(--ink-muted)]">
                          {STATE_NAME_BY_ABBR.has(c.stateAbbr) && (
                            <>
                              <Link to={statePath(c.stateAbbr)} className="text-[var(--blue)] underline">
                                {STATE_NAME_BY_ABBR.get(c.stateAbbr)}
                              </Link>
                              {' · '}
                            </>
                          )}
                          {[STATE_NAME_BY_ABBR.has(c.stateAbbr) ? '' : c.stateAbbr, c.courtName, c.dateFiled || c.year].filter(Boolean).join(' · ')}
                        </span>
                        <div className="flex gap-2">
                          {c.emergencyRelief && (
                            <span className="font-mono-data text-[12px] px-2 py-0.5 rounded bg-[var(--blue-soft)] text-[var(--blue-deep)]">
                              Urgent request
                            </span>
                          )}
                        </div>
                      </div>
                      <h3 className="font-serif text-[19px] font-semibold m-0 mb-1 text-[var(--ink)]">
                        {c.caseName}
                      </h3>
                      {c.summary && (
                        <p className="text-[14px] text-[var(--ink-soft)] m-0">
                          {c.summary}{' '}
                          <span className="text-[var(--ink-muted)]">
                            Summary by{' '}
                            {c.summaryUrl ? (
                              <a href={c.summaryUrl} target="_blank" rel="noopener noreferrer" className="text-[var(--blue)] underline">
                                {c.summaryBy}
                              </a>
                            ) : (
                              c.summaryBy
                            )}
                            .
                          </span>
                        </p>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </section>
          )}
        </div>

        {topic && (
          <div
            id="panel-data"
            role="tabpanel"
            aria-labelledby="tab-data"
            hidden={activeTab !== 'data'}
            className="py-8 space-y-6"
          >
            <div>
              <h2 className="font-serif text-[26px] font-semibold m-0 mb-2">Which tables are behind this?</h2>
              <p className="text-[15px] text-[var(--ink-soft)] m-0">
                Every table we have on this topic, from ready-made to raw. This page does not use all
                of them.{' '}
                <Link to="/data" className="text-[var(--blue)] underline">
                  Open the data library
                </Link>
              </p>
            </div>
            <TableCards tables={topic.tables} />
          </div>
        )}

        {/* About */}
        <div
          id="panel-about"
          role="tabpanel"
          aria-labelledby="tab-about"
          hidden={activeTab !== 'about'}
          className="py-8 space-y-8"
        >
          <section aria-labelledby="why-heading">
            <h2 id="why-heading" className="font-serif text-[26px] font-semibold m-0 mb-3">Why does this matter?</h2>
            {data.whyItMatters.map((para) => (
              <p key={para} className="text-[16px] text-[var(--ink-soft)] m-0 mb-3 leading-relaxed max-w-[70ch]">
                {para}
              </p>
            ))}
          </section>
          <div className="dd-card p-6">
            <h2 className="font-serif text-[24px] font-semibold m-0 mb-3">How do we measure this?</h2>
            <p className="text-[15px] text-[var(--ink-soft)] m-0 mb-4 leading-relaxed">
              {data.about.methodNote}
            </p>
            <h3 className="font-serif text-[19px] font-semibold m-0 mb-2">Where the numbers come from</h3>
            <ul className="m-0 pl-5 space-y-1 text-[15px] text-[var(--ink-soft)]">
              {data.about.sources.map((s, idx) => (
                <li key={idx}>{s}</li>
              ))}
            </ul>
          </div>

          <UnknownsBox items={data.about.limitations} />
        </div>
      </div>
    </div>
  );
}

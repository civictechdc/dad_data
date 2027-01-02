// How completely the states answer the federal survey: each state's score, and the finding about the ones that left
// the most out. Pure functions over the loaded store.

import { cleanNumeric, computeQuantiles, erratumMatchesPlace, formatMeasureValue, isDataError } from './analytics.js';
import { HIGH_REPORTING_THRESHOLD, LOW_REPORTING_THRESHOLD, MEASURE_SPECS, str, type CoreStore } from './core-store.js';
import { CHECKS_GLOSSARY, countChecks, ELECTION_OFFICE_LINK, FINDING_RULES, isPresent, KIND_LABEL, median, pageOf } from './finding-parts.js';
import { countOf, fractionWords, makeCheck, yearSpan } from './narrative.js';
import { sameQuestions } from './survey-series.js';
import type { CheckItem, ContextNote, FindingDetail, TimeSeriesPoint } from './types.js';

/**
 * Canonical EAVS reporting completeness summary across 50 states + D.C.
 * Shared across Home, Missing Data question, and Missing Data finding so thresholds
 * (statesBelow80) and medians never diverge.
 */
export function buildStateReportingSummary(store: CoreStore, year: number) {
  const states = Array.from(store.statesByAbbr.values())
    .filter((s) => !s.isTerritory)
    .flatMap((st) => {
      const row = store.scoreStateByStateYear.get(`${year}:${st.abbr}`);
      const rep = cleanNumeric(row?.reported_of_applicable_share, { maxRate: 1 });
      // A state without a score didn't answer 0%. It has no place in the count, the order or the typical state.
      if (rep === null) return [];
      const na = cleanNumeric(row?.not_available_of_applicable_share, { maxRate: 1 }) ?? 0;
      const blank = cleanNumeric(row?.blank_and_anomaly_of_applicable_share, { maxRate: 1 }) ?? 0;
      const nappl = cleanNumeric(row?.not_applicable_share, { maxRate: 1 }) ?? 0;
      return [{
        stateAbbr: st.abbr,
        stateName: st.name,
        reported: rep,
        reportedPct: Math.round(rep * 1000) / 10,
        notAvailablePct: Math.round(na * 1000) / 10,
        blankPct: Math.round(blank * 1000) / 10,
        notApplicablePct: Math.round(nappl * 1000) / 10,
        tier: str(row?.completeness_tier) || 'unscored',
        jurisdictions: cleanNumeric(row?.jurisdictions) ?? 0,
      }];
    });
  const q = computeQuantiles(states.map((s) => s.reported));
  const below80 = states.filter((s) => s.reported < LOW_REPORTING_THRESHOLD).sort((a, b) => a.reported - b.reported);
  const above90 = states.filter((s) => s.reported >= HIGH_REPORTING_THRESHOLD);
  const sortedAsc = [...states].sort((a, b) => a.reported - b.reported);
  const sortedDesc = [...states].sort((a, b) => b.reportedPct - a.reportedPct);
  return {
    states: sortedDesc,
    sortedAsc,
    below80,
    above90Count: above90.length,
    below80Count: below80.length,
    median: q?.median ?? null,
    medianPct: Math.round(((q?.median ?? 0) * 1000)) / 10,
    p25: q?.p25 ?? null,
    p75: q?.p75 ?? null,
    lowestState: sortedAsc[0] ?? null,
  };
}

/** Years the state reporting score covers, oldest first. */
export function scoreYears(store: CoreStore): number[] {
  return [...new Set([...store.scoreStateByStateYear.keys()].map((k) => Number(k.split(':')[0])))].sort((a, b) => a - b);
}

export function buildMissingFinding(store: CoreStore): FindingDetail | null {
  const years = scoreYears(store);
  const year = store.latestYear;
  if (!years.includes(year)) return null;
  const question = pageOf('missing');
  const spec = MEASURE_SPECS.reporting_score!;
  const rep = buildStateReportingSummary(store, year);
  const low = rep.below80;
  if (low.length === 0) return null;

  const cutPct = Math.round(LOW_REPORTING_THRESHOLD * 100);
  // Surveys add questions, so scores of different years can be compared only on the questions that all of them asked. A state
  // without a score on those has none to compare. Its whole score is of other questions, and would look like a fall.
  const comparable = (abbr: string, yr: number) => sameQuestions(store, abbr, yr)?.mainAnswered ?? null;
  const [same] = store.reportingTrend.same.values();
  const sameOnes = `the ${same ? `${same.mainQuestions} ` : ''}main questions that every survey asked`;
  const longerSurvey = 'Later surveys have more questions, so years can be compared only on the ones that every survey asked.';
  const pct = (v: number | null) => (v === null ? 'No score' : formatMeasureValue(v, 'score'));
  const priorYear = [...years].reverse().find((y) => y < year) ?? null;

  // The same states every year, so that the typical one doesn't move because a state has no score in one of them.
  const inEveryYear = rep.states.filter((s) => years.every((yr) => comparable(s.stateAbbr, yr) !== null));
  const hasTrend = inEveryYear.length >= FINDING_RULES.minYearCoverage * rep.states.length;
  const series: TimeSeriesPoint[] = (hasTrend ? years : []).map((yr) => {
    const q = computeQuantiles(inEveryYear.map((s) => comparable(s.stateAbbr, yr)));
    return { year: yr, value: q?.median ?? null, peerMedian: null, peerP25: q?.p25 ?? null, peerP75: q?.p75 ?? null };
  });

  const countyMedians = low
    .map((s) => median((store.countiesByYear.get(year) ?? []).filter((c) => c.stateAbbr === s.stateAbbr).map((c) => c.reportingPct)))
    .filter(isPresent);
  const lowCountyStates = countyMedians.filter((m) => m < LOW_REPORTING_THRESHOLD).length;
  // Each state's card and the check on the election before have the same two scores. A state without both agrees with nothing,
  // and most of the states need both before the check can tell.
  const compared = low.map((s) => ({ ...s, before: priorYear === null ? null : comparable(s.stateAbbr, priorYear), now: comparable(s.stateAbbr, year) }));
  const isLow = (score: number | null) => score !== null && score < LOW_REPORTING_THRESHOLD;
  const withBoth = compared.filter((s) => s.before !== null && s.now !== null).length;
  const lowBoth = compared.filter((s) => isLow(s.before) && isLow(s.now)).length;
  const canTell = withBoth * 2 > low.length;
  const canCompare = low.some((s) => years.some((yr) => comparable(s.stateAbbr, yr) !== null));
  const lowAbbrs = new Set(low.map((s) => s.stateAbbr));
  const others = rep.states.filter((s) => !lowAbbrs.has(s.stateAbbr));
  const withErrata = (group: Array<{ stateAbbr: string }>) =>
    group.filter((s) =>
      (store.errataByState.get(s.stateAbbr) ?? []).some(
        (e) => isDataError(e) && erratumMatchesPlace(e, { stateAbbr: s.stateAbbr, year }),
      ),
    ).length;

  // The headline is this count of states, so neither it nor its counties can check it.
  const basis: ContextNote[] = [
    {
      id: 'state-score',
      source: `State reporting scores, ${year}`,
      plainSummary: `${countOf(low.length, 'state')} answered fewer than ${cutPct} in every 100 of the main questions that apply to them. The typical state answered ${rep.median === null ? 'an unknown share' : Math.round(rep.median * 100)}.`,
      technicalDetail: `Lowest: ${rep.sortedAsc.slice(0, 5).map((s) => `${s.stateAbbr} ${pct(s.reported)}`).join(', ')}.`,
    },
    ...(countyMedians.length > 0
      ? [
          {
            id: 'county-scores',
            source: `County reporting scores, ${year}`,
            plainSummary: `The typical county was also below ${cutPct} in ${lowCountyStates} of these ${countyMedians.length} states, so the gaps are not from a few large offices.`,
            technicalDetail: 'Median county reported_of_applicable_share within each listed state.',
          },
        ]
      : []),
  ];

  const checks: CheckItem[] = [
    makeCheck(
      'election-before',
      priorYear === null ? 'The election before' : `State reporting scores, ${priorYear}`,
      canTell ? lowBoth * 2 > low.length : null,
      canTell
        ? `${lowBoth} of these ${low.length} states ${lowBoth === 1 ? 'was' : 'were'} below ${cutPct} in both ${priorYear} and ${year}, on the questions that every survey asked.`
        : 'Too few of these states have two scores on the same questions to compare.',
      `n=${withBoth} with a ${priorYear ?? 'prior'} and a ${year} score on those questions.`,
    ),
  ];
  const counts = countChecks(checks);

  const lowest = rep.lowestState;
  const id = `pattern-missing-reporting-${year}`;
  const sentence =
    `The typical state answered ${rep.median === null ? 'most' : `${Math.round(rep.median * 100)} in every 100`} of the survey's main questions that apply to it in ${year}.` +
    (lowest ? ` ${lowest.stateName} answered the fewest, at ${Math.round(lowest.reported * 100)}.` : '');

  return {
    id,
    kind: 'pattern',
    kindLabel: KIND_LABEL.pattern,
    questionSlug: question.slug,
    questionTitle: question.title,
    topicSlug: question.topic.slug,
    topicName: question.topic.name,
    title: `${countOf(low.length, 'state')} left more than ${fractionWords(1 - LOW_REPORTING_THRESHOLD)} of the ${year} federal election survey's main questions unanswered`,
    subtitle: `${sentence} Where an answer is missing, this survey can't tell us that part.`,
    plainSentence: sentence,
    placeName: countOf(low.length, 'state'),
    statesNamed: low.map((s) => s.stateAbbr),
    stateAbbr: null,
    countyFips: null,
    year,
    ...counts,
    status: 'lower',
    statusLabel: 'Lower than most',
    headlineNumber: countOf(low.length, 'state'),
    technicalStat: `${low.length} of ${rep.states.length} below ${cutPct}%; median ${pct(rep.median)}; lowest ${lowest?.stateAbbr ?? 'n/a'} (${pct(lowest?.reported ?? null)})`,
    measureKey: spec.key,
    measureLabel: spec.label,
    measureUnit: spec.unit,
    value: rep.median,
    peerMedian: rep.median,
    peerP25: rep.p25,
    peerP75: rep.p75,
    peerGroupLabel: '50 states and D.C.',
    peerCount: rep.states.length,
    wilsonCI: null,
    formattedWilsonCI: null,
    zScore: null,
    numerator: null,
    denominator: null,
    reportingScore: rep.median,
    series,
    seriesLabel: 'Typical state, same questions each year',
    seriesDescription: hasTrend
      ? `The typical state's reporting score, ${yearSpan(years)}, on ${sameOnes}. We leave newer ones out, so that a longer survey doesn't look like a fall. The band shows where the middle half of states fall.`
      : `${longerSurvey} We have scores on those for too few states.`,
    csvExportUrl: `/api/findings/${id}/export.csv`,
    stateMultiples: {
      heading: 'Which states left the most out?',
      description:
        `Each state below ${cutPct} in every 100 in ${year}, with its score. ` +
        (canCompare ? `Its line shows how it moved since ${years[0]} on ${sameOnes}.` : `${longerSurvey} We have no scores on those for these states.`),
      unit: 'score',
      initialVisibleCount: 8,
      items: compared.map(({ before, now, ...s }) => {
        const pts = years.map((yr) => ({ year: yr, value: comparable(s.stateAbbr, yr) }));
        const onlyNewer = now !== null && !isLow(now);
        const dropped = before !== null && !isLow(before);
        const improved = now !== null && before !== null && !dropped && now - before > 0.02;
        return {
          stateAbbr: s.stateAbbr,
          stateName: s.stateName,
          headline: pct(s.reported),
          eventYear: null,
          // Where no state has a score to compare, the text above the cards says so once.
          tag: !canCompare ? '' : now === null ? 'NO SCORE ON THE SAME QUESTIONS' : onlyNewer ? 'LOW ON NEWER QUESTIONS' : dropped ? `FELL BELOW ${cutPct}%` : improved ? 'ROSE, STILL LOW' : before === null ? 'NO EARLIER SCORE' : `STAYED BELOW ${cutPct}%`,
          tone: now === null || onlyNewer || before === null ? ('neutral' as const) : improved ? ('blue' as const) : ('orange' as const),
          beforeValue: before,
          afterValue: now,
          formattedBefore: pct(before),
          formattedAfter: pct(now),
          points: pts,
        };
      }),
    },
    basis,
    checks,
    secondSource: null,
    context: [
      {
        id: 'known-errors',
        source: 'Our list of known reporting errors',
        plainSummary: `${withErrata(low)} of these ${low.length} states also have an error on our list for ${year}, and so do ${withErrata(others)} of the ${others.length} others.`,
        technicalDetail: `${store.errataRows.length.toLocaleString('en-US')} entries in the public list, all years.`,
      },
      {
        id: 'blank-not-zero',
        source: 'How we handle blanks',
        plainSummary: 'We never count a blank as zero. “Not available” and blank answers lower the reporting score. An empty row for “other” kinds doesn’t, because most offices have nothing to put in it. Questions that do not apply are left out of both the score and every rate.',
        technicalDetail: 'EAVS codes -99 (not available), -88 (does not apply), and genuine 0 are kept strictly apart. Only -99 and non-other blank/anomaly cells lower the reporting score; -88, -77 (valid skip), and blank_other cells are excluded from applicable_cells.',
      },
    ],
    unknowns: [
      'What the missing answers would have shown.',
      'Why a question was left out. Some state systems do not track the detail the survey asks for.',
      'Whether the state publishes the same number somewhere else.',
    ],
    action: {
      heading: 'What can I do?',
      body: 'If your state is on this list: ask your election office whether it keeps these numbers and will report them next time.',
      links: [ELECTION_OFFICE_LINK],
    },
    glossary: [
      { term: 'Reporting score', plain: spec.description },
      CHECKS_GLOSSARY,
    ],
    nextLinks: [
      { label: question.title, description: question.shortDesc, to: question.path },
      {
        label: 'Known reporting errors',
        description: `The ${store.errataRows.length.toLocaleString('en-US')} problems we know about, and what we do with each.`,
        to: '/how-we-know#errata',
      },
    ],
  };
}

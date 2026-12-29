/**
 * Findings that are seen across states: leaving ERIC, machines with no paper record, and unanswered survey
 * questions. Pure functions over the loaded tables. Entry point: buildPatternFindings.
 */
import {
  classifyStateTrajectory,
  cleanNumeric,
  computeQuantiles,
  erratumMatchesPlace,
  formatMeasureValue,
} from './analytics.js';
import {
  buildDreAuditSummary,
  buildStateReportingSummary,
  computeStateMetric,
  LOW_REPORTING_THRESHOLD,
  MEASURE_SPECS,
  SURVEY_ITEM_YEAR,
  type CoreStore,
} from './core-store.js';
import {
  CHECKS_GLOSSARY,
  countChecks,
  ELECTION_OFFICE_LINK,
  FINDING_RULES,
  fromAnotherRecord,
  isListed,
  isPresent,
  KIND_LABEL,
  median,
  pageOf,
  stateNameOf,
} from './finding-rules.js';
import {
  changeDirection,
  countOf,
  fractionWords,
  joinWithLimit,
  joinWords,
  makeCheck,
  perHundred,
  perHundredShort,
  yearSpan,
} from './narrative.js';
import type { CheckItem, ContextNote, FindingDetail, StateMultipleItem, TimeSeriesPoint } from './types.js';

// ---------------------------------------------------------------------------
// Seen across states: leaving ERIC
// ---------------------------------------------------------------------------

function ericGroups(store: CoreStore) {
  const cutoff = `${store.latestYear}-12-31`;
  const field = (r: Record<string, string>, k: string) => (r[k] ?? '').trim();
  const exitYearByState = new Map<string, number>();
  for (const r of store.ericTimeline) {
    const exit = field(r, 'exit_effective_date');
    if (exit && exit <= cutoff) {
      exitYearByState.set(field(r, 'state_abbr').toUpperCase(), Number(exit.slice(0, 4)));
    }
  }
  const stayed = new Set<string>();
  for (const r of store.ericTimeline) {
    const abbr = field(r, 'state_abbr').toUpperCase();
    const join = field(r, 'join_date');
    if (abbr && !exitYearByState.has(abbr) && join && join <= cutoff) stayed.add(abbr);
  }
  return { exitYearByState, left: [...exitYearByState.keys()].sort(), stayed: [...stayed].sort() };
}

/** The year most states left. Ties go to the earlier year. */
function mostCommon(years: number[]): number {
  const counts = new Map<number, number>();
  for (const y of years) counts.set(y, (counts.get(y) ?? 0) + 1);
  return [...counts.entries()].sort((a, b) => b[1] - a[1] || a[0] - b[0])[0]![0];
}

function buildEricFinding(store: CoreStore): FindingDetail | null {
  const year = store.latestYear;
  const question = pageOf('removals');
  const spec = MEASURE_SPECS.purge_rate!;
  const { exitYearByState, left, stayed } = ericGroups(store);
  if (left.length < 3 || stayed.length < 3) return null;

  const exitYears = [...exitYearByState.values()];
  const eventYear = mostCommon(exitYears);
  const beforeYear = store.availableYears.find((y) => y < eventYear);
  if (beforeYear === undefined || beforeYear === year) return null;
  const years = store.availableYears.slice(0, FINDING_RULES.patternElections).sort((a, b) => a - b);

  const rates = (group: string[], yr: number, key: string) =>
    group.map((abbr) => computeStateMetric(store, abbr, yr, key).value).filter(isPresent);
  const points = years.map((yr) => {
    const a = rates(left, yr, 'purge_rate');
    const b = rates(stayed, yr, 'purge_rate');
    return { year: yr, groupA: median(a), groupB: median(b), groupACount: a.length, groupBCount: b.length };
  });
  const now = points.find((p) => p.year === year);
  const before = points.find((p) => p.year === beforeYear);
  if (!now || !before || now.groupA === null || now.groupB === null || before.groupA === null || before.groupB === null) {
    return null;
  }

  const tol = FINDING_RULES.groupTolerance;
  const level = now.groupA - now.groupB > tol ? 'more' : now.groupB - now.groupA > tol ? 'fewer' : 'about as many';
  const changeLeft = now.groupA - before.groupA;
  const changeStayed = now.groupB - before.groupB;
  const gapNow = now.groupA - now.groupB;
  const gapBefore = before.groupA - before.groupB;
  const move = (d: number) => (d > tol ? 'rose' : d < -tol ? 'fell' : 'stayed about the same');

  const pct = (v: number | null) => formatMeasureValue(v, 'percent');
  const pairs = left
    .map((abbr) => ({
      b: computeStateMetric(store, abbr, beforeYear, 'purge_rate').value,
      a: computeStateMetric(store, abbr, year, 'purge_rate').value,
    }))
    .filter((x): x is { b: number; a: number } => x.a !== null && x.b !== null);
  const roseCount = pairs.filter((x) => x.a - x.b > tol * 2).length;

  const notVotingLeft = median(rates(left, year, 'nonvoting_removal_rate'));
  const notVotingStayed = median(rates(stayed, year, 'nonvoting_removal_rate'));
  const churnRatio = (group: string[]) =>
    median((store.countiesByYear.get(year) ?? []).filter((c) => group.includes(c.stateAbbr)).map((c) => c.purgeChurnRatio));
  const churnLeft = churnRatio(left);
  const churnStayed = churnRatio(stayed);
  const higher = (a: number | null, b: number | null) => (a === null || b === null ? null : a > b);

  // The headline is this gap, and people removed after no reply and no vote are part of it, so neither can check it.
  const basis: ContextNote[] = [
    {
      id: 'level',
      source: `Federal election survey, ${year}`,
      plainSummary: `In the typical state that left, ${perHundredShort(now.groupA)} registered voters were taken off the list. In the typical state that stayed, it was ${perHundredShort(now.groupB)}.`,
      technicalDetail: `Median A12a ÷ A1a: left ${pct(now.groupA)} (n=${now.groupACount}), stayed ${pct(now.groupB)} (n=${now.groupBCount}).`,
    },
    {
      id: 'not-voting',
      source: 'Federal election survey, removals after no reply and no vote',
      plainSummary:
        notVotingLeft === null || notVotingStayed === null
          ? 'Too few states said how many people were removed after no reply and no vote.'
          : `Removals after no reply and no vote were ${notVotingLeft > notVotingStayed ? 'higher' : 'lower'} in states that left: ${perHundredShort(notVotingLeft)}, compared with ${perHundredShort(notVotingStayed)}.`,
      technicalDetail: `Median A12e ÷ A1a: left ${pct(notVotingLeft)}, stayed ${pct(notVotingStayed)}.`,
    },
  ];

  const checks: CheckItem[] = [
    makeCheck(
      'change',
      `The election before, ${beforeYear}`,
      changeLeft - changeStayed > tol,
      `Since ${beforeYear}, removals ${move(changeLeft)} in states that left and ${move(changeStayed)} in states that stayed.`,
      `Left ${pct(before.groupA)} → ${pct(now.groupA)}; stayed ${pct(before.groupB)} → ${pct(now.groupB)}; gap ${(gapBefore * 100).toFixed(2)} → ${(gapNow * 100).toFixed(2)} points.`,
    ),
    makeCheck(
      'each-state',
      'Each state that left, one by one',
      pairs.length === 0 ? null : roseCount * 2 > pairs.length,
      `Removals rose in ${roseCount} of the ${pairs.length} states that left and reported both years.`,
      `Counted as a rise when the rate grew by more than ${(tol * 200).toFixed(1)} points from ${beforeYear} to ${year}.`,
    ),
    fromAnotherRecord(makeCheck(
      'expected-moves',
      'Moves from tax returns (IRS) and deaths (Census Bureau)',
      higher(churnLeft, churnStayed),
      churnLeft === null || churnStayed === null
        ? 'We have no estimate of expected moves and deaths for one of the groups.'
        : `Compared with how many people moved or died, the typical county removed ${churnLeft.toFixed(1)} times as many in states that left, and ${churnStayed.toFixed(1)} times as many in states that stayed.`,
      `County median purge_vs_expected_churn_ratio: left ${churnLeft?.toFixed(2) ?? 'n/a'}, stayed ${churnStayed?.toFixed(2) ?? 'n/a'}.`,
    )),
  ];
  const counts = countChecks(checks);

  const makeItem = (abbr: string): StateMultipleItem | null => {
    const st = store.statesByAbbr.get(abbr);
    if (!st || st.isTerritory) return null;
    const pts = years.map((yr) => ({ year: yr, value: computeStateMetric(store, abbr, yr, 'purge_rate').value }));
    if (pts.every((p) => p.value === null)) return null;
    const b = pts.find((p) => p.year === beforeYear)?.value ?? null;
    const a = pts.find((p) => p.year === year)?.value ?? null;
    const exitYear = exitYearByState.get(abbr) ?? null;
    const traj = classifyStateTrajectory(b, a, {
      hasPolicyChange: exitYear !== null,
      riseLabel: 'ROSE AFTER LEAVING',
      fallLabel: 'FELL AFTER LEAVING',
      steadyLabel: 'ABOUT THE SAME',
      noChangeLabel: 'STAYED IN ERIC',
      threshold: tol * 2,
    });
    return {
      stateAbbr: abbr,
      stateName: st.name,
      eventYear: exitYear,
      tag: traj.tag,
      tone: traj.tone,
      beforeValue: b,
      afterValue: a,
      formattedBefore: pct(b),
      formattedAfter: pct(a),
      points: pts,
    };
  };
  const byLatest = (x: StateMultipleItem, y: StateMultipleItem) => (y.afterValue ?? -1) - (x.afterValue ?? -1);
  const toneRank = { orange: 0, blue: 1, neutral: 2 } as const;
  const leftItems = left
    .map(makeItem)
    .filter((x): x is StateMultipleItem => x !== null)
    .sort((x, y) => toneRank[x.tone] - toneRank[y.tone] || byLatest(x, y));
  const stayedItems = stayed.map(makeItem).filter((x): x is StateMultipleItem => x !== null).sort(byLatest);

  const gapSentence =
    Math.abs(gapNow - gapBefore) <= tol
      ? `The gap was about the same in ${beforeYear}, before most of them left.`
      : Math.abs(gapNow) > Math.abs(gapBefore)
        ? `The gap was smaller in ${beforeYear}, before most of them left.`
        : `The gap was already there in ${beforeYear}, before most of them left, and it was wider then.`;
  const sentence = `In ${year}, the typical state that left ERIC took ${perHundred(now.groupA)} registered voters off its list. The typical state that stayed took ${perHundredShort(now.groupB)}.`;
  const id = `pattern-eric-removals-${year}`;
  // "More now" would suggest that leaving caused it, so say so when the difference is older than that.
  const olderGap = level === 'more' && gapBefore > tol && gapNow - gapBefore <= tol;
  const title = olderGap
    ? 'States that left a shared voter list program were already taking more people off their lists before most of them left'
    : level === 'about as many'
      ? 'States that left a shared voter list program took about as many people off their lists as states that stayed'
      : `States that left a shared voter list program took ${level} people off their lists than states that stayed`;

  return {
    id,
    kind: 'pattern',
    kindLabel: isListed({ kind: 'pattern', ...counts }) ? KIND_LABEL.pattern : 'The records disagree',
    questionSlug: question.slug,
    questionTitle: question.title,
    topicSlug: question.topic.slug,
    topicName: question.topic.name,
    title,
    subtitle: `${sentence} ${gapSentence}`,
    plainSentence: sentence,
    placeName: countOf(left.length, 'state'),
    statesNamed: [...left],
    stateAbbr: null,
    countyFips: null,
    year,
    ...counts,
    status: level === 'more' ? 'higher' : level === 'fewer' ? 'lower' : 'typical',
    statusLabel: level === 'more' ? 'Higher' : level === 'fewer' ? 'Lower' : 'Typical',
    headlineNumber: pct(now.groupA),
    technicalStat: `Median of states: left ERIC ${pct(now.groupA)} (n=${now.groupACount}) vs stayed ${pct(now.groupB)} (n=${now.groupBCount})`,
    measureKey: spec.key,
    measureLabel: spec.label,
    measureUnit: spec.unit,
    value: now.groupA,
    peerMedian: now.groupB,
    peerP25: null,
    peerP75: null,
    peerGroupLabel: 'states that stayed in ERIC',
    peerCount: now.groupBCount,
    wilsonCI: null,
    formattedWilsonCI: null,
    zScore: null,
    numerator: null,
    denominator: null,
    reportingScore: null,
    series: points.map((p) => ({ year: p.year, value: p.groupA, peerMedian: p.groupB, peerP25: null, peerP75: null })),
    seriesDescription: `Removals in the typical state of each group, ${yearSpan(years)}. The dashed line marks ${eventYear}, when most of these states left.`,
    csvExportUrl: `/api/findings/${id}/export.csv`,
    groupComparison: {
      groupALabel: `States that left ERIC (${left.length})`,
      groupBLabel: `States that stayed (${stayed.length})`,
      eventYear,
      eventLabel: `States left ERIC (${yearSpan(exitYears)})`,
      points,
    },
    stateMultiples: {
      heading: 'Did every state follow the pattern?',
      eventWord: 'Left',
      description: `No. Of the ${pairs.length} states that left and reported both years, removals rose in ${roseCount}. States that left come first. States that don't fit the pattern stay in the list.`,
      unit: 'percent',
      initialVisibleCount: 8,
      items: [...leftItems, ...stayedItems],
    },
    basis,
    checks,
    context: [
      {
        id: 'who-left',
        source: 'ERIC membership records',
        plainSummary: `${left.length} states left in ${yearSpan(exitYears)}: ${joinWords(left.map((a) => stateNameOf(store, a)))}.`,
        technicalDetail: `Effective exit dates on or before the end of ${year}, from eric_membership_timeline.csv.`,
      },
      {
        id: 'other-changes',
        source: 'Still possible',
        plainSummary: 'Some of these states also changed other voter list rules in the same years. We have not ruled that out.',
        technicalDetail: 'No adjustment is made for other list-maintenance laws.',
      },
    ],
    unknowns: [
      'Whether leaving ERIC caused any difference. This shows what happened after states left, not why.',
      'Whether anyone was taken off by mistake. The records count removals, not errors.',
      `What happened after ${year}. The survey has no newer numbers yet.`,
    ],
    action: {
      heading: 'What does this mean for policy?',
      body: `This shows what happened after states left. It does not prove that leaving changed how many people were removed. ${gapSentence}`,
      links: [
        { label: 'Compare these states', href: `/explore?measure=purge_rate&level=state&year=${year}` },
      ],
    },
    glossary: [
      {
        term: 'ERIC',
        plain: 'The Electronic Registration Information Center, a group of states that share voter list records to spot people who moved or died.',
      },
      {
        term: 'Taken off the voter list',
        plain: 'No longer registered at that address. The usual reasons are a move, a death, or not voting after a mailed address check.',
        officialCode: `EAVS ${SURVEY_ITEM_YEAR}, A12a ÷ A1a`,
      },
      CHECKS_GLOSSARY,
    ],
    nextLinks: [
      { label: question.title, description: question.shortDesc, to: question.path },
      { label: 'Chart and compare', description: 'Compare every state or county on voter list removals.', to: `/explore?measure=purge_rate&year=${year}` },
      { label: 'How we rank findings', description: 'What a check is, and what it takes to be listed here.', to: '/how-we-know' },
    ],
  };
}

// ---------------------------------------------------------------------------
// Seen across states: machines with no paper record
// ---------------------------------------------------------------------------

function buildPaperlessFinding(store: CoreStore): FindingDetail | null {
  const year = store.equipmentYear;
  const question = pageOf('equipment');
  const dre = buildDreAuditSummary(store);
  if (dre.standaloneTotal === 0) return null;

  const years = store.availableYears
    .filter((y) => y <= year)
    .slice(0, FINDING_RULES.patternElections)
    .sort((a, b) => a - b);
  const series: TimeSeriesPoint[] = years.map((yr) => {
    let using = 0;
    let all = 0;
    for (const st of store.statesByAbbr.values()) {
      if (st.isTerritory) continue;
      const row = store.mart5ByStateYear.get(`${yr}:${st.abbr}`);
      const p = cleanNumeric(row?.eavs_paperless_dre_jurisdictions);
      const t = cleanNumeric(row?.eavs_jurisdiction_count);
      if (p !== null && t !== null && t > 0) {
        using += p;
        all += t;
      }
    }
    return {
      year: yr,
      value: all > 0 ? using / all : null,
      peerMedian: null,
      peerP25: null,
      peerP75: null,
      numerator: using,
      denominator: all,
    };
  });
  const last = series[series.length - 1];
  const first = series.find((s) => s.value !== null);
  const states = [...dre.standaloneStates].sort((a, b) => b.verifiedStandalone - a.verifiedStandalone);
  const names = states.map((s) => s.stateName);
  const named = states.map((s) => `${s.verifiedStandalone} in ${s.stateName}`);
  const partOf = (s: (typeof states)[number]) => {
    const all = cleanNumeric(store.mart5ByStateYear.get(`${year}:${s.stateAbbr}`)?.eavs_jurisdiction_count);
    if (all === null || all < s.verifiedStandalone) return `${s.verifiedStandalone} in ${s.stateName}`;
    return all === s.verifiedStandalone ? `all ${all} in ${s.stateName}` : `${s.verifiedStandalone} of ${all} in ${s.stateName}`;
  };
  const shares = joinWords(states.map(partOf));

  const both = dre.allRows.reduce((s, r) => s + r.agreePaperless, 0);
  const either = both + dre.totalDiscrepancies;
  const overlap = either > 0 ? both / either : null;
  const priorYear = years[years.length - 2] ?? null;
  const priorReported =
    priorYear === null
      ? []
      : states.filter(
          (s) => (cleanNumeric(store.mart5ByStateYear.get(`${priorYear}:${s.stateAbbr}`)?.eavs_paperless_dre_jurisdictions) ?? 0) > 0,
        );

  // The headline's count comes from this list, so it can't check itself.
  const basis: ContextNote[] = [
    {
      id: 'inventory',
      source: `Verified Voting machine inventory, ${year}`,
      plainSummary: `An independent inventory lists ${countOf(dre.standaloneTotal, 'local election office')} where voters used these machines: ${joinWords(named)}.`,
      technicalDetail: `verifier_standalone_paperless_dre_count: ${states.map((s) => `${s.stateAbbr} ${s.verifiedStandalone}`).join(', ')}.`,
    },
  ];

  const checks: CheckItem[] = [
    makeCheck(
      'survey',
      `Federal election survey, ${year}`,
      overlap === null ? null : overlap >= FINDING_RULES.inventoryOverlap,
      `The survey and the inventory name ${either} offices between them; ${both} are in both.`,
      dre.discrepancyStates.map((d) => `${d.stateAbbr}: ${d.eavsOnly} survey only, ${d.verifierOnly} inventory only`).join('; ') || 'No differences.',
    ),
    makeCheck(
      'election-before',
      priorYear === null ? 'The election before' : `Federal election survey, ${priorYear}`,
      priorYear === null ? null : priorReported.length * 2 > states.length,
      priorYear === null
        ? 'No earlier election to compare with.'
        : `${priorReported.length === states.length ? (states.length === 2 ? 'Both states' : 'All of these states') : `${priorReported.length} of these ${states.length} states`} also reported such machines in ${priorYear}.`,
      priorReported.map((s) => s.stateAbbr).join(', ') || 'None.',
    ),
  ].map(fromAnotherRecord);
  const counts = countChecks(checks);

  const lawRows = states.map((s) => store.lawPanelByStateYear.get(`${year}:${s.stateAbbr}`));
  const auditStates = states.filter((_, i) => Boolean(lawRows[i]?.vv_audit_statute_required_flag)).map((s) => s.stateName);
  const missingNames = dre.missingEavsStates.map((s) => s.stateName);
  const id = `pattern-paperless-dre-audit-${year}`;
  const trend =
    first && last && first.value !== null && last.value !== null && first.year !== last.year
      ? changeDirection(first.value, last.value, FINDING_RULES.sameAsBefore)
      : null;

  return {
    id,
    kind: 'pattern',
    kindLabel: KIND_LABEL.pattern,
    questionSlug: question.slug,
    questionTitle: question.title,
    topicSlug: question.topic.slug,
    topicName: question.topic.name,
    title: `${countOf(dre.standaloneTotal, 'election office')} in ${joinWithLimit(names, 3)} used voting machines that keep no paper record`,
    subtitle: `In ${year}, these local offices had machines that store votes without printing them: ${shares}. If a count is questioned, there is no paper to check it against.`,
    plainSentence: `In ${year}, these local offices had machines that store votes without printing them: ${shares}.`,
    placeName: countOf(states.length, 'state'),
    statesNamed: states.map((s) => s.stateAbbr),
    stateAbbr: null,
    countyFips: null,
    year,
    ...counts,
    status: 'higher',
    statusLabel: KIND_LABEL.pattern,
    headlineNumber: countOf(dre.standaloneTotal, 'election office'),
    technicalStat: `${dre.standaloneTotal} Verified Voting standalone paperless DRE jurisdictions in ${countOf(states.length, 'state')}; ${dre.totalDiscrepancies} differ from EAVS; ${dre.hybridTotal} hybrid assistive in ${dre.hybridStates.map((s) => s.stateAbbr).join(', ') || 'no state'}`,
    measureKey: 'paperless_dre_share',
    measureLabel: 'Places reporting machines with no paper record',
    measureUnit: 'percent',
    value: last?.value ?? null,
    peerMedian: null,
    peerP25: null,
    peerP75: null,
    peerGroupLabel: 'election offices in 50 states and D.C.',
    peerCount: last?.denominator ?? 0,
    wilsonCI: null,
    formattedWilsonCI: null,
    zScore: null,
    numerator: last?.numerator ?? null,
    denominator: last?.denominator ?? null,
    reportingScore: null,
    series,
    seriesLabel: 'Election offices reporting machines with no paper record',
    seriesDescription: `The share of all election offices that told the federal survey they used these machines, ${yearSpan(years)}.`,
    csvExportUrl: `/api/findings/${id}/export.csv`,
    basis,
    checks,
    context: [
      ...(trend && first && last && first.value !== null && last.value !== null
        ? [
            {
              id: 'trend',
              source: `Federal election survey, ${yearSpan(years)}`,
              plainSummary: `These machines are ${trend === 'fell' ? 'less common than they were' : trend === 'rose' ? 'more common than they were' : 'about as common as before'}: ${perHundredShort(first.value)} offices reported them in ${first.year}, and ${perHundredShort(last.value)} in ${last.year}.`,
              technicalDetail: 'eavs_paperless_dre_jurisdictions ÷ eavs_jurisdiction_count, 50 states and D.C.',
            },
          ]
        : []),
      {
        id: 'audit-law',
        source: 'State audit laws',
        plainSummary:
          auditStates.length > 0
            ? `In ${year}, ${joinWords(auditStates)} required a check of results after elections${auditStates.length < names.length ? `; we found no such law in ${joinWords(names.filter((x) => !auditStates.includes(x)))}` : ''}. Without paper, no check can compare ballots with the machine count.`
            : `We found no law in ${joinWords(names)} that requires a check of results by hand after elections.`,
        technicalDetail: 'vv_audit_statute_required_flag in the state law panel.',
      },
      ...(dre.hybridTotal > 0
        ? [
            {
              id: 'hybrid',
              source: 'Counted separately',
              plainSummary: `${countOf(dre.hybridTotal, 'election office')} in ${joinWords(dre.hybridStates.map((s) => s.stateName))} used a machine that scans paper ballots and also has a paperless option for voters with disabilities. They are not in this count.`,
              technicalDetail: 'verifier_hybrid_paperless_dre_count.',
            },
          ]
        : []),
    ],
    unknowns: [
      'How many people voted on these machines. Some offices keep one for voters with disabilities while most people use paper.',
      'Whether any count was wrong. Having no paper record means it is harder to check, not that something went wrong.',
      ...(missingNames.length > 0 ? [`What offices in ${joinWithLimit(missingNames, 3)} use, according to the federal survey. They left the question blank.`] : []),
    ],
    action: {
      heading: 'What does this mean for policy?',
      body: `Most of the remaining places are in ${names[0]}. A paper record lets officials check the machine count by hand after an election.`,
      links: [{ label: 'See what people vote on', href: question.path }],
    },
    glossary: [
      {
        term: 'Machine with no paper record',
        plain: "Voters pick on a screen and the vote is stored in the machine. Nothing is printed for the voter to check. Officials call it a “paperless DRE.”",
      },
      { term: 'Audit', plain: 'A check of the machine count, often by counting some paper ballots by hand.' },
      CHECKS_GLOSSARY,
    ],
    nextLinks: [
      { label: question.title, description: question.shortDesc, to: question.path },
      ...states.slice(0, 2).map((s) => ({
        label: `Everything about ${s.stateName}`,
        description: 'Counties, rules and reporting score.',
        to: `/places/${s.stateAbbr.toLowerCase()}`,
      })),
    ],
  };
}

// ---------------------------------------------------------------------------
// Seen across states: unanswered survey questions
// ---------------------------------------------------------------------------

/** Years the state reporting score covers, oldest first. */
export function scoreYears(store: CoreStore): number[] {
  return [...new Set([...store.scoreStateByStateYear.keys()].map((k) => Number(k.split(':')[0])))].sort((a, b) => a - b);
}

function buildMissingFinding(store: CoreStore): FindingDetail | null {
  const years = scoreYears(store);
  const year = store.latestYear;
  if (!years.includes(year)) return null;
  const question = pageOf('missing');
  const spec = MEASURE_SPECS.reporting_score!;
  const rep = buildStateReportingSummary(store, year);
  const low = rep.below80;
  if (low.length === 0) return null;

  const cutPct = Math.round(LOW_REPORTING_THRESHOLD * 100);
  const scoreOf = (abbr: string, yr: number) =>
    cleanNumeric(store.scoreStateByStateYear.get(`${yr}:${abbr}`)?.reported_of_applicable_share, { maxRate: 1 });
  const pct = (v: number | null) => formatMeasureValue(v, 'score');
  const priorYear = [...years].reverse().find((y) => y < year) ?? null;

  const series: TimeSeriesPoint[] = years.map((yr) => {
    const q = computeQuantiles(rep.states.map((s) => scoreOf(s.stateAbbr, yr)));
    return { year: yr, value: q?.median ?? null, peerMedian: null, peerP25: q?.p25 ?? null, peerP75: q?.p75 ?? null };
  });

  const countyMedians = low
    .map((s) => median((store.countiesByYear.get(year) ?? []).filter((c) => c.stateAbbr === s.stateAbbr).map((c) => c.reportingPct)))
    .filter(isPresent);
  const lowCountyStates = countyMedians.filter((m) => m < LOW_REPORTING_THRESHOLD).length;
  const priorScores = priorYear === null ? [] : low.map((s) => scoreOf(s.stateAbbr, priorYear)).filter(isPresent);
  const lowBefore = priorScores.filter((v) => v < LOW_REPORTING_THRESHOLD).length;
  const lowAbbrs = new Set(low.map((s) => s.stateAbbr));
  const others = rep.states.filter((s) => !lowAbbrs.has(s.stateAbbr));
  const withErrata = (group: Array<{ stateAbbr: string }>) =>
    group.filter((s) =>
      (store.errataByState.get(s.stateAbbr) ?? []).some((e) => erratumMatchesPlace(e, { stateAbbr: s.stateAbbr, year })),
    ).length;

  // The headline is this count of states, so neither it nor its counties can check it.
  const basis: ContextNote[] = [
    {
      id: 'state-score',
      source: `State reporting scores, ${year}`,
      plainSummary: `${countOf(low.length, 'state')} answered fewer than ${cutPct} in every 100 questions that apply to them. The typical state answered ${rep.median === null ? 'an unknown share' : Math.round(rep.median * 100)}.`,
      technicalDetail: `Lowest: ${rep.sortedAsc.slice(0, 5).map((s) => `${s.stateAbbr} ${pct(s.reported)}`).join(', ')}.`,
    },
    // The same answers, split by county.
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
      priorScores.length === 0 ? null : lowBefore * 2 > priorScores.length,
      priorScores.length === 0
        ? 'There is no earlier score to compare with.'
        : `${lowBefore} of these states were also below ${cutPct} in ${priorYear}.`,
      `n=${priorScores.length} with a ${priorYear ?? 'prior'} score.`,
    ),
  ];
  const counts = countChecks(checks);

  const lowest = rep.lowestState;
  const id = `pattern-missing-reporting-${year}`;
  const sentence =
    `The typical state answered ${rep.median === null ? 'most' : `${Math.round(rep.median * 100)} in every 100`} questions that apply to it in ${year}.` +
    (lowest ? ` ${lowest.stateName} answered the fewest, at ${Math.round(lowest.reported * 100)}.` : '');

  return {
    id,
    kind: 'pattern',
    kindLabel: KIND_LABEL.pattern,
    questionSlug: question.slug,
    questionTitle: question.title,
    topicSlug: question.topic.slug,
    topicName: question.topic.name,
    title: `${countOf(low.length, 'state')} left more than ${fractionWords(1 - LOW_REPORTING_THRESHOLD)} of the ${year} federal election survey unanswered`,
    subtitle: `${sentence} Where answers are missing, nobody can tell from this survey how those elections ran.`,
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
    seriesLabel: 'Median state reporting score',
    seriesDescription: `The typical state's reporting score, ${yearSpan(years)}. The band shows where the middle half of states fall.`,
    csvExportUrl: `/api/findings/${id}/export.csv`,
    stateMultiples: {
      heading: 'Which states left the most out?',
      description: `Each state below ${cutPct} in every 100 in ${year}, and how its score moved since ${years[0]}.`,
      unit: 'score',
      initialVisibleCount: 8,
      items: low.map((s) => {
        const pts = years.map((yr) => ({ year: yr, value: scoreOf(s.stateAbbr, yr) }));
        const before = priorYear === null ? null : scoreOf(s.stateAbbr, priorYear);
        const dropped = before !== null && before >= LOW_REPORTING_THRESHOLD;
        const improved = before !== null && !dropped && s.reported - before > 0.02;
        return {
          stateAbbr: s.stateAbbr,
          stateName: s.stateName,
          eventYear: null,
          tag: dropped ? `FELL BELOW ${cutPct}%` : improved ? 'ROSE, STILL LOW' : before === null ? 'NO EARLIER SCORE' : `STAYED BELOW ${cutPct}%`,
          tone: improved ? ('blue' as const) : before === null ? ('neutral' as const) : ('orange' as const),
          beforeValue: before,
          afterValue: s.reported,
          formattedBefore: pct(before),
          formattedAfter: pct(s.reported),
          points: pts,
        };
      }),
    },
    basis,
    checks,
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
        plainSummary: 'We never count a blank as zero. “Not available” and blank answers lower the reporting score; questions that do not apply are left out of both the score and every rate.',
        technicalDetail: 'EAVS codes -99 (not available), -88 (does not apply), and genuine 0 are kept strictly apart. Only -99 and blank/anomaly cells lower the reporting score; -88 is excluded from applicable_cells.',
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
      { term: 'Reporting score', plain: 'Of the federal survey questions that apply to an office, the share it answered with a number.' },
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

/** Every pattern the tables can show, whether or not enough checks agree for it to be listed. */
export function buildPatternFindings(store: CoreStore): FindingDetail[] {
  return [buildEricFinding(store), buildPaperlessFinding(store), buildMissingFinding(store)].filter((f): f is FindingDetail => f !== null);
}

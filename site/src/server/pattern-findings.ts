/**
 * Findings that are seen across states: leaving ERIC, machines with no paper record, and unanswered survey
 * questions. Pure functions over the loaded tables. Entry point: buildPatternFindings.
 */
import {
  classifyStateTrajectory,
  cleanNumeric,
  formatMeasureValue,
} from './analytics.js';
import {
  buildDreAuditSummary,
  computeStateMetric,
  MEASURE_SPECS,
  SURVEY_ITEM_YEAR,
  type CoreStore,
} from './core-store.js';
import {
  CHECKS_GLOSSARY,
  countChecks,
  FINDING_RULES,
  fromAnotherRecord,
  isListed,
  isPresent,
  KIND_LABEL,
  median,
  NO_SECOND_SOURCE,
  pageOf,
  stateNameOf,
} from './finding-rules.js';
import {
  changeDirection,
  countOf,
  joinWithLimit,
  joinWords,
  makeCheck,
  perHundred,
  perHundredShort,
  yearSpan,
  capitalize,
} from './narrative.js';
import { paperlessSeries } from './paperless.js';
import { buildMissingFinding } from './reporting.js';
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
    {
      id: 'level-before',
      source: `Federal election survey, ${beforeYear}`,
      plainSummary: `In ${beforeYear}, before most of them left, it was ${perHundredShort(before.groupA)} in the typical state that left and ${perHundredShort(before.groupB)} in the typical state that stayed.`,
      technicalDetail: `Median A12a ÷ A1a: left ${pct(before.groupA)} (n=${before.groupACount}), stayed ${pct(before.groupB)} (n=${before.groupBCount}).`,
    },
  ];

  // "More now" would suggest that leaving caused it, so say so when the difference is older than that.
  const olderGap = level === 'more' && gapBefore > tol && gapNow - gapBefore <= tol;
  const churnOf = (group: string[], yr: number) =>
    median((store.countiesByYear.get(yr) ?? []).filter((c) => group.includes(c.stateAbbr)).map((c) => c.purgeChurnRatio));
  const churnYear = olderGap ? beforeYear : year;
  const churnLeft = churnOf(left, churnYear);
  const churnStayed = churnOf(stayed, churnYear);
  const afterLeaving: CheckItem[] = [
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
        : `Compared with how many people moved or died${olderGap ? ` before the ${beforeYear} election` : ''}, the typical county removed ${churnLeft.toFixed(1)} times as many in states that left, and ${churnStayed.toFixed(1)} times as many in states that stayed.`,
      `County median purge_vs_expected_churn_ratio: left ${churnLeft?.toFixed(2) ?? 'n/a'}, stayed ${churnStayed?.toFixed(2) ?? 'n/a'}.`,
    )),
  ];
  const [change, eachState, expectedMoves] = afterLeaving as [CheckItem, CheckItem, CheckItem];
  // Each title gets the checks that could prove it wrong. What happened after states left says nothing about a gap that is older.
  const enough = (group: string[], n: number) => n >= FINDING_RULES.minYearCoverage * group.length;
  const earlier = store.availableYears
    .filter((yr) => yr < beforeYear)
    .map((yr) => ({ yr, a: rates(left, yr, 'purge_rate'), b: rates(stayed, yr, 'purge_rate') }))
    .filter(({ a, b }) => enough(left, a.length) && enough(stayed, b.length))
    .map(({ yr, a, b }) => ({ yr, gap: median(a)! - median(b)! }))
    .reverse();
  const hadGap = earlier.filter((e) => e.gap > tol);
  const checks = olderGap
    ? [
        makeCheck(
          'earlier-elections',
          `Elections before ${beforeYear}`,
          earlier.length === 0 ? null : hadGap.length >= earlier.length * FINDING_RULES.mostYears,
          earlier.length === 0
            ? 'Too few of these states reported earlier elections.'
            : `The typical state that later left had also taken more people off its list in ${hadGap.length} of the ${earlier.length} elections before ${beforeYear}${hadGap.length > 0 ? `: ${joinWords(hadGap.map((e) => String(e.yr)))}` : ''}.`,
          `${earlier.map((e) => `${e.yr}: ${(e.gap * 100).toFixed(2)} points`).join(', ')}. It agrees if the gap was above ${(tol * 100).toFixed(2)} points in at least two in three.`,
        ),
        expectedMoves,
      ]
    : [change, eachState, expectedMoves];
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
    secondSource: NO_SECOND_SOURCE,
    context: [
      ...(olderGap
        ? [{ id: 'after-leaving', source: 'After they left', plainSummary: `${change.plainSummary} ${eachState.plainSummary}`, technicalDetail: `${change.technicalDetail} ${eachState.technicalDetail}` }]
        : []),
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
  if (dre.forAllTotal === 0) return null;

  const years = store.availableYears
    .filter((y) => y <= year)
    .slice(0, FINDING_RULES.patternElections)
    .sort((a, b) => a - b);
  const series = paperlessSeries(store, years);
  const last = series[series.length - 1];
  const first = series.find((s) => s.value !== null);
  const states = [...dre.forAllStates].sort((a, b) => b.forAllVoters - a.forAllVoters);
  const names = states.map((s) => s.stateName);
  const named = states.map((s) => `${s.forAllVoters} in ${s.stateName}`);
  const partOf = (s: (typeof states)[number]) => {
    const all = cleanNumeric(store.mart5ByStateYear.get(`${year}:${s.stateAbbr}`)?.eavs_jurisdiction_count);
    if (all === null || all < s.forAllVoters) return `${s.forAllVoters} in ${s.stateName}`;
    return all === s.forAllVoters ? `all ${all} election offices in ${s.stateName}` : `${s.forAllVoters} of ${all} in ${s.stateName}`;
  };
  const shares = joinWords(states.map(partOf));
  // Offices where only voters with a disability use one: a machine of its own, or a part of the ballot scanner.
  const someOnly = [...dre.standaloneStates.map((s) => [s.stateName, s.verifiedStandalone - s.forAllVoters] as const), ...dre.hybridStates.map((s) => [s.stateName, s.verifiedHybrid] as const)]
    .filter(([, offices]) => offices > 0);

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
      plainSummary: `An independent Verified Voting equipment inventory (covering all U.S. local election offices, separate from federal survey response rates) lists ${countOf(dre.forAllTotal, 'local election office')} where everyone who voted in person used these machines: ${joinWords(named)}.`,
      technicalDetail: `verifier_ed_marking_method = DREs without VVPAT for all voters: ${states.map((s) => `${s.stateAbbr} ${s.forAllVoters}`).join(', ')}.`,
    },
  ];

  const checks: CheckItem[] = [
    makeCheck(
      'survey',
      `Federal election survey, ${year}`,
      overlap === null ? null : overlap >= FINDING_RULES.inventoryOverlap,
      `Counting every office with such a machine, even for a few voters, the survey and the inventory name ${either} offices between them; ${both} are in both.`,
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
    title: `Voting in person left no paper record in ${states.length <= 3 ? shares : `${countOf(dre.forAllTotal, 'election office')} in ${joinWithLimit(names, 3)}`}`,
    subtitle: `In ${year}, people who voted in person in ${shares} used machines that store votes without printing them. If a count is questioned, there is no paper to check it against.`,
    plainSentence: `In ${year}, people who voted in person in ${shares} used machines that store votes without printing them.`,
    placeName: countOf(states.length, 'state'),
    statesNamed: states.map((s) => s.stateAbbr),
    stateAbbr: null,
    countyFips: null,
    year,
    ...counts,
    status: 'higher',
    statusLabel: KIND_LABEL.pattern,
    headlineNumber: countOf(dre.forAllTotal, 'election office'),
    technicalStat: `${dre.forAllTotal} Verified Voting jurisdictions with paperless DREs for all voters in ${countOf(states.length, 'state')} (${dre.standaloneTotal} with any standalone one); ${dre.totalDiscrepancies} differ from EAVS; ${dre.hybridTotal} hybrid assistive in ${dre.hybridStates.map((s) => s.stateAbbr).join(', ') || 'no state'}`,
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
    seriesLabel: 'Surveyed election offices reporting machines with no paper record',
    seriesDescription: `Among election offices that answered the federal survey (a separate source from Verified Voting's full equipment inventory), the share reporting these machines, ${yearSpan(years)}.`,
    csvExportUrl: `/api/findings/${id}/export.csv`,
    basis,
    checks,
    secondSource: null,
    context: [
      ...(trend && first && last && first.value !== null && last.value !== null
        ? [
            {
              id: 'trend',
              source: `Federal election survey, ${yearSpan(years)}`,
              plainSummary: `Among offices that answered the federal survey (separate from Verified Voting's equipment inventory), these machines are ${trend === 'fell' ? 'less common than they were' : trend === 'rose' ? 'more common than they were' : 'about as common as before'}: ${perHundredShort(first.value)} reported them in ${first.year}, and ${perHundredShort(last.value)} in ${last.year}.`,
              technicalDetail: 'eavs_paperless_dre_jurisdictions ÷ eavs_jurisdiction_count, 50 states and D.C. (surveyed denominator, distinct from Verified Voting inventory count).',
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
      ...(someOnly.length > 0
        ? [
            {
              id: 'hybrid',
              source: 'Not in this count',
              plainSummary: `In ${joinWords(someOnly.map(([name, offices], i) => `${i === 0 ? countOf(offices, 'other election office') : offices} in ${name}`))}, most votes were on paper, and only the machine for voters with a disability kept none.`,
              technicalDetail: 'verifier_standalone_paperless_dre_count without the offices above, and verifier_hybrid_paperless_dre_count.',
            },
          ]
        : []),
    ],
    unknowns: [
      'How many people voted on these machines. Votes by mail are on paper.',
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

/** Every pattern the tables can show, whether or not enough checks agree for it to be listed. */
export function buildPatternFindings(store: CoreStore): FindingDetail[] {
  return [buildEricFinding(store), buildPaperlessFinding(store), buildMissingFinding(store)].filter((f): f is FindingDetail => f !== null);
}

/**
 * Builds the findings from the live tables.
 *
 * A check is a comparison with another place, another year or a separate record, and it can come out either
 * way. The comparison in the headline, and anything that only splits up the headline's own number, is shown as
 * what the finding is based on and never counted. How completely an office answered, what state law says and how the machines work are not
 * checks: they are listed as context and never raise the count.
 */
import {
  classifyVsPeers,
  cleanNumeric,
  computeQuantiles,
  formatCompactNumber,
  formatMeasureValue,
  formatWilsonCI,
  hasBallotCuring,
  hasSameDayRegistration,
  isDataError,
  isMaterialPartialCounty,
  wilsonInterval,
} from './analytics.js';
import { isEligibleMailReasonCounty, isGenuineSubsetMeasure, REGISTERED_DENOMINATOR_MEASURES } from './site-integrity.js';
import {
  computeStateMetric,
  getMetricFromCounty,
  getTypicalWait,
  is50StateOrDc,
  MEASURE_SPECS,
  peerGroupOf,
  SURVEY_ITEM_YEAR,
  type CoreStore,
  type CountyYearRecord,
} from './core-store.js';
import {
  byChecks,
  byStrength,
  CHECKS_GLOSSARY,
  countChecks,
  ELECTION_OFFICE_LINK,
  FINDING_RULES,
  fromAnotherRecord,
  isListed,
  isPresent,
  KIND_LABEL,
  median,
  NO_SECOND_SOURCE,
  pageOf,
  PLACE_LIMITS,
  stateNameOf,
} from './finding-rules.js';
import { compareWithSimilar } from './peers.js';
import { erratumAppliesTo } from './held-back.js';
import type { MailReason } from './mail-reasons.js';
import { countiesWithUnusual, countiesWithUnusualCount, type UnusualByOffice } from './unusual-numbers.js';
import { UNUSUAL } from '../inconsistent.js';
import { activeOnlyNote, partialNote } from './missing.js';
import {
  answeredShare,
  capitalize,
  changeDirection,
  countOf,
  joinWords,
  makeCheck,
  perHundred,
  perHundredShort,
  timesAs,
  timesAsOften,
  yearSpan,
} from './narrative.js';
import { buildPatternFindings } from './pattern-findings.js';
import { fixRuleSentence, notAskedYet } from './place-notes.js';
import { mayBePrecincts, precinctsThen } from './polling-places.js';
import { adjustedValue, isAdjustable, lowEnd, typicalCounty } from './small-counties.js';
import { MIN_FULL_STATE_COVERAGE, partialShare } from './state-rate-math.js';
import { isSameKindOfElection, kindOfElection } from './election-kind.js';
import type { CheckItem, ContextNote, FindingAction, FindingDetail, PeerComparison, TimeSeriesPoint } from './types.js';

type Metric = keyof typeof PLACE_LIMITS;

const valueOf = (c: CountyYearRecord, key: string): number | null => getMetricFromCounty(c, key).value;

/** Years, oldest first, in which enough counties reported the measure to draw a fair band. */
function chartYears(store: CoreStore, key: string): number[] {
  return [...store.availableYears]
    .filter((yr) => {
      const rows = store.countiesByYear.get(yr) ?? [];
      const reported = rows.filter((r) => valueOf(r, key) !== null).length;
      return rows.length > 0 && reported / rows.length >= FINDING_RULES.minYearCoverage;
    })
    .sort((a, b) => a - b);
}

interface PlaceContext {
  c: CountyYearRecord;
  value: number;
  numerator: number | null;
  denominator: number | null;
  bucketLabel: string;
  bucketRange: string;
  cmp: PeerComparison;
  stateName: string;
  peersNow: CountyYearRecord[];
  priorYear: number | null;
}

interface PlaceRule {
  questionSlug: string;
  idPrefix: string;
  measure: Metric;
  /** Smallest volume that gives a steady rate. */
  minBase: number;
  minEvents: number;
  minBaseForPeers: number;
  /** Rates above this are almost always reporting mistakes, so they are left out. */
  maxPlausible: number;
  minGap: number;
  title: (p: PlaceContext) => string;
  sentence: (p: PlaceContext) => string;
  detail: (p: PlaceContext) => string;
  /** Opens the first check, e.g. "Mail ballots were rejected more often than". */
  higherThan: string;
  extraChecks: (p: PlaceContext) => CheckItem[];
  /** Parts of the headline's own number: shown with it, never counted as checks. */
  parts: (p: PlaceContext) => ContextNote[];
  /** What another record gives for the very same number. Left out where we have none. */
  secondSource?: (p: PlaceContext) => string | null;
  /** Cases in the number that don't mean what the headline says. Without them the place has to stand out too. */
  apart?: (c: CountyYearRecord) => number;
  context: (p: PlaceContext) => ContextNote[];
  unknowns: string[];
  advice: (p: PlaceContext) => FindingAction;
  glossary: Array<{ term: string; plain: string; officialCode?: string }>;
}

/** At least two digits, so that the two numbers of a sentence give the "37 times" of its headline when divided. */
const perThousand = (v: number): string => (v < 0.995 ? String(Number(v.toPrecision(2))) : v.toFixed(1));

/** The same value as a bare number, where the sentence says its unit once. */
function bareValue(value: number, key: Metric): string {
  if (key === 'provisional_rejection_per_1k') return perThousand(value);
  return key === 'voters_per_polling_place' ? Math.round(value).toLocaleString('en-US') : bareRate(value);
}

/** Says a value of the measure in words, for a sentence that compares two of them. */
function sayRate(value: number, key: Metric): string {
  switch (key) {
    case 'provisional_rejection_per_1k':
      return `${perThousand(value)} in every 1,000 votes`;
    case 'voters_per_polling_place':
      return `${Math.round(value).toLocaleString('en-US')} voters for each polling place`;
    default:
      return perHundredShort(value);
  }
}

/**
 * The county's own earlier elections of the same kind. Far fewer people vote in a midterm, so a presidential year is
 * compared only with presidential years, and a midterm only with midterms. For measures divided by registered voters,
 * years whose registration basis (active-only vs. total registered) differs from the current year are excluded (M6).
 */
function ownPast(store: CoreStore, key: Metric, p: PlaceContext) {
  const isRegMeasure = REGISTERED_DENOMINATOR_MEASURES.has(key);
  const officesOf = (yr: number) =>
    (store.officesByStateYear.get(`${yr}:${p.c.stateAbbr}`) ?? []).filter((o) => o.countyFips === p.c.fips);
  const currentActiveOnly = isRegMeasure ? activeOnlyNote(officesOf(p.c.year)) !== null : false;
  const past = (store.countyHistoryByFips.get(p.c.fips) ?? [])
    .filter((h) => {
      if (h.year >= p.c.year || !isSameKindOfElection(h.year, p.c.year) || valueOf(h, key) === null) return false;
      if (isRegMeasure && (activeOnlyNote(officesOf(h.year)) !== null) !== currentActiveOnly) return false;
      return true;
    })
    .sort((a, b) => b.year - a.year)
    .slice(0, FINDING_RULES.historyElections);
  const values = past.map((h) => valueOf(h, key)!).sort((a, b) => a - b);
  return {
    count: past.length,
    kind: kindOfElection(p.c.year),
    span: yearSpan(past.map((h) => h.year)),
    typical: median(values),
    lowest: values[0] ?? null,
    highest: values.at(-1) ?? null,
  };
}

/** The headline's own comparison. Every place finding starts from it, so it can't check itself. */
function headlineBasis(rule: PlaceRule, p: PlaceContext): ContextNote {
  const { value, cmp } = p;
  const fmt = (v: number | null) => formatMeasureValue(v, MEASURE_SPECS[rule.measure]!.unit);
  return {
    id: 'similar-counties',
    source: 'Federal election survey, similar counties',
    plainSummary:
      cmp.peerMedian === null
        ? 'Too few similar counties have a usable number to compare.'
        : `${rule.higherThan} in similar counties. The typical one had ${sayRate(cmp.peerMedian, rule.measure)}.`,
    technicalDetail: `${fmt(value)} vs median ${fmt(cmp.peerMedian)} (middle half ${fmt(cmp.peerP25)}–${fmt(cmp.peerP75)}, n=${cmp.peerCount}, z=${cmp.zScore?.toFixed(2) ?? 'n/a'}).`,
  };
}

/** Checks every place finding gets: the same state, and its own past. */
function commonChecks(store: CoreStore, rule: PlaceRule, p: PlaceContext, cleanPeerFips?: ReadonlySet<string>): CheckItem[] {
  const { c, value } = p;
  const unit = MEASURE_SPECS[rule.measure]!.unit;
  const fmt = (v: number | null) => formatMeasureValue(v, unit);

  const sameState = (store.countiesByYear.get(c.year) ?? [])
    .filter((o) => o.stateAbbr === c.stateAbbr && o.fips !== c.fips && (!cleanPeerFips || cleanPeerFips.has(o.fips)))
    .map((o) => valueOf(o, rule.measure))
    .filter(isPresent);
  const stateQ = sameState.length >= 5 ? computeQuantiles(sameState) : null;

  const past = ownPast(store, rule.measure, p);
  const { typical: pastMedian, lowest, highest } = past;
  const few = past.count < FINDING_RULES.minPastElections;
  const earlier = `earlier ${past.kind} year`;
  // Many counties are above their own middle year, so a number stands out only when it is above all of them.
  const record =
    few || pastMedian === null || highest === null ? null : value > highest && changeDirection(pastMedian, value, FINDING_RULES.sameAsBefore) === 'rose';

  return [
    makeCheck(
      'same-state',
      `Other ${p.stateName} counties, under the same state rules`,
      stateQ === null ? null : value > stateQ.p75,
      stateQ === null
        ? `Too few other ${p.stateName} counties have a usable number to compare.`
        : value > stateQ.p75
          ? `Higher than at least three in four other ${p.stateName} counties, which follow the same state rules.`
          : `Not unusual for ${p.stateName}. The typical county there had ${sayRate(stateQ.median, rule.measure)}.`,
      stateQ === null
        ? `n=${sameState.length} other counties reported.`
        : `${fmt(value)} vs state median ${fmt(stateQ.median)}, 75th percentile ${fmt(stateQ.p75)} (n=${stateQ.count}).`,
    ),
    makeCheck(
      'own-past',
      past.count > 0 ? `This county's own ${past.kind} years, ${past.span}` : "This county's own past",
      record,
      pastMedian === null || lowest === null || highest === null
        ? `We have no usable number for an ${earlier}, so we cannot compare with the past.`
        : few
          ? `In ${past.span}, the only ${earlier} with a number, it was ${sayRate(pastMedian, rule.measure)}. In ${c.year} it was ${bareValue(value, rule.measure)}. One earlier year is too few to say what is usual here.`
          : `${record ? `Higher than in any of those ${earlier}s. They` : `Not clearly higher than before. ${capitalize(earlier)}s`} ranged from ${bareValue(lowest, rule.measure)} to ${sayRate(highest, rule.measure)}, and ${bareValue(pastMedian, rule.measure)} was typical. In ${c.year} it was ${bareValue(value, rule.measure)}.`,
      `${countOf(past.count, earlier)}: median ${fmt(pastMedian)}, highest ${fmt(highest)}. It agrees if ${c.year} is above the highest and more than ${Math.round(FINDING_RULES.sameAsBefore * 100)}% above the median of at least ${FINDING_RULES.minPastElections}.`,
    ),
  ];
}

function reportingNote(c: CountyYearRecord): ContextNote[] {
  if (c.reportingPct === null) return [];
  return [
    {
      id: 'reporting',
      source: 'Reporting score',
      plainSummary: `This office answered ${answeredShare(c.reportingPct)} of the survey's main questions that apply to it.`,
      technicalDetail: `reported_of_applicable_share=${formatMeasureValue(c.reportingPct, 'score')}, tier=${c.reportingTier ?? 'n/a'}.`,
    },
  ];
}

/** A rate per 100 as a bare number, for the second half of a sentence that already said "in every 100". */
function bareRate(rate: number): string {
  const per100 = rate * 100;
  if (per100 >= 9.95) return String(Math.round(per100));
  return rate > 0 && per100 < 0.05 ? 'fewer than 0.1' : String(Number(per100.toFixed(1)));
}

/** The whole state's own rate, and how much of the state it covers when some counties are missing from it. */
function stateRate(store: CoreStore, p: PlaceContext, key: Metric): { value: number; covers: string } | null {
  const { value, coverage } = computeStateMetric(store, p.c.stateAbbr, p.c.year, key);
  if (value === null) return null;
  return { value, covers: coverage < MIN_FULL_STATE_COVERAGE ? ` (covering about ${Math.round(coverage * 100)}% of its voters)` : '' };
}

/** Rejection reasons the county itself gave, largest first, each as a share of its rejected ballots. Withheld when counts contradict (B8). */
function mailReasons(c: CountyYearRecord): Array<MailReason & { share: number }> {
  if (!isEligibleMailReasonCounty(c)) return [];
  return c.mailRejReasons!.filter((r) => r.count > 0).map((r) => ({ ...r, share: r.count / c.mailRej! }));
}

/** Names the largest reason. When that is a catch-all, says so and gives the largest one that explains something. */
function topReasonSentence(c: CountyYearRecord): string {
  const reasons = mailReasons(c);
  const top = reasons[0];
  if (!top) return '';
  if (top.unusual !== undefined) return `We leave out the most common reason here, because a number behind it is ${UNUSUAL.toLowerCase()}.`;
  if (top.specific) return `The most common reason the county gave: ${perHundred(top.share)} rejected ballots ${top.clause.replace(/ by the county$/, '')}.`;
  const named = reasons.find((r) => r.specific);
  if (!named) return `${capitalize(perHundred(top.share))} rejected ballots ${top.clause}.`;
  return (
    `${capitalize(perHundred(top.share))} rejected ballots ${top.clause}.` +
    (named.unusual !== undefined
      ? ` We leave out the most common single reason here, because a number behind it is ${UNUSUAL.toLowerCase()}.`
      : ` The most common single reason: ${perHundred(named.share)} ${named.clause}.`)
  );
}

/** The largest specific reason, left out when it is marked as unusual. */
function topSpecificReason(c: CountyYearRecord): (MailReason & { share: number }) | undefined {
  const named = mailReasons(c).find((r) => r.specific);
  return named?.unusual === undefined ? named : undefined;
}

/** What a voter can do about the county's largest reason. */
function mailTip(c: CountyYearRecord): string {
  const top = topSpecificReason(c);
  if (top?.key === 'late') return 'send it back early, or return it in person';
  if (top?.key === 'no-document' || /\b(id|identification)\b/i.test(top?.key ?? '')) {
    return 'fill in every ID number and enclose every document the envelope asks for';
  }
  if (!top || top.key === 'unsigned' || top.key === 'mismatch' || /signature/.test(top.key)) {
    return 'sign the envelope the way you signed your registration';
  }
  if (/witness/i.test(top.clause)) return 'sign the envelope yourself, get a witness to sign it too';
  return 'follow every step on the envelope, and sign it the way you signed your registration';
}

/** A reason behind at least this share of rejected ballots is worth its own advice. */
const LARGE_REASON = 0.25;

/** Says to send the ballot early where many came too late, unless the first tip already does. */
function lateTip(c: CountyYearRecord): string {
  const late = mailReasons(c).find((r) => r.key === 'late');
  if (!late || late.unusual !== undefined || late.share < LARGE_REASON || topSpecificReason(c)?.key === 'late') return '';
  return ` Send it early: in ${c.year}, ${Math.round(late.share * 100)} in every 100 ballots rejected here arrived too late.`;
}

/**
 * How often ballot problems got fixed is background, never a comparison that counts: it is another number, and where many ballots
 * are rejected it is no lower than elsewhere.
 */
function ballotsFixedNote(fixed: number, peersNow: CountyYearRecord[]): ContextNote {
  const peers = computeQuantiles(peersNow.map((o) => o.mailCureSuccess));
  const enough = peers !== null && peers.count >= 5 ? peers : null;
  return {
    id: 'ballots-fixed',
    source: 'Federal election survey, ballot-fixing questions',
    plainSummary: enough === null
      ? `In the federal survey, ${perHundredShort(fixed)} of voters with a ballot problem got it fixed, but too few similar counties reported that to compare.`
      : `${fixed < enough.p25 ? 'Voters with a ballot problem got it fixed less often than in at least three in four similar counties' : 'The share of voters with a ballot problem who got it fixed was not unusually low'}: ${perHundredShort(fixed)}, compared with ${perHundredShort(enough.median)} in the typical one.`,
    technicalDetail: `eavs_mail_cure_success_rate=${formatMeasureValue(fixed, 'percent')} vs similar-county median ${formatMeasureValue(peers?.median ?? null, 'percent')}, 25th percentile ${formatMeasureValue(peers?.p25 ?? null, 'percent')} (n=${peers?.count ?? 0}).`,
  };
}

/**
 * How often mail is on time is background, never a comparison that counts. In 2024 the Postal Service scored whole districts, so
 * in some states every county is among the slowest, and within a state slow mail doesn't go with more rejected ballots.
 */
function mailDeliveryNote(c: CountyYearRecord, onTime: number, slowest: number): ContextNote {
  const late = mailReasons(c).find((r) => r.key === 'late');
  const cameLate = !late || late.unusual !== undefined ? ''
    : ` The county said that ${num(late.count)} of its ${num(c.mailRej)} rejected ballots came too late.`;
  return {
    id: 'mail-delivery',
    source: 'U.S. Postal Service delivery times',
    plainSummary:
      `The Postal Service scored whole districts in ${c.year}, not single counties. Around here, ${perHundredShort(onTime)} pieces of mail were on time` +
      `${onTime < slowest ? ', a lower share than in three out of four counties' : ''}.${cameLate}`,
    technicalDetail: `usps_spm_on_time_pct=${(onTime * 100).toFixed(2)}%; county 25th percentile ${(slowest * 100).toFixed(2)}%.`,
  };
}

/** How many reasons a finding lists in a sentence. The numbers below it list them all. */
const REASONS_LISTED = 4;

const num = (v: number | null) => (v ?? 0).toLocaleString('en-US');

function typicalAndState(p: PlaceContext, state: ReturnType<typeof stateRate>): string {
  if (p.cmp.peerMedian === null) return '';
  return ` The typical similar county rejected ${bareRate(p.cmp.peerMedian)}${state ? `; ${p.stateName} as a whole, ${bareRate(state.value)}${state.covers}` : ''}.`;
}

function mailRule(store: CoreStore): PlaceRule {
  const latest = store.countiesByYear.get(store.latestYear) ?? [];
  const postal = computeQuantiles(latest.map((c) => c.uspsOnTimePct));
  const lawFor = (abbr: string) => store.lawPanelByStateYear.get(`${store.latestYear}:${abbr}`);

  return {
    questionSlug: 'mail',
    idPrefix: 'mail',
    measure: 'mail_rejection_rate',
    ...PLACE_LIMITS.mail_rejection_rate,
    higherThan: 'Mail ballots were rejected more often than',
    // These voters' votes counted. Refuse unusual or contradictory counts so bad data can never drop a finding.
    apart: (c) => {
      const r = mailReasons(c).find((x) => x.key === 'already-voted');
      if (!r || r.unusual !== undefined || c.mailRej === null || r.count <= 0 || r.count > c.mailRej) return 0;
      return r.count;
    },
    title: (p) => `${p.c.countyName} rejected mail ballots ${timesAsOften(p.value, p.cmp.peerMedian)} similar counties`,
    sentence: (p) =>
      `In ${p.c.year}, ${p.c.countyName} rejected ${num(p.numerator)} of ${num(p.denominator)} returned mail ballots, ${perHundred(p.value)}.` +
      typicalAndState(p, stateRate(store, p, 'mail_rejection_rate')),
    detail: ({ c }) => topReasonSentence(c),
    extraChecks: (p) => {
      const { c } = p;
      const adminMatch =
        c.stateAdminMailRejRate === null || p.cmp.peerP75 === null
          ? null
          : c.stateAdminMailRejRate > p.cmp.peerP75;

      return [
        fromAnotherRecord(makeCheck(
          'state-records',
          'State mail ballot files',
          adminMatch,
          c.stateAdminMailRejRate === null || adminMatch === null
            ? `We have no separate state file of mail ballots for this county.`
            : `${p.stateName}'s own mail ballot file ${adminMatch ? 'also shows a higher rate than three in four similar counties report' : 'does not show an unusually high rate'}: ${perHundred(c.stateAdminMailRejRate)}.`,
          `state_admin_mail_rejection_rate=${formatMeasureValue(c.stateAdminMailRejRate, 'percent')}; similar-county 75th percentile ${formatMeasureValue(p.cmp.peerP75, 'percent')}.`,
        )),
      ];
    },
    parts: () => [],
    secondSource: ({ c, value, stateName }) => {
      if (c.stateAdminMailRejRate === null) {
        return 'We have no independent count of rejected ballots for this county. The comparisons below check whether the federal survey rate stands out, not whether the county misreported its counts.';
      }
      const [ours, theirs] = [value, c.stateAdminMailRejRate].map((v) => formatMeasureValue(v, 'percent'));
      const near = Math.abs(c.stateAdminMailRejRate - value) <= value * FINDING_RULES.nearlyTheSame;
      return `${stateName}'s own mail ballot file ${near ? 'shows nearly the same rate' : 'gives a different rate'}: ${theirs}, against ${ours} in the federal survey.`;
    },
    context: ({ c, stateName, peersNow }) => {
      const law = lawFor(c.stateAbbr);
      const notes: ContextNote[] = [];
      if (law?.tpm_mail_cure) {
        const days = cleanNumeric(law.tpm_mail_cure_days);
        notes.push({
          id: 'fix-rule',
          source: 'State law',
          plainSummary: fixRuleSentence(stateName, c.year, law.tpm_mail_cure, days),
          technicalDetail: `tpm_mail_cure=${String(law.tpm_mail_cure)}, tpm_mail_cure_days=${days ?? 'n/a'}.`,
        });
      }
      const reasons = mailReasons(c);
      if (c.mailCureSuccess !== null) notes.push(ballotsFixedNote(c.mailCureSuccess, peersNow));
      if (c.uspsOnTimePct !== null && postal) notes.push(mailDeliveryNote(c, c.uspsOnTimePct, postal.p25));
      if (reasons.length > 0) {
        const listed = reasons.slice(0, REASONS_LISTED);
        const doubted = listed.filter((r) => r.unusual !== undefined)
          .map((r) => ` That ${num(r.count)} ${r.clause} is ${UNUSUAL.toLowerCase()}${r.unusual && `: the county had ${r.unusual}`}.`);
        notes.push({
          id: 'reasons',
          source: 'Reasons the county reported',
          plainSummary: `Of the rejected ballots, ${joinWords(listed.map((r) => `${perHundredShort(r.share)} ${r.clause}`))}.${doubted.join('')}`,
          technicalDetail: `${reasons.map((r) => `${r.item ? `${r.item} ` : ''}${r.key.replace('own:', '')} ${r.count.toLocaleString('en-US')}`).join(', ')}, of ${c.mailRej?.toLocaleString('en-US')} rejected (C9a). EAVS ${SURVEY_ITEM_YEAR} question numbers.`,
        });
      }
      return notes;
    },
    unknowns: [
      'Why each ballot was rejected, beyond the reasons the county reported.',
      "Every lost vote. Some voters who ask for a mail ballot never send it back, and they aren't counted here.",
      'Whether a voter whose ballot was rejected went on to vote another way.',
    ],
    advice: (p) => {
      const canFix = hasBallotCuring(lawFor(p.c.stateAbbr)?.tpm_mail_cure);
      return {
        heading: 'What can I do?',
        body: `If you vote by mail here: ${mailTip(p.c)}, and track your ballot so you hear about a problem ${canFix ? 'in time to fix it' : 'as soon as you can'}.${lateTip(p.c)} Your election office can tell you how to track it.`,
        links: [ELECTION_OFFICE_LINK],
      };
    },
    glossary: [
      { term: 'Rejected', plain: 'The ballot came back but was not counted.', officialCode: `EAVS ${SURVEY_ITEM_YEAR}, C9a ÷ C1b` },
      {
        term: 'Fix a ballot problem',
        plain: 'Some states tell you about a problem, like a missing signature, so you can correct it. Officials call this “curing.”',
      },
    ],
  };
}

function removalsRule(store: CoreStore, unusual: UnusualByOffice): PlaceRule {
  const unusualNonvoting = countiesWithUnusual(store, unusual, 'nonvoting_removal_rate', store.latestYear);
  return {
    questionSlug: 'removals',
    idPrefix: 'removals',
    measure: 'purge_rate',
    ...PLACE_LIMITS.purge_rate,
    higherThan: 'Voters were taken off the list more often than',
    title: (p) => `${p.c.countyName} took voters off its list ${timesAsOften(p.value, p.cmp.peerMedian)} similar counties`,
    sentence: (p) =>
      `In the two years before the ${p.c.year} election, ${p.c.countyName} took ${num(p.numerator)} voters off its list, about ${bareRate(p.value)} for every 100 on its ${p.c.year} list.` +
      (p.cmp.peerMedian !== null ? ` The typical similar county took off about ${bareRate(p.cmp.peerMedian)}.` : ''),
    detail: (p) => {
      const notVoting = unusualNonvoting.has(p.c.fips) ? 0 : Math.round((valueOf(p.c, 'nonvoting_removal_rate') ?? 0) * 100);
      const past = ownPast(store, 'purge_rate', p);
      return [
        notVoting > 0
          ? `About ${notVoting} of the ${Math.round(p.value * 100)} were removed after not answering a mailed address check and not voting in two federal general elections.`
          : '',
        past.typical !== null ? past.count > 1
            ? `Before the ${past.kind} elections of ${past.span}, its typical figure was about ${bareRate(past.typical)} in 100.`
            : `Before the ${past.span} election, its figure was about ${bareRate(past.typical)} in 100.` : '',
      ]
        .filter(Boolean)
        .join(' ');
    },
    extraChecks: (p) => {
      const { c } = p;
      const ratioQ = computeQuantiles(p.peersNow.map((o) => o.purgeChurnRatio));
      const aboveChurn = c.purgeChurnRatio === null || !ratioQ ? null : c.purgeChurnRatio > Math.max(1, ratioQ.p75);
      return [
        fromAnotherRecord(makeCheck(
          'expected-moves',
          'Moves from tax returns (IRS) and deaths (Census Bureau)',
          aboveChurn,
          c.purgeChurnRatio === null || !ratioQ
            ? 'We have no estimate of how many voters here moved or died.'
            : `Removals were about ${c.purgeChurnRatio.toFixed(1)} times what we would expect from people moving or dying in those two years. In the typical similar county, it was ${ratioQ.median.toFixed(1)} times.`,
          `purge_vs_expected_churn_ratio=${c.purgeChurnRatio?.toFixed(2) ?? 'n/a'}, expected rate ${formatMeasureValue(c.expectedChurnRate, 'percent')} a year, similar-county 75th percentile ${ratioQ?.p75.toFixed(2) ?? 'n/a'}.`,
        )),
      ];
    },
    parts: ({ c, peersNow }) => {
      const noVoteUnusual = unusualNonvoting.has(c.fips);
      const noVote = noVoteUnusual ? null : valueOf(c, 'nonvoting_removal_rate');
      const peerNoVote = computeQuantiles(
        peersNow.filter((o) => !unusualNonvoting.has(o.fips)).map((o) => valueOf(o, 'nonvoting_removal_rate')),
      );
      return [
        {
          id: 'not-voting',
          source: 'Federal election survey, removals after no reply and no vote',
          plainSummary: noVoteUnusual
            ? `We leave out the count of people removed after no reply and no vote here, because a number behind it is ${UNUSUAL.toLowerCase()}.`
            : noVote === null || !peerNoVote
              ? 'We have no usable count of people removed after no reply and no vote here.'
              : `${capitalize(perHundred(noVote))} registered voters were removed after not answering an address check and not voting, compared with ${perHundredShort(peerNoVote.median)} in similar counties.`,
          technicalDetail: noVoteUnusual
            ? `A12e ÷ A1a omitted (${UNUSUAL.toLowerCase()}); similar-county 75th percentile ${formatMeasureValue(peerNoVote?.p75 ?? null, 'percent')}.`
            : `A12e ÷ A1a = ${formatMeasureValue(noVote, 'percent')} (${formatCompactNumber(c.removA12e)} people); similar-county 75th percentile ${formatMeasureValue(peerNoVote?.p75 ?? null, 'percent')}.`,
        },
      ];
    },
    context: () => [],
    unknowns: [
      'Whether anyone was taken off by mistake. The records count removals, not errors.',
      'Whether people who were removed signed up again later.',
      'Whether the office was catching up on work it had put off in an earlier year.',
    ],
    advice: (p) => ({
      heading: 'What can I do?',
      body: `If you live in ${p.c.countyName}: check that you are still registered well before the next election, and answer any address card your election office mails you.`,
      links: [ELECTION_OFFICE_LINK],
    }),
    glossary: [
      {
        term: 'Taken off the voter list',
        plain: 'No longer registered at that address. The usual reasons are a move, a death, or not voting after a mailed address check.',
        officialCode: `EAVS ${SURVEY_ITEM_YEAR}, A12a ÷ A1a`,
      },
      {
        term: 'Removed after no reply and no vote',
        plain: 'Taken off after not answering a mailed address check and not voting in two federal general elections.',
        officialCode: `EAVS ${SURVEY_ITEM_YEAR}, A12e`,
      },
    ],
  };
}

function provisionalRule(store: CoreStore): PlaceRule {
  return {
    questionSlug: 'provisional',
    idPrefix: 'provisional',
    measure: 'provisional_rejection_per_1k',
    ...PLACE_LIMITS.provisional_rejection_per_1k,
    higherThan: 'For every 1,000 votes, more provisional ballots were rejected than',
    title: (p) => {
      const times = timesAs(p.value, p.cmp.peerMedian);
      return times
        ? `Rejected provisional ballots were ${times} as common in ${p.c.countyName} as in similar counties`
        : `Rejected provisional ballots were more common in ${p.c.countyName} than in similar counties`;
    },
    sentence: (p) => {
      const decided = getMetricFromCounty(p.c, 'provisional_share_rejected').denominator;
      const state = stateRate(store, p, 'provisional_rejection_per_1k');
      const against = [
        p.cmp.peerMedian !== null ? `${perThousand(p.cmp.peerMedian)} in the typical similar county` : '',
        state ? `${perThousand(state.value)} in ${p.stateName}${state.covers}` : '',
      ].filter(Boolean);
      return (
        `In ${p.c.year}, ${p.c.countyName} rejected ${num(p.numerator)} ${decided ? `of the ${num(decided)} ` : ''}provisional ballots${decided ? ' it decided on' : ''}. ` +
        `That is about ${Math.max(1, Math.round(p.value))} for every 1,000 votes cast${against.length > 0 ? `, against ${joinWords(against)}` : ''}.`
      );
    },
    detail: () => '',
    extraChecks: (p) => {
      const { c, priorYear } = p;
      const rule = 'provisional_rejection_per_1k';
      const before = priorYear === null ? undefined : store.countyYearMap.get(`${priorYear}:${c.fips}`);
      const beforeValue = before ? valueOf(before, rule) : null;
      // The label that the county's own page gives that year.
      const cmp = before ? compareWithSimilar(store, before, rule) : null;
      const agrees = beforeValue === null || !cmp || cmp.peerMedian === null ? null : cmp.status === 'higher';
      return [
        makeCheck(
          'election-before',
          priorYear === null ? 'The election before' : `Similar counties in ${priorYear}`,
          agrees,
          agrees === null
            ? 'We have no usable number for the election before, so this could be a one-time result.'
            : agrees
              ? `It was also higher than most similar counties in ${priorYear}, so this is not a one-time result.`
              : `In ${priorYear} it was not unusual, so this could be a one-time result.`,
          `${priorYear ?? 'n/a'}: ${formatMeasureValue(beforeValue, 'per1k')} vs similar-county median ${formatMeasureValue(cmp?.peerMedian ?? null, 'per1k')}, z=${cmp?.zScore?.toFixed(2) ?? 'n/a'}.`,
        ),
      ];
    },
    parts: ({ c, peersNow }) => {
      const share = valueOf(c, 'provisional_share_rejected');
      const peerShare = computeQuantiles(peersNow.map((o) => valueOf(o, 'provisional_share_rejected')));
      const shareHigh = share !== null && peerShare !== null && share > peerShare.p75;
      const reading = shareHigh
        ? 'So more of them were rejected, not only more handed out.'
        : share !== null && peerShare !== null && share > peerShare.median
          ? 'That is above typical but not unusual, so the high number also comes from how many were handed out.'
          : 'So the high number comes from how many were handed out, not from how often they were rejected.';
      return [
        {
          id: 'share-rejected',
          source: 'Federal election survey, provisional ballots cast',
          plainSummary:
            share === null || !peerShare
              ? 'We have no usable count of what became of the provisional ballots here.'
              : `${capitalize(perHundred(share))} provisional ballots decided on here were rejected, compared with ${perHundredShort(peerShare.median)} in similar counties. ${reading}`,
          technicalDetail: `E1d ÷ (E1b + E1c + E1d + E1e) = ${formatMeasureValue(share, 'percent')}; similar-county median ${formatMeasureValue(peerShare?.median ?? null, 'percent')}, 75th percentile ${formatMeasureValue(peerShare?.p75 ?? null, 'percent')}.`,
        },
      ];
    },
    context: ({ c, stateName }) => {
      const law = store.lawPanelByStateYear.get(`${c.year}:${c.stateAbbr}`)?.tpm_same_day_registration;
      if (law === null || law === undefined || law === '' || law === 'no_registration') return [];
      return [
        {
          id: 'same-day',
          source: 'State law',
          plainSummary: hasSameDayRegistration(law)
            ? `${stateName} let people register and vote on the same day${law === 'early_voting_only' ? ' during early voting' : ''} in ${c.year}, which usually means fewer provisional ballots.`
            : `${stateName} did not let people register and vote on the same day in ${c.year}. Places without that rule often use more provisional ballots.`,
          technicalDetail: `tpm_same_day_registration=${String(law)}.`,
        },
      ];
    },
    unknowns: [
      'Why each ballot was rejected. This page counts them but does not list reasons.',
      'How poll workers decide to hand one out. States have different rules for that.',
    ],
    advice: (p) => ({
      heading: 'What can I do?',
      body: `If you vote in ${p.c.countyName}: check your registration and your polling place before you go. If you are given a provisional ballot, ask how to find out whether it counted.`,
      links: [ELECTION_OFFICE_LINK],
    }),
    glossary: [
      {
        term: 'Provisional ballot',
        plain: "The ballot you get when your name or eligibility can't be confirmed at the polls. It is checked after Election Day.",
        officialCode: `EAVS ${SURVEY_ITEM_YEAR}, E1d ÷ F1a`,
      },
    ],
  };
}

/** How much of the county voted at a polling place that day. Where most people vote by mail or early, few did. */
function electionDayShare(c: CountyYearRecord): string {
  const atPolls = getMetricFromCounty(c, 'voters_per_polling_place').numerator ?? null;
  if (atPolls === null || !c.turnoutTot || atPolls > c.turnoutTot) return '';
  return ` ${capitalize(perHundred(atPolls / c.turnoutTot))} ballots here were cast in person on Election Day. The rest were cast early, by mail or another way.`;
}

/** A county's own wait time, as background: the county's page calls so few answers too few to compare. */
function waitNote(store: CoreStore, c: CountyYearRecord): ContextNote[] {
  const wait = c.year === store.waitYear ? store.waitsByFips.get(c.fips) : null;
  const typical = getTypicalWait(store);
  // The state's average says nothing about this county.
  if (wait?.of !== 'county' || typical === null) return [];
  return [
    {
      id: 'waits',
      source: 'National voter survey, wait times',
      plainSummary: `${wait.answers} voters who answered here said they waited about ${Math.round(wait.minutes)} minutes on average. In the typical state: ${Math.round(typical)}. An average of so few can be off by several minutes.`,
      technicalDetail: `SPAE county mean ${wait.minutes.toFixed(1)} min (n=${wait.answers}); median of state means ${typical.toFixed(1)} min.`,
    },
  ];
}

function pollingRule(store: CoreStore, unusual: UnusualByOffice): PlaceRule {
  const unusualWorkers = countiesWithUnusual(store, unusual, 'voters_per_pollworker', store.latestYear);
  const unusualTurnout = countiesWithUnusualCount(store, unusual, store.latestYear, (count) => count === 'ballots' || count === 'electionDay');
  return {
    questionSlug: 'polling-places',
    idPrefix: 'polling',
    measure: 'voters_per_polling_place',
    ...PLACE_LIMITS.voters_per_polling_place,
    higherThan: 'On average, polling places served more voters than',
    title: (p) => {
      const ratio = p.cmp.peerMedian ? p.value / p.cmp.peerMedian : null;
      const times = ratio !== null && ratio >= 1.5 ? `about ${Number(ratio.toFixed(1))} times as many voters as` : 'more voters than';
      return `On average, polling places in ${p.c.countyName} served ${times} in similar counties`;
    },
    sentence: (p) =>
      `On Election Day ${p.c.year}, ${p.c.countyName} had ${sayRate(p.value, 'voters_per_polling_place')}.` +
      (p.cmp.peerMedian !== null ? ` In similar counties, it was about ${Math.round(p.cmp.peerMedian).toLocaleString('en-US')}.` : '') +
      (unusualTurnout.has(p.c.fips) ? '' : electionDayShare(p.c)),
    detail: () => '',
    extraChecks: (p) => {
      const { c } = p;
      // The same comparison as on the county's own page, so that one can't say "fewer" where the other says "typical".
      const workers = compareWithSimilar(store, c, 'voters_per_pollworker', unusualWorkers);
      const workersUnusual = unusualWorkers.has(c.fips);
      const stretched = workersUnusual || workers.value === null || workers.peerMedian === null ? null : workers.status === 'higher';
      return [
        makeCheck(
          'poll-workers',
          'Federal election survey, poll workers',
          stretched,
          workersUnusual
            ? `We leave out the county's poll-worker ratio here, because a number behind it is ${UNUSUAL.toLowerCase()}.`
            : workers.value === null || workers.peerMedian === null
              ? 'We have no usable count of poll workers here.'
              : `${stretched ? 'There were fewer poll workers for the voters too' : 'The number of poll workers was not unusual'}: one for every ${Math.round(workers.value)} voters, compared with ${Math.round(workers.peerMedian)} in the typical similar county.`,
          `eavs_voters_per_pollworker=${workers.value?.toFixed(1) ?? 'n/a'}; similar-county median ${workers.peerMedian?.toFixed(1) ?? 'n/a'}, n=${workers.peerCount}, z=${workers.zScore?.toFixed(2) ?? 'n/a'}${workersUnusual ? `; ${UNUSUAL.toLowerCase()}` : ''}.`,
        ),
      ];
    },
    parts: ({ c }) => {
      const before = (store.countyHistoryByFips.get(c.fips) ?? [])
        .filter((h) => h.year < c.year && h.pollingPlaces !== null)
        .sort((a, b) => b.year - a.year)[0];
      const [now, then] = [c.pollingPlaces, before?.pollingPlaces ?? null];
      if (!before || now === null || then === null) return [];
      return [
        {
          id: 'fewer-places',
          source: 'Federal election survey, number of polling places',
          plainSummary: `The county had ${countOf(now, 'polling place')}, ${now < then ? 'down from' : now === then ? 'the same as' : 'up from'} ${then.toLocaleString('en-US')} in ${before.year}.${now < then && mayBePrecincts(store, before, c) ? ` ${precinctsThen(before.year)}` : ''}`,
          technicalDetail: `eavs_pollplace_ed: ${then} (${before.year}), ${now} (${c.year}).`,
        },
      ];
    },
    context: ({ c }) => [
      ...waitNote(store, c),
      ...(c.sharedPlaces
        ? [
            {
              id: 'shared-places',
              source: 'Federal election survey, precincts',
              plainSummary: 'The county had more than two precincts for each polling place. Several precincts may share a building, or the county may have vote centers, where any voter in the county can vote.',
              technicalDetail: 'vote_center_indicator=true (fewer than half as many polling places as precincts).',
            },
          ]
        : []),
    ],
    unknowns: [
      'Polling places come in different sizes. A large one with many check-in tables can serve more voters without a line.',
      'We do not know how voters spread out over the day or between polling places.',
    ],
    advice: (p) => ({
      heading: 'What can I do?',
      body: 'Polling places can change between elections. Check yours before you go, and ask the election office how places are chosen.',
      links: [ELECTION_OFFICE_LINK, { label: `See other counties in ${p.stateName}`, href: `/places/${p.c.stateAbbr.toLowerCase()}?measure=voters_per_polling_place` }],
    }),
    glossary: [
      { term: 'Vote center', plain: 'A polling place that any voter in the county can use, instead of one tied to a home address.' },
    ],
  };
}

function buildPlaceFindings(store: CoreStore, rule: PlaceRule, unusual: UnusualByOffice): FindingDetail[] {
  const year = store.latestYear;
  const doubtful = countiesWithUnusual(store, unusual, rule.measure, year);
  const spec = MEASURE_SPECS[rule.measure]!;
  const question = pageOf(rule.questionSlug);
  const counties = (store.countiesByYear.get(year) ?? []).filter((c) => is50StateOrDc(store, c.stateAbbr));
  const priorYear = store.availableYears.find((y) => y < year) ?? null;
  const typical = typicalCounty(store, rule.measure, year, doubtful);

  // One clean peer population applying the same unusual-number, partial-county, plausible-cap, and errata screening used on candidates (Decision A2).
  const isCleanPeer = (c: CountyYearRecord): boolean => {
    const m = getMetricFromCounty(c, rule.measure);
    if (
      isMaterialPartialCounty(c) ||
      doubtful.has(c.fips) ||
      m.value === null ||
      (m.denominator ?? 0) < rule.minBaseForPeers ||
      m.value > rule.maxPlausible
    ) {
      return false;
    }
    return !(store.errataByState.get(c.stateAbbr) ?? []).some((e) => isDataError(e) && erratumAppliesTo(e, c, rule.measure));
  };

  const cleanPeerFips = new Set<string>();
  const peersByBucket = new Map<string, CountyYearRecord[]>();
  for (const c of counties) {
    if (!isCleanPeer(c)) continue;
    cleanPeerFips.add(c.fips);
    const key = peerGroupOf(c)?.bucketKey;
    if (!key) continue;
    peersByBucket.set(key, [...(peersByBucket.get(key) ?? []), c]);
  }

  const candidates = counties
    .flatMap((c) => {
      const m = getMetricFromCounty(c, rule.measure);
      if (
        isMaterialPartialCounty(c) ||
        doubtful.has(c.fips) ||
        m.value === null ||
        (m.denominator ?? 0) < rule.minBase ||
        (m.numerator ?? 0) < rule.minEvents ||
        m.value > rule.maxPlausible ||
        (c.reportingPct !== null && c.reportingPct < FINDING_RULES.minReportingScore)
      ) {
        return [];
      }
      // Places with a known reporting error in this measure and year are left out.
      const flagged = (store.errataByState.get(c.stateAbbr) ?? []).some((e) => isDataError(e) && erratumAppliesTo(e, c, rule.measure));
      if (flagged) return [];

      const bucket = peerGroupOf(c);
      if (!bucket) return [];
      const peersNow = (peersByBucket.get(bucket.bucketKey) ?? []).filter((o) => o.fips !== c.fips);
      const peerValues = peersNow.map((o) => valueOf(o, rule.measure));
      const cmp = classifyVsPeers(m.value, peerValues, {
        zThreshold: FINDING_RULES.unusualSpread,
        minAbsoluteDiff: rule.minGap,
      });
      if (cmp.status !== 'higher') return [];
      const apart = rule.apart?.(c) ?? 0;
      const withoutApart =
        apart > 0 && m.numerator !== null && m.denominator !== null && apart <= m.numerator && apart < m.denominator
          ? { ...m, numerator: m.numerator - apart, denominator: m.denominator - apart, value: (m.numerator - apart) / (m.denominator - apart) }
          : null;
      if (apart > 0 && m.numerator !== null && m.denominator !== null && apart <= m.numerator) {
        if (!withoutApart || withoutApart.denominator! < rule.minBase) return [];
        if (
          classifyVsPeers(withoutApart.value!, peerValues, {
            zThreshold: FINDING_RULES.unusualSpread,
            minAbsoluteDiff: rule.minGap,
          }).status !== 'higher'
        ) {
          return [];
        }
      }
      // A county can top its peers by chance. Even the low end of its adjusted rate has to be above nine in ten of them.
      const p90 = isAdjustable(rule.measure) ? computeQuantiles(peerValues)?.p90 ?? Infinity : Infinity;
      const steady = isAdjustable(rule.measure)
        ? { rate: adjustedValue(m, rule.measure, typical), low: lowEnd(m, rule.measure, typical) ?? 0, p90 }
        : null;
      if (steady && steady.low <= steady.p90) return [];
      if (withoutApart && isAdjustable(rule.measure) && (lowEnd(withoutApart, rule.measure, typical) ?? 0) <= p90) return [];
      const p: PlaceContext = {
        c,
        value: m.value,
        numerator: m.numerator,
        denominator: m.denominator,
        bucketLabel: bucket.label,
        bucketRange: bucket.range,
        cmp,
        stateName: stateNameOf(store, c.stateAbbr),
        peersNow,
        priorYear,
      };
      const checks = [...commonChecks(store, rule, p, cleanPeerFips), ...rule.extraChecks(p)];
      const counts = countChecks(checks);
      const basis = [headlineBasis(rule, p), ...rule.parts(p)];
      return isListed({ kind: 'place', ...counts }) ? [{ p, m, basis, checks, counts, steady }] : [];
    })
    .sort((a, b) => byStrength({ ...a.counts, zScore: a.p.cmp.zScore }, { ...b.counts, zScore: b.p.cmp.zScore }));

  const picked: typeof candidates = [];
  for (const item of candidates) {
    if (picked.length >= FINDING_RULES.maxPlacesPerQuestion) break;
    if (picked.some((x) => x.p.c.stateAbbr === item.p.c.stateAbbr)) continue;
    picked.push(item);
  }

  const years = chartYears(store, rule.measure);
  return picked.map(({ p, m, basis, checks, counts, steady }) => {
    const { c, cmp } = p;
    const id = `${rule.idPrefix}-${c.fips}-${year}`;
    const abbr = c.stateAbbr.toLowerCase();
    const bucketKey = peerGroupOf(c)?.bucketKey;
    // Binomial Wilson CIs apply strictly to genuine subset proportions (M10), never to voter-list removals or provisional rejections per 1,000 votes.
    const isGenuineSubset = isGenuineSubsetMeasure(rule.measure);
    const inUnit = (v: number | null) => formatMeasureValue(v, spec.unit);
    const wilson = isGenuineSubset ? wilsonInterval(m.numerator, m.denominator) : null;
    const series: TimeSeriesPoint[] = years.map((yr) => {
      const own = store.countyYearMap.get(`${yr}:${c.fips}`);
      const ownMetric = own ? getMetricFromCounty(own, rule.measure) : null;
      const q = computeQuantiles(
        (store.countiesByYear.get(yr) ?? [])
          .filter((o) => o.fips !== c.fips && peerGroupOf(o)?.bucketKey === bucketKey && (yr !== year || cleanPeerFips.has(o.fips)))
          .map((o) => valueOf(o, rule.measure)),
      );
      return {
        year: yr,
        value: ownMetric?.value ?? null,
        peerMedian: q?.median ?? null,
        peerP25: q?.p25 ?? null,
        peerP75: q?.p75 ?? null,
        numerator: ownMetric?.numerator ?? null,
        denominator: ownMetric?.denominator ?? null,
        partialCoverage: ownMetric && partialShare(ownMetric, 'county'),
        coverageNote: own && ownMetric ? partialNote(ownMetric, own.countyName, 'county') : null,
      };
    });
    const sentence = rule.sentence(p);
    const detail = rule.detail(p);

    return {
      id,
      kind: 'place',
      kindLabel: KIND_LABEL.place,
      questionSlug: question.slug,
      questionTitle: question.title,
      topicSlug: question.topic.slug,
      topicName: question.topic.name,
      title: rule.title(p),
      subtitle: detail ? `${sentence} ${detail}` : sentence,
      plainSentence: sentence,
      placeName: `${c.countyName}, ${c.stateAbbr}`,
      stateAbbr: c.stateAbbr,
      countyFips: c.fips,
      statesNamed: [c.stateAbbr],
      year,
      ...counts,
      status: cmp.status,
      statusLabel: cmp.label,
      headlineNumber: formatMeasureValue(p.value, spec.unit),
      technicalStat: !isGenuineSubset
        ? `${(m.numerator ?? 0).toLocaleString('en-US')} ${spec.nounPlural} ÷ ${(m.denominator ?? 0).toLocaleString('en-US')} ${spec.unit === 'per1k' ? 'votes' : spec.unit === 'percent' ? 'registered voters' : `${spec.per ?? 'place'}s`} = ${inUnit(p.value)}`
        : `${(m.numerator ?? 0).toLocaleString('en-US')} of ${(m.denominator ?? 0).toLocaleString('en-US')} ${spec.nounPlural} (${inUnit(p.value)}, 95% CI ${formatWilsonCI(wilson, spec.unit) ?? 'n/a'})${steady ? `. Adjusted for county size: ${inUnit(steady.rate)}, and at least ${inUnit(steady.low)}. Nine in ten similar counties are below ${inUnit(steady.p90)}` : ''}`,
      measureKey: rule.measure,
      measureLabel: spec.label,
      measureUnit: spec.unit,
      value: p.value,
      peerMedian: cmp.peerMedian,
      peerP25: cmp.peerP25,
      peerP75: cmp.peerP75,
      peerGroupLabel: p.bucketLabel,
      peerCount: cmp.peerCount,
      wilsonCI: wilson,
      formattedWilsonCI: formatWilsonCI(wilson, spec.unit),
      zScore: cmp.zScore,
      numerator: m.numerator,
      denominator: m.denominator,
      reportingScore: c.reportingPct,
      series,
      seriesDescription: `${yearSpan(series.map((s) => s.year))}, against similar counties: other ${p.bucketLabel}. The band shows where the middle half of them fall.`,
      csvExportUrl: `/api/findings/${id}/export.csv`,
      basis,
      checks,
      secondSource: rule.secondSource?.(p) ?? NO_SECOND_SOURCE,
      context: [...rule.context(p), ...reportingNote(c)],
      unknowns: [...notAskedYet(c.fips), ...rule.unknowns],
      action: rule.advice(p),
      glossary: [
        ...rule.glossary,
        {
          term: 'Similar counties',
          plain: `Counties in the same group by number of voters, and about as rural or urban. Here: ${cmp.peerCount.toLocaleString('en-US')} other ${p.bucketLabel} that reported this (${p.bucketRange}).`,
        },
        CHECKS_GLOSSARY,
      ],
      nextLinks: [
        {
          label: `Everything about ${c.countyName}`,
          description: 'Every measure we have for this county, next to similar counties.',
          to: `/places/${abbr}/${c.fips}`,
        },
        {
          label: `Other counties in ${p.stateName}`,
          description: `See the same measure for every county in ${p.stateName}.`,
          to: `/places/${abbr}?measure=${rule.measure}`,
        },
        { label: question.title, description: question.shortDesc, to: question.path },
        {
          label: 'How we rank findings',
          description: 'What a check is, and what it takes to be listed here.',
          to: '/how-we-know',
        },
      ],
    } satisfies FindingDetail;
  });
}

/** Every finding, in the order they are listed. */
export function buildFindings(store: CoreStore, unusual: UnusualByOffice = new Map()): FindingDetail[] {
  const places = [mailRule(store), removalsRule(store, unusual), provisionalRule(store), pollingRule(store, unusual)].flatMap((rule) => buildPlaceFindings(store, rule, unusual));
  return [...places, ...buildPatternFindings(store)].sort(byChecks);
}

import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { api, type MethodPayload } from '../api';
import { ApiLink } from '../components/ApiLink';
import { ElectionToCome } from '../components/ElectionToCome';
import { newerExplanations } from '../components/Inconsistent';
import { IS_STATIC } from '../transport';
import { ErrorState, LoadingState, NewTabLink, UnknownsBox } from '../components/UiPrimitives';
import { SortableTable } from '../components/SortableTable';
import { MIN_PEERS, PEER_SETTING_WORDS, PEER_SIZE_WORDS, UNUSUAL_SPREAD } from '../../server/analytics';
import { INCONSISTENT, UNUSUAL } from '../../inconsistent';
import { isAboutPlace, officesNamed } from '../../server/errata-list';
import { joinWords } from '../../server/narrative';
import { MAX_MISSING_COUNTY_SHARE, MIN_COVERAGE, MIN_FULL_COVERAGE, MIN_FULL_STATE_COVERAGE } from '../../server/state-rate-math';
import { FIRST_ERRATA, SURVEY_ITEM_YEAR } from '../../server/thresholds';
import { CONTACT_EMAIL, ERRATA_EDIT_URL, REPO_URL, SITE_NAME, usePageTitle } from '../site';
import { useLatest } from '../use-latest';
import { checkTestWords, finiteNumber, longDate } from '../../check-test';
import { percent } from '../../percent';

/** The list of known errors is over a thousand lines long, so the page opens with the first few. */
/** The newest year in a list such as "2020;2024". */
function lastYear(years: string | undefined): number | null {
  return Number(years?.match(/\d{4}/g)?.at(-1)) || null;
}

function basisLabel(basis: string | undefined): string {
  if (basis === 'contradiction') return 'Contradiction';
  if (basis === 'judgment') return 'Judgment call';
  return 'Not specified';
}

export function MethodPage({ initialData = null }: { initialData?: Awaited<ReturnType<typeof api.getMethod>> | null } = {}) {
  const [data, setData] = useState<Awaited<ReturnType<typeof api.getMethod>> | null>(initialData);
  const [error, setError] = useState<string | null>(null);
  const [filterPlace, setFilterPlace] = useState('');
  const [filterYear, setFilterYear] = useState('');
  const [filterItem, setFilterItem] = useState('');
  const [errata, setErrata] = useState<MethodPayload['errata'] | null>(null);
  const [errataFailed, setErrataFailed] = useState(false);
  const latest = useLatest();
  const latestErrata = useLatest();
  usePageTitle('How we know');

  const load = () => {
    setError(null);
    latest(api.getMethod(), setData, setError);
  };

  const loadErrata = () => {
    setErrataFailed(false);
    latestErrata(api.getErrata(), setErrata, () => setErrataFailed(true));
  };

  useEffect(() => {
    load();
  }, []);

  // The page shows first, then the rest of its longest list follows.
  const hasMore = Boolean(data?.errataCount && data.errataCount.all > data.errata.length);
  useEffect(() => {
    if (hasMore) loadErrata();
  }, [hasMore]);

  if (error) return <ErrorState message={error} onRetry={load} />;
  if (!data) return <LoadingState message="Loading how we know..." />;

  const n = (v: number) => v.toLocaleString('en-US');
  const r = data.rules;

  const steps = [
    {
      title: 'Measure',
      body: `We work out the same rates for every county and state that answered, from ${data.yearSpan}.`,
      detail: `Rates come from ${data.measures.length} measures. A year is drawn on a finding's chart only if at least ${percent(r.minYearCoverage)} of places reported it.`,
    },
    {
      title: 'Compare fairly',
      body: 'Each county is compared with similar counties, with the rest of its state, and with its own past.',
      detail: `Similar means in the same group by number of voters and by the share of people in rural areas. By voters, a county is ${PEER_SIZE_WORDS.join(', ')}. By share, it is ${PEER_SETTING_WORDS.join(', ')}. Two very large counties can still differ a lot in size. In New England and Wisconsin, where cities and towns run elections, we add up their reports for each county and compare those areas only with each other. A group needs at least ${MIN_PEERS} others with a number. “Its own past” is the last ${r.historyElections} elections of the same kind that it reported: presidential years with presidential years, midterms with midterms. A county stands out from its past only if its number is higher than in all of them${r.minPastElections ? `, and only if there are at least ${r.minPastElections}` : ''}. For the share of mail ballots sent back, places that mail every voter a ballot are compared only with each other. For election spending per voter, each state counts different costs, so counties are compared only with the other counties in the same state (and states are not compared with each other).`,
    },
    {
      title: 'Check it other ways',
      body: 'The headline is always a comparison with similar counties or other states. Does it stand out in other comparisons too? Some use the same federal survey. Others use separate records, such as state files, moves and deaths, and voting machine inventories.',
      detail: 'The headline’s own comparison is shown but not counted. The others can come out either way. When we can’t compare one — because we have no record, too few years or similar counties have a number, or a number is held back as unusual — we mark it “Not compared,” and it never counts in a finding’s favor. For most findings we have no second source for the number itself, and the page says so.',
    },
    {
      title: 'Count the comparisons',
      body: 'Findings are ranked by how many comparisons they stand out in, then by what share that is.',
      detail: `A county is listed only if it stands out in more than half of them. A pattern has to hold up in more than half, and in at least ${r.minPatternChecks}. State rules, reporting scores, mail delivery times and how often ballot problems got fixed are shown for context and never counted. When counties tie, one that stands out in a separate record too comes first, then the one furthest from similar counties. When patterns tie, the one that covers more states comes first. We list at most ${r.maxPlacesPerQuestion} counties for each question, from different states. The front page shows the first county that stands out in a record from outside the federal survey, the first county on another topic, and the first pattern.`,
    },
    {
      title: 'Show our work',
      body: 'Every finding is written in plain language. The exact numbers, likely ranges and sources are one tap away.',
      detail: '“Show the numbers” is on every finding, topic, state and county page.',
    },
  ];

  const test = data.checkTest;
  const example = data.example;
  const testWords = checkTestWords(test);
  const testRules = finiteNumber(test?.rules_checked);
  const testSeed = test?.seed?.trim() || '';
  const testSha = test?.git_sha?.trim() || '';
  const provenanceParts: React.ReactNode[] = [];
  if (testWords && ((testRules !== null && testRules > 0) || testSeed || testSha)) {
    provenanceParts.push(
      <a key="script" href={`${REPO_URL}/blob/main/scripts/run_check_tests.py`} className="text-[var(--blue)] underline">
        our script
      </a>,
    );
    if (testSeed) {
      provenanceParts.push(`its starting number ${testSeed} (the “seed”)`);
    }
    if (testSha) {
      const ruleLabel =
        testRules !== null && testRules > 0
          ? `the ${n(testRules)} ${testRules === 1 ? 'rule' : 'rules'} of that day`
          : 'the rules of that day';
      provenanceParts.push(
        <a key="rules" href={`${REPO_URL}/tree/${encodeURIComponent(testSha)}/sources`} className="text-[var(--blue)] underline">
          {ruleLabel}
        </a>,
      );
    } else if (testRules !== null && testRules > 0) {
      provenanceParts.push(`the ${n(testRules)} ${testRules === 1 ? 'rule' : 'rules'}`);
    }
  }
  const own = data.stateFiles;
  const allErrata = errata ?? data.errata;
  const isWaiting = hasMore && errata === null;
  const errataCount = data.errataCount?.all ?? data.errata.length;
  const judged = data.errataCount?.judged ?? data.errata.filter((e) => e.basis === 'judgment').length;
  const listed = new Map(data.datasets.map((d) => [d.alias, d.rows]));
  const kinds = [
    {
      name: INCONSISTENT,
      table: 'survey-inconsistent-numbers',
      body: "Another record contradicts the number, or it can't be true, or it looks like a known kind of mistake. For example, a part is larger than its total, there are far fewer ballots than votes for president, or two counties hold each other's numbers. We show it with this mark and the reason. We leave it out of rates and totals.",
    },
    {
      name: 'Read as no answer',
      table: 'survey-unanswered-numbers',
      body: "The office filed a number that can't be an answer, most often a 0 where it reports voters or ballots elsewhere. We treat it as a blank, and list it with the reason.",
    },
    {
      name: 'Changed',
      table: 'survey-changed-values',
      body: 'We put another value in place of the one in the file. Most of these numbers were on another office’s row, or were a 0 in 2006 that stands for no answer. The list has what the file says, what we show and why.',
    },
    {
      name: UNUSUAL,
      table: 'survey-unusual-numbers',
      body: "Most of these numbers are at least 5 times above or below what the office usually reports, or are a 0 where we would expect a number. Others rest on an office's estimate, differ sharply from another record, are parts that don't add up to their total, or don't fit how the voter list grew or shrank from one survey to the next. We can't tell yet which number is wrong, or whether any is wrong. It can be real: a new law, a one-time cleanup of the voter list, or the 2020 pandemic. We still show the rate, with a note beside it. We don't call it higher or lower than most, and we leave it out of findings, rankings and the numbers we compare other places with.",
    },
  ];

  const origin = typeof window !== 'undefined' ? window.location.origin : '';
  const citation = `${SITE_NAME}. Data release ${data.catalogVersion}.${origin ? ` ${origin}` : ''}`;
  const postRelease = data.postReleaseReviews;
  const introChecked = finiteNumber(own?.compared_before) ?? finiteNumber(own?.compared);
  const introReversed = finiteNumber(own?.retracted_to_clean) ?? finiteNumber(own?.marks_taken_back);
  const placeQuery = filterPlace.trim().toLowerCase();
  const yearQuery = filterYear.trim();
  const itemQuery = filterItem.trim().toLowerCase();
  const filteredErrata = allErrata.filter((row) => {
    if (placeQuery) {
      if (!isAboutPlace(row, placeQuery)) return false;
    }
    if (yearQuery && !(row.years ?? '').includes(yearQuery)) return false;
    if (itemQuery) {
      const hay = `${row.affected_columns ?? ''} ${row.erratum_id ?? ''} ${row.evidence_summary ?? ''}`.toLowerCase();
      if (!hay.includes(itemQuery)) return false;
    }
    return true;
  });
  // An entry about many offices may not name them all, so this says why it is listed.
  const namedOnlyInList = (row: Record<string, string>): string[] | null => {
    const found = placeQuery ? officesNamed(row, placeQuery).filter((o) => !row.evidence_summary?.includes(o)) : [];
    return found.length > 0 ? found : null;
  };
  const mailSubject = [
    `Record note for ${SITE_NAME}`,
    filterPlace.trim() && `(${filterPlace.trim()})`,
    filterYear.trim() && filterYear.trim(),
    filterItem.trim() && filterItem.trim(),
  ].filter(Boolean).join(' ');
  const mailBody = [
    'Place (state/county/office): ' + (filterPlace.trim() || ''),
    'Election year: ' + (filterYear.trim() || ''),
    'Survey question or measure: ' + (filterItem.trim() || ''),
    'Official record or explanation: ',
  ].join('\n');
  const mailtoHref = `mailto:${CONTACT_EMAIL}?subject=${encodeURIComponent(mailSubject)}&body=${encodeURIComponent(mailBody)}`;
  const apiExamples = [
    { path: '/api/findings', what: 'Every finding, with its comparisons' },
    { path: `/api/explore?measure=mail_rejection_rate&level=county&year=${data.latestYear}`, what: 'One measure for every county' },
    { path: `/api/explore/export.csv?measure=mail_rejection_rate&level=state&year=${data.latestYear}`, what: 'The same table as a CSV file' },
    { path: `/api/places/states?year=${data.latestYear}`, what: 'Every state for one election' },
  ];

  return (
    <div className="py-10 sm:py-12">
      <div className="dd-container space-y-14">
        <header>
          <p className="eyebrow m-0 mb-2">How we know</p>
          <h1 className="font-serif text-[clamp(32px,4.5vw,48px)] font-semibold m-0 mb-4">How do we know?</h1>
          <p className="text-[18px] text-[var(--ink-soft)] m-0 max-w-[70ch] leading-relaxed">
            {example && (
              <>
                Here is one example of what we check. In {example.year}, the federal survey listed{' '}
                <strong className="text-[var(--ink)]">{n(example.filed)}</strong> rejected mail ballots for{' '}
                <Link to={example.path} className="text-[var(--blue)] underline">
                  {example.place}
                </Link>
                . The state’s own file listed{' '}
                <strong className="text-[var(--ink)]">{n(example.official)}</strong>. We use the state’s number in our rates. The
                survey’s number stays on the county’s page, with a mark and the reason.{' '}
              </>
            )}
            {introChecked !== null && introReversed !== null && (
              <>
                We compared <strong className="text-[var(--ink)]">{n(introChecked)}</strong> survey numbers with state files. That also
                made us take back <strong className="text-[var(--ink)]">{n(introReversed)}</strong> of our own marks, because the
                office’s number held up.
              </>
            )}
          </p>
          <p className="text-[16px] text-[var(--ink-soft)] m-0 mt-3 max-w-[70ch] leading-relaxed">
            We don't rank findings by the most shocking number. A finding moves up when it stands out in more comparisons,
            and it is left out when the records behind it are thin, documented as inconsistent, or marked as unusual.
            {testWords && ` ${testWords} That says how good the checks are, not how many mistakes are left on this site.`}
          </p>
        </header>

        <ol className="list-none p-0 grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-4" aria-label="How a finding is made">
          {steps.map((s, i) => (
            <li key={s.title} className="dd-card p-5 flex flex-col gap-2.5">
              <span className="font-mono-data text-[26px] text-[var(--orange-deep)]" aria-hidden="true">
                {String(i + 1).padStart(2, '0')}
              </span>
              <h2 className="font-serif text-[21px] font-semibold m-0">{s.title}</h2>
              <p className="text-[15px] text-[var(--ink-soft)] m-0 leading-relaxed">{s.body}</p>
              <p className="text-[13px] text-[var(--ink-muted)] m-0 mt-auto pt-3 border-t border-[var(--line)]">{s.detail}</p>
            </li>
          ))}
        </ol>

        <section aria-labelledby="kinds-heading">
          <h2 id="kinds-heading" className="font-serif text-[30px] font-semibold m-0 mb-5">
            What kinds of findings are there?
          </h2>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-5">
            <div className="night-band rounded-[6px] p-6">
              <p className="eyebrow m-0 mb-2">Seen across states · {r.patternsNow} now</p>
              <h3 className="font-serif text-[23px] font-semibold m-0 mb-2">The same thing shows up in many places at once</h3>
              <p className="text-[15px] text-[var(--on-night-muted)] m-0">
                Useful for policy questions: what happened after a law, a program or a practice
                changed in many states?
              </p>
            </div>
            <div className="dd-card p-6">
              <p className="eyebrow m-0 mb-2 text-[var(--orange-deep)]">One place stands out · {r.placesNow} now</p>
              <h3 className="font-serif text-[23px] font-semibold m-0 mb-2">One county stands out in several comparisons</h3>
              <p className="text-[15px] text-[var(--ink-soft)] m-0">
                Useful for residents and reporters: the number is unusual, and it's worth asking the
                election office why.
              </p>
            </div>
          </div>
        </section>

        <section id="mistake-or-unusual" aria-labelledby="mistake-heading">
          <h2 id="mistake-heading" className="font-serif text-[30px] font-semibold m-0 mb-3">
            How do we tell a mistake from an unusual number?
          </h2>
          <p className="text-[15px] text-[var(--ink-soft)] m-0 mb-5 max-w-[75ch]">
            Election offices report these numbers to the federal government, and some are wrong. Being unusual isn't
            enough for us to call a number a mistake. We look for something that contradicts it, or for a
            pattern that a known kind of mistake leaves behind.
          </p>
          <div className="dd-card divide-y divide-[var(--line)]">
            {kinds.map((k) => (
              <div key={k.name} className="p-4 sm:p-5">
                <h3 className="text-[16px] font-semibold m-0 mb-1">{k.name}</h3>
                <p className="text-[15px] text-[var(--ink-soft)] m-0 max-w-[80ch]">{k.body}</p>
                {listed.has(k.table) && (
                  <p className="text-[14px] m-0 mt-2">
                    <Link to={`/data/${k.table}`} className="text-[var(--blue)] underline">
                      See all {n(listed.get(k.table)!)}
                    </Link>
                  </p>
                )}
                {k.table === 'survey-unusual-numbers' && postRelease && postRelease.count > 0 && (
                  <p className="text-[13px] text-[var(--ink-soft)] m-0 mt-2">
                    {newerExplanations(postRelease.count)}:{' '}
                    <a href={postRelease.jsonPath} className="text-[var(--blue)] underline inline-flex items-center py-1 px-1">
                      JSON
                    </a>
                    {' · '}
                    <a href={postRelease.csvPath} className="text-[var(--blue)] underline inline-flex items-center py-1 px-1">
                      CSV
                    </a>
                  </p>
                )}
              </div>
            ))}
          </div>
          <h3 className="text-[18px] font-semibold m-0 mt-6 mb-2">Where we can be wrong</h3>
          <ul className="m-0 pl-5 space-y-2 text-[15px] text-[var(--ink-soft)] max-w-[80ch]">
            <li>
              <strong className="text-[var(--ink)]">Some marks are judgment calls.</strong> We also mark some numbers as inconsistent
              that we can't prove to be the wrong ones, because they look like a known kind of mistake. Examples are an office's number
              that is at least 50 times below its usual one, an answer that repeats the office's earlier survey, two
              answers that seem to have traded places, and poll workers that a state seems to have worked out from its number of
              polling places. Only the offices know. The reason next to each mark says what we compared.
              {judged > 0 && ` Of the ${n(errataCount)} problems in our public list, ${n(judged)} rest on a judgment call, and each of those says so.`}
            </li>
            <li>
              <strong className="text-[var(--ink)]">Our checks miss some mistakes.</strong>{' '}
              {testWords ?? 'Some numbers on this site are wrong without a mark.'}
              {provenanceParts.length > 1 && (
                <>
                  {' You can repeat the test with '}
                  {provenanceParts.map((part, idx) => (
                    <React.Fragment key={idx}>
                      {idx > 0 && (idx === provenanceParts.length - 1 ? ' and ' : ', ')}
                      {part}
                    </React.Fragment>
                  ))}
                  .
                </>
              )}
              {testWords && ' That says how good the checks are, not how many numbers on this site are wrong. But some are, without a mark.'}
            </li>
            <li>
              <strong className="text-[var(--ink)]">What our checks can and can’t see.</strong> We would rather miss a
              mistake than mark a true number wrong. Because of that rule, our checks are strong on big or
              self-contradicting mistakes and blind to quiet ones.
              <ul className="m-0 mt-2 pl-5 space-y-1">
                <li>
                  <strong className="text-[var(--ink)]">What we usually catch:</strong> totals that don’t fit their parts;
                  ballots that don’t match certified election results; deaths removed that exceed the people who died in a
                  county; a county’s numbers sitting on a much larger or smaller neighbor’s row; and an office filing an
                  earlier year’s counts again.
                </li>
                <li>
                  <strong className="text-[var(--ink)]">What we often can’t see:</strong> small mistakes that still look
                  plausible (such as two similar-sized counties swapping numbers, or a 1%–2% mix-up between overseas and
                  domestic mail ballots where all totals still add up); an office that pooled primary and general elections
                  together consistently; a real zero left blank in just a few counties; or a mistake in a single county’s
                  sub-category when no state record exists to check it against.
                </li>
              </ul>
            </li>
            {own && (() => {
              const comparedBefore = finiteNumber(own.compared_before) ?? finiteNumber(own.compared);
              const fit = finiteNumber(own.fit);
              const reviewedKept =
                finiteNumber(own.reviewed_kept) ??
                (comparedBefore !== null && fit !== null ? comparedBefore - fit : null);
              const newlyMarked = finiteNumber(own.newly_marked);
              const retracted = finiteNumber(own.retracted_to_clean) ?? finiteNumber(own.marks_taken_back);
              const blankToSet = finiteNumber(own.blank_to_set);
              const reattributedErratum = finiteNumber(own.reattributed_erratum_id);
              const reattributed = finiteNumber(own.reattributed_or_set);
              const summaryParts: string[] = [];
              if (fit !== null) summaryParts.push(`${n(fit)} are within 5%, or 10 or fewer apart`);
              if (reviewedKept !== null) summaryParts.push(`${n(reviewedKept)} were reviewed one by one and kept`);
              if (newlyMarked !== null) summaryParts.push(`${n(newlyMarked)} were newly marked as inconsistent`);
              const markUpdates: string[] = [];
              if (retracted !== null) markUpdates.push(`remove ${n(retracted)} of our own marks`);
              if (blankToSet !== null && reattributedErratum !== null) {
                markUpdates.push(`replace ${n(blankToSet)} with official counts`);
                markUpdates.push(`update ${n(reattributedErratum)} others with clearer explanations while keeping them out of rates`);
              } else if (reattributed !== null) {
                markUpdates.push(`update ${n(reattributed)} other entries`);
              }
              return (
                <li>
                  <strong className="text-[var(--ink)]">We could compare only some states with their own files.</strong>{' '}
                  {`${own.states} publish counts of voters or ballots by county or town, for some of the elections from ${own.first_year} to ${own.last_year}.`}
                  {comparedBefore !== null && summaryParts.length > 0
                    ? ` Of ${n(comparedBefore)} survey numbers without a mark before this comparison${own.date ? ` on ${longDate(own.date)}` : ''}, ${summaryParts.join(', ')}.`
                    : ''}
                  {" For some differences, the state's file is the wrong one, or it counts differently. For the rest, we can't tell which of the two is wrong."}
                  {markUpdates.length > 0
                    ? ` The comparison also led us to ${
                        markUpdates.length === 1
                          ? markUpdates[0]
                          : `${markUpdates.slice(0, -1).join(', ')}, and ${markUpdates.at(-1)}`
                      }.`
                    : ''}
                  {' The offices may have sent the same mistake to both, and other states may do better or worse.'}
                </li>
              );
            })()}
            <li>
              <strong className="text-[var(--ink)]">A number without a mark isn’t proven right.</strong> It only fits
              everything we could compare it with. We have most to compare for registered voters and ballots cast, such as
              votes and population. For mail ballots we also have the state’s own count, in a few states. For most other
              answers we have only the survey itself. Our checks can’t see a small slip, a number that was worked out to fit
              the others, or a blank that stands for zero. A mistake that a whole state made in the same way is also hard to
              see, because its offices agree with each other.
            </li>
            <li>
              <strong className="text-[var(--ink)]">We may mark a number that is right.</strong> That is why it stays on
              the page as it was reported, with the reason.{' '}
              <a href="#mistakes" className="text-[var(--blue)] underline">
                Tell us if you know better
              </a>
              .
            </li>
          </ul>
        </section>

        <UnknownsBox
          heading="How do we avoid getting it wrong?"
          items={[
            'Many comparisons set the same federal survey against other places or other years. They show that a number is unusual, but they cannot rule out a mistake in what an office reported.',
            'A pattern is not proof. Findings say “look here”, never “this was illegal” or “this caused that”.',
            `Small places can swing a lot from one odd year. To be listed, a county needs at least ${n(r.placeMinimums.mailBallots)} mail ballots sent back, ${n(r.placeMinimums.registeredVoters)} registered voters, ${n(r.placeMinimums.votesCast)} votes cast or ${n(r.placeMinimums.pollingPlaces)} polling places, depending on the measure. For a share of ballots or voters, even the low end of its rate adjusted for county size has to be higher than nine in ten similar counties.`,
            `Known reporting errors are left out of findings, totals and rates. The page of a place still shows the number as the federal file has it, marked “inconsistent”, next to what it conflicts with. We keep a public list of ${n(errataCount)} known or likely errors, with the reason for each. One can affect many numbers.`,
            'Blank is not zero. “Not available” and blank answers lower the reporting score. An empty row for “other” kinds doesn’t, because most offices have nothing to put in it. Questions that do not apply are kept separate from both zero and “not available”, and are left out of the score and every rate.',
            `A rate counts only the offices whose numbers fit together. We show one for a county or state when those offices have at least ${percent(MIN_COVERAGE)} of its voters. A state also gets none when one county without a number has more than ${percent(MAX_MISSING_COUNTY_SHARE)} of its voters, or when most of its voters are at offices that say the question doesn’t apply to them. We say how much a rate covers when that is less than ${percent(MIN_FULL_STATE_COVERAGE)} of a state or ${percent(MIN_FULL_COVERAGE)} of a county. A rate above 100% is a mistake, so we show none.`,
            'A state\'s voters per poll worker and spending per voter are all of its voters or spending added up, so that every voter counts once. The range next to them shows where the middle half of its counties or towns are.',
            'We use neutral words about voter lists. Removals are shown next to how many we would expect from people moving or dying, not as accusations.',
            `Wait times are direct weighted averages for people who voted in person, from a survey of about 200 voters per state (not modeled estimates). We show an average only when at least ${r.minWaitAnswers} in-person voters answered. Where fewer did in a county, we show its state's average. The survey has too few answers in any one county to compare it with others, so a county's wait never counts for a finding.`,
          ]}
        />

        <section id="measures" aria-labelledby="measures-heading">
          <h2 id="measures-heading" className="font-serif text-[28px] font-semibold m-0 mb-4">What do we measure?</h2>
          <p className="text-[15px] text-[var(--ink-soft)] m-0 mb-4 max-w-[75ch]">
            Codes like C9a are question numbers in the {SURVEY_ITEM_YEAR} federal survey. The same question can have a
            different number in other years. “Higher than most” means a place is in the top tenth of
            the places it is compared with, or at least {UNUSUAL_SPREAD} standard deviations above the middle one, and
            the gap is more than a rounding difference. We compare only when at least {MIN_PEERS} other places have a number. “Lower than most” is the reverse. Everything else is “Typical”.
          </p>
          <div className="dd-card divide-y divide-[var(--line)]">
            {data.measures.map((m) => (
              <div key={m.key} className="p-4 sm:p-5">
                <h3 className="text-[16px] font-semibold m-0 mb-1">
                  <Link to={`/explore?measure=${m.key}`} className="text-[var(--blue)] hover:underline">
                    {m.label}
                  </Link>
                </h3>
                <p className="text-[15px] text-[var(--ink-soft)] m-0">{m.description}</p>
                <p className="font-mono-data text-[12px] text-[var(--ink-muted)] mt-1.5 mb-0">
                  {m.formula} · {m.source}
                </p>
              </div>
            ))}
          </div>
        </section>

        <section id="small-counties" aria-labelledby="small-counties-heading">
          <h2 id="small-counties-heading" className="font-serif text-[28px] font-semibold m-0 mb-4">
            What does “adjusted for small county size” mean?
          </h2>
          <div className="grid gap-3 text-[15px] text-[var(--ink-soft)] max-w-[75ch]">
            <p className="m-0">
              Say 5 of a county's 40 mail ballots were rejected. That is 12.5%, but with two fewer it would have been 7.5%. A
              ranking of such rates mostly shows which counties are small. So <Link to="/explore" className="text-[var(--blue)] underline">Chart and compare</Link> ranks
              counties by an adjusted rate: what each one's would be with some more ballots, at the rate of all counties
              together. That moves a small county a lot and a large one hardly at all.
            </p>
            <p className="m-0">
              The adjusted rate is our estimate, for comparing counties. It doesn't correct what an office reported. The raw rate
              and the two counts behind it always stand next to it, and the pages of places show the raw rate.
            </p>
            <p className="m-0 text-[13px] text-[var(--ink-muted)]">
              For statisticians: a beta-binomial empirical Bayes estimate, fitted by the method of moments for each measure and
              year to the counties with at least {r.minCases} cases. The likely range is the 95% Wilson interval of the raw rate, so it
              uses only the county's own counts, and the adjusted rate of a county with few cases can fall outside it. Offices
              count every ballot, so the range isn't a margin of error of a sample. It shows how far chance alone could move a
              rate from so few cases.
            </p>
          </div>
        </section>

        <section id="errata" aria-labelledby="errata-heading">
          <h2 id="errata-heading" className="font-serif text-[28px] font-semibold m-0 mb-2">
            Documented issues in the records
          </h2>
          <p className="text-[15px] text-[var(--ink-soft)] m-0 mb-4">
            {n(errataCount)} documented issues so far, without the ones that a newer entry replaced. You can hide these places in{' '}
            <Link to="/explore?hideErrata=1" className="text-[var(--blue)] underline">
              Chart and compare
            </Link>
            .
          </p>
          <div className="dd-card p-4 mb-5 grid grid-cols-1 sm:grid-cols-3 gap-3" role="search" aria-label="Filter documented issues">
            <div>
              <label htmlFor="errata-filter-place" className="block text-[13px] font-medium text-[var(--ink-soft)] mb-1">
                Place or state
              </label>
              <input
                id="errata-filter-place"
                type="search"
                value={filterPlace}
                onChange={(e) => setFilterPlace(e.target.value)}
                placeholder="e.g. Ohio, or Fulton County, GA"
                className="dd-input w-full min-h-[44px]"
              />
            </div>
            <div>
              <label htmlFor="errata-filter-year" className="block text-[13px] font-medium text-[var(--ink-soft)] mb-1">
                Election year
              </label>
              <input
                id="errata-filter-year"
                type="search"
                value={filterYear}
                onChange={(e) => setFilterYear(e.target.value)}
                placeholder="e.g. 2024"
                className="dd-input w-full min-h-[44px]"
              />
            </div>
            <div>
              <label htmlFor="errata-filter-item" className="block text-[13px] font-medium text-[var(--ink-soft)] mb-1">
                Question or measure
              </label>
              <input
                id="errata-filter-item"
                type="search"
                value={filterItem}
                onChange={(e) => setFilterItem(e.target.value)}
                placeholder="e.g. mail ballots, provisional ballots"
                className="dd-input w-full min-h-[44px]"
              />
            </div>
            {(placeQuery || yearQuery || itemQuery) && (
              <div className="sm:col-span-3 flex flex-wrap items-center justify-between gap-2 text-[13px] text-[var(--ink-soft)]">
                <span>
                  {isWaiting ? 'Loading the whole list...' : `Showing ${n(filteredErrata.length)} of ${n(errataCount)} documented issues.`}
                  {' '}Your filter also pre-fills the email link below.
                </span>
                <button
                  type="button"
                  onClick={() => { setFilterPlace(''); setFilterYear(''); setFilterItem(''); }}
                  className="dd-btn dd-btn-secondary !py-1 min-h-[44px]"
                >
                  Clear filters
                </button>
              </div>
            )}
          </div>
          <div className="table-scroll" tabIndex={0} role="region" aria-label="Documented issues">
            <SortableTable
              columns={[
                { label: 'Year', value: (row) => lastYear(row.years) },
                { label: 'State', value: (row) => row.state_abbr || null },
                { label: 'Basis', value: (row) => basisLabel(row.basis) },
                { label: 'Why it is marked', value: (row) => row.evidence_summary || row.pipeline_handling || null },
                { label: 'Survey item', value: (row) => row.affected_columns || row.erratum_id || null },
              ]}
              rows={filteredErrata}
              firstRows={FIRST_ERRATA}
              empty={isWaiting ? 'Loading the whole list...' : 'No documented issues match your filter.'}
            >
              {(row, idx) => (
                <tr key={row.erratum_id || idx}>
                  <td className="font-mono-data whitespace-nowrap">{row.years || 'All years'}</td>
                  <td className="font-mono-data font-semibold">
                    {row.state_abbr ? (
                      <Link to={`/places/${row.state_abbr.toLowerCase()}`} className="text-[var(--blue)] hover:underline">
                        {row.state_abbr}
                      </Link>
                    ) : (
                      'All'
                    )}
                  </td>
                  <td className="text-[13px] whitespace-nowrap text-[var(--ink-soft)]">
                    {basisLabel(row.basis)}
                  </td>
                  <td className="text-[14px] text-[var(--ink-soft)]">
                    {row.evidence_summary || row.pipeline_handling || 'No description'}
                    {namedOnlyInList(row) && ` Among these offices: ${joinWords(namedOnlyInList(row)!)}.`}
                  </td>
                  <td className="font-mono-data text-[12px] max-w-[26ch] break-words">
                    {(row.affected_columns || row.erratum_id || '').replace(/[;,]\s*/g, ', ')}
                  </td>
                </tr>
              )}
            </SortableTable>
          </div>
          {isWaiting && (errataFailed ? (
            <p role="alert" className="text-[14px] m-0 mt-3">
              We couldn't load the rest of the list.{' '}
              <button type="button" onClick={loadErrata} className="dd-btn dd-btn-secondary">Try again</button>
            </p>
          ) : (
            <p role="status" className="text-[14px] text-[var(--ink-soft)] m-0 mt-3">Loading the other {n(errataCount - data.errata.length)}...</p>
          ))}
        </section>

        {(data.tableCorrections ?? []).length > 0 && (() => {
          const tableCorrections = data.tableCorrections ?? [];
          const totalEntries = tableCorrections.reduce((sum, t) => sum + t.count, 0);
          const scopeLabel = (scopes: Array<'site_overlay' | 'build_applied' | 'applied_downstream'>) =>
            scopes.includes('site_overlay') && scopes.includes('build_applied')
              ? 'Applied on this site and baked into download'
              : scopes.includes('site_overlay')
                ? 'Applied on this site'
                : scopes.includes('build_applied')
                  ? 'Baked into download'
                  : 'Applied in derived table';
          return (
            <section id="table-corrections" aria-labelledby="table-corrections-heading">
              <h2 id="table-corrections-heading" className="font-serif text-[28px] font-semibold m-0 mb-2">
                Primary-source corrections to other tables
              </h2>
              <p className="text-[15px] text-[var(--ink-soft)] m-0 mb-5 max-w-[75ch]">
                Separate from the federal survey list above, we track {n(totalEntries)} primary-source corrections
                across {tableCorrections.length} tables. <strong>Applied on this site</strong> means pages use the
                correction when they load, while raw downloads still hold the published file before that fix.{' '}
                <strong>Baked into download</strong> means the fix is already inside that derived table’s download
                (raw source files stay as originally published).
              </p>
              <div className="table-scroll" tabIndex={0} role="region" aria-label="Primary-source corrections by table">
                <SortableTable
                  columns={[
                    { label: 'Table', value: (t) => t.name },
                    { label: 'Entries', value: (t) => t.count },
                    { label: 'Where applied', value: (t) => scopeLabel(t.scopes) },
                  ]}
                  rows={tableCorrections}
                >
                  {(t) => (
                    <tr key={t.alias}>
                      <td className="text-[14px]">
                        {listed.has(t.alias) ? (
                          <Link to={`/data/${t.alias}`} className="text-[var(--blue)] hover:underline">
                            {t.name}
                          </Link>
                        ) : (
                          <span>{t.name}</span>
                        )}
                      </td>
                      <td className="font-mono-data text-[13px] whitespace-nowrap">{n(t.count)}</td>
                      <td className="text-[13px] text-[var(--ink-soft)] whitespace-nowrap">
                        <span className="inline-block rounded px-2 py-0.5 bg-[var(--paper-sunk)] border border-[var(--line)]">
                          {scopeLabel(t.scopes)}
                        </span>
                      </td>
                    </tr>
                  )}
                </SortableTable>
              </div>
            </section>
          );
        })()}

        <section id="mistakes" aria-labelledby="mistakes-heading" className="night-band rounded-[6px] p-6 sm:p-8">
          <h2 id="mistakes-heading" className="font-serif text-[26px] font-semibold m-0 mb-2">
            Have another record or an explanation? Send it to us.
          </h2>
          <p className="text-[16px] text-[var(--on-night-muted)] m-0 mb-5 max-w-[66ch]">
            First check the documented issues list above. If you have an official county or state record, or local context
            for a number on this site, email{' '}
            <a href={mailtoHref} className="text-white underline">
              {CONTACT_EMAIL}
            </a>
            . Include the place, election year, survey question, and the source or explanation. If you use GitHub, you can
            also suggest an update to the public list directly.
          </p>
          <div className="flex flex-wrap gap-3">
            <a
              href={mailtoHref}
              className="dd-btn dd-btn-dark-outline"
            >
              Email a record or explanation
            </a>
            <a href={ERRATA_EDIT_URL} className="dd-btn dd-btn-dark-outline">
              Suggest an update on GitHub
            </a>
          </div>
        </section>

        <section aria-labelledby="catalog-heading" id="sources">
          <h2 id="catalog-heading" className="font-serif text-[28px] font-semibold m-0 mb-2">
            Where does the data come from?
          </h2>
          <p className="text-[15px] text-[var(--ink-soft)] m-0 mb-4 max-w-[70ch]">
            From {data.datasetCount} tables, all free to download. The data library lists every one, says what it holds and
            what to watch for, and lets you download it.
          </p>
          {data.surveyToCome && (
            <>
              <p className="text-[15px] text-[var(--ink-soft)] m-0 mb-2 max-w-[70ch]">
                <ElectionToCome toCome={data.surveyToCome} link="text-[var(--blue)] underline underline-offset-2" />
              </p>
              <p className="m-0 mb-4 flex flex-wrap gap-x-4">
                {data.surveyToCome.sources.map((s) => (
                  <NewTabLink key={s.href} href={s.href} className="inline-flex items-center min-h-[44px] text-[var(--blue)] underline underline-offset-2">{s.label}</NewTabLink>
                ))}
              </p>
            </>
          )}
          <div className="flex flex-wrap gap-3">
            <Link to="/data" className="dd-btn dd-btn-secondary">
              Open the data library
            </Link>
            {listed.has('transparency-scorecard-state') && (
              <Link to="/data/transparency-scorecard-state" className="dd-btn dd-btn-secondary">
                State reporting scorecard ({n(listed.get('transparency-scorecard-state')!)})
              </Link>
            )}
            {listed.has('transparency-scorecard-jurisdiction') && (
              <Link to="/data/transparency-scorecard-jurisdiction" className="dd-btn dd-btn-secondary">
                Local office scorecard ({n(listed.get('transparency-scorecard-jurisdiction')!)})
              </Link>
            )}
          </div>
          <p className="font-mono-data text-[12px] text-[var(--ink-muted)] mt-4 mb-0 break-all">
            Release {data.activeReleaseId}
          </p>
        </section>

        <section id="api" aria-labelledby="api-heading">
          <h2 id="api-heading" className="font-serif text-[28px] font-semibold m-0 mb-2">Want to use the data in code?</h2>
          <p className="text-[15px] text-[var(--ink-soft)] m-0 mb-4">
            {IS_STATIC
              ? 'Each download holds the same numbers you see on the site. For the full tables, use the data library.'
              : 'These addresses return the same numbers you see on the site. No key is needed.'}
          </p>
          <ul className="dd-card list-none m-0 p-0 divide-y divide-[var(--line)]">
            {apiExamples.map((e) => (
              <li key={e.path} className="p-4">
                <p className="text-[15px] m-0 mb-1">{e.what}</p>
                {IS_STATIC ? (
                  <ApiLink to={e.path} className="text-[15px] text-[var(--blue)] underline">
                    Download it
                  </ApiLink>
                ) : (
                  <a href={e.path} className="font-mono-data text-[13px] text-[var(--blue)] underline break-all">
                    GET {e.path}
                  </a>
                )}
              </li>
            ))}
          </ul>
        </section>

        <div className="grid grid-cols-1 md:grid-cols-2 gap-5">
          <section id="cite" aria-labelledby="cite-heading" className="dd-card p-6">
            <h2 id="cite-heading" className="font-serif text-[24px] font-semibold m-0 mb-2">How do I cite this site?</h2>
            <p className="font-mono-data text-[13px] m-0 p-3 bg-[var(--paper-sunk)] rounded break-words">{citation}</p>
            <p className="text-[14px] text-[var(--ink-soft)] mt-3 mb-0">
              Add the date you visited. The release number tells others which version of the data you used.
            </p>
          </section>
          <section id="about" aria-labelledby="about-heading" className="dd-card p-6">
            <h2 id="about-heading" className="font-serif text-[24px] font-semibold m-0 mb-2">About us</h2>
            <p className="text-[15px] text-[var(--ink-soft)] m-0">
              Who made this site, who it is for, how to use it and how AI helped build it are all on one page.
              Who won plays no part in choosing the findings.
            </p>
            <Link to="/about" className="inline-flex items-center min-h-[44px] text-[15px] font-semibold text-[var(--blue)] underline">
              About this site
            </Link>
          </section>
        </div>
      </div>
    </div>
  );
}

import React, { useId, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { api } from '../api';
import { INCONSISTENT, UNUSUAL } from '../../inconsistent';
import { percent } from '../../percent';
import { countyPath, statePath } from '../../places';
import { countOf, joinWords } from '../../server/narrative';
import {
  ACT2_COPY, buildAct1MailEssay, buildAct2VoterRollEssay, buildDeadlineCells, lateByDistance, lookupZipMailExposure,
  type Act1MailEssayInput, type Act1MailEssayModel, type Act2VoterRollInput, type Act2VoterRollModel,
  type DeadlineDistanceCell, type EricSlopeGroupSummary,
  type NoticeRateState,
} from '../../server/mail-roll-essay';
import { useLatest } from '../use-latest';
import { capital, count, CountyLink, dropBox, ExitNumbers, pct, RaceNumbers } from './EssayNumbers';
import { Quote } from './Inconsistent';
import { NewTabLink, UnknownsBox } from './UiPrimitives';

const question = 'font-serif text-[26px] sm:text-[30px] font-semibold m-0';
const subheading = 'font-serif text-[21px] font-semibold m-0';
const card = 'dd-card p-4 sm:p-5 flex flex-col gap-3 min-w-0';
const detail = 'text-[14px] text-[var(--ink-soft)] m-0';
const lead = 'text-[16px] bg-[var(--paper-sunk)] border-l-4 border-[var(--orange)] rounded-r-[6px] p-4 m-0 max-w-[75ch]';
const aside = 'border-l-2 border-dashed border-[var(--ink-muted)] pl-3 space-y-1 text-[14px]';
const button = (active: boolean) => `dd-btn min-h-[44px] py-2 ${active ? 'dd-btn-primary' : 'dd-btn-secondary'}`;

function RejectionRates({ cells, outcome, heading }: {
  cells: readonly DeadlineDistanceCell[];
  outcome: 'lateCoverage' | 'signatureCoverage';
  heading: string;
}) {
  return (
    <section className={card}>
      <h3 className={subheading}>{heading}</h3>
      <ul className="list-none m-0 p-0 divide-y divide-[var(--line)]">
        {cells.map(cell => {
          const c = cell[outcome];
          return (
            <li key={cell.id} className="py-3 space-y-1">
              <div className="flex justify-between gap-2 text-[15px]">
                <span>{cell.label}</span>
                <strong className="font-mono-data">{c.rate === null ? 'Not reported' : percent(c.rate, 2)}</strong>
              </div>
              {c.amongCounties && (
                <p className={detail}>
                  {count(c.numerator)} out of {count(c.denominator)} returned ballots.
                  {c.matchedCount >= 2 && (c.matchedCount >= 4
                    ? ` In the typical county it was ${percent(c.amongCounties.median, 2)}, and in the middle half of the counties ${percent(c.amongCounties.p25, 2)} to ${percent(c.amongCounties.p75, 2)}.`
                    : ` In the typical county it was ${percent(c.amongCounties.median, 2)}.`)}
                </p>
              )}
              <p className={detail}>
                {count(c.matchedCount)} of {count(c.totalCount)} {c.totalCount === 1 ? 'county' : 'counties'} reported both counts.
                {c.mailBallotShare !== null && ` That covers ${pct(c.mailBallotShare)} of known mail returns.`}
              </p>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

function DeadlineComparison({ model }: { model: Act1MailEssayModel }) {
  const [state, setState] = useState('');
  const counties = model.countiesByName;
  const states = useMemo(() => [...new Set(counties.map(c => c.stateAbbr))].sort(), [counties]);
  const cells = state ? buildDeadlineCells(counties.filter(c => c.stateAbbr === state)).filter(c => c.countyCount) : model.cells;
  // The answer for all states stands at the top.
  const answer = state ? lateByDistance(cells) : null;
  return (
    <section className="space-y-3">
      <label className="flex flex-wrap items-center gap-3 font-semibold">
        Compare counties in the same state
        <select className="min-h-[44px] border border-[var(--ink-muted)] rounded px-3" value={state}
          onChange={e => setState(e.target.value)}>
          <option value="">All states</option>
          {states.map(st => <option key={st}>{st}</option>)}
        </select>
      </label>
      {answer && <p className={lead}>{answer}</p>}
      <p className={detail}>
        A long trip here means more than 50 miles to a mail plant, on average or for at least half of a county’s
        residents. Signature problems have nothing to do with distance, so a gap there would point to other differences
        between the counties.
      </p>
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4" aria-live="polite">
        {cells.length ? <>
          <RejectionRates heading="How often did ballots arrive too late to count?" cells={cells} outcome="lateCoverage" />
          <RejectionRates heading={model.signatureCheckHeading} cells={cells} outcome="signatureCoverage" />
        </> : <p>No deadline data for this state.</p>}
      </div>
    </section>
  );
}

function CountyLookup({ model, initialQuery }: { model: Act1MailEssayModel; initialQuery: string }) {
  const [query, setQuery] = useState(initialQuery);
  const matches = lookupZipMailExposure(model.countiesByName, query);
  return (
    <div className={card}>
      <label className="block space-y-2">
        <span className={subheading}>Find your ZIP code or county</span>
        <input className="block w-full min-h-[44px] border border-[var(--ink-muted)] rounded px-3 text-[16px]"
          type="search" value={query} onChange={e => setQuery(e.target.value)} placeholder="ZIP or county" />
      </label>
      <div role="region" aria-live="polite" aria-label="ZIP exposure results" className="space-y-2">
        {query.trim() && !matches.length && <p>No matching county. Try a county name or a five-digit ZIP code.</p>}
        {matches.length > 5 && <p>Showing 5 of {count(matches.length)} matches. Enter more of the name to narrow the list.</p>}
        {matches.slice(0, 5).map(c => (
          <div key={c.countyFips}>
            <strong><CountyLink row={c} /></strong>
            <p className={detail}>
              {Math.round(c.distanceMiles)} miles to a mail plant on average · {dropBox(c.hasDropboxAccess)} ·{' '}
              {c.deadlineRule === null ? 'Deadline not reported' : c.deadlineRule === 'receipt'
                ? 'Due on or before Election Day' : 'Later arrival allowed with a timely postmark'}
            </p>
            <p className={detail}>Share voting by mail · {pct(c.mailBallotShare)}. Rejected as late · {pct(c.lateRejectionRate, 2)}.</p>
          </div>
        ))}
      </div>
    </div>
  );
}

const circle = 'inline-block size-3 rounded-full border-2 border-[var(--ink)] bg-[var(--surface)]';
const square = 'inline-block size-3 bg-[var(--blue-deep)]';

function NorthCarolina({ model }: { model: Act1MailEssayModel }) {
  const groups = model.cureRows;
  return (
    <section className={card}>
      <p className="eyebrow m-0">North Carolina</p>
      <h3 className={subheading}>Who gets a flagged mail ballot fixed in time?{model.ncElectionYear && ` (${model.ncElectionYear})`}</h3>
      {model.cureAnswer && <p className={lead}>{model.cureAnswer}</p>}
      <p className={detail}>
        Flagged ballots are the ones voters fixed, plus those rejected for a signature, witness or envelope problem. A
        voter whose mail ballot wasn’t fixed
        {' '}<NewTabLink className="text-[var(--blue)] underline underline-offset-2" href="https://www.ncsbe.gov/voting/vote-mail/faq-voting-mail">could still vote in person</NewTabLink>.
      </p>
      <p className={detail}>
        Counties differ a lot in how many flagged ballots get fixed. So we set each group next to white voters in the
        same counties, and use only counties where both groups are large enough to show.
      </p>
      {groups.length > 0 ? <>
        <div className="flex flex-wrap gap-4 items-center text-[14px]">
          <span><i aria-hidden="true" className={circle} /> The group named</span>
          <span><i aria-hidden="true" className={square} /> White voters in the same counties</span>
        </div>
        <ul className="list-none m-0 p-0 divide-y divide-[var(--line)]">
          {groups.map(g => {
            const [own, white] = [g.own.fixed / g.own.flagged, g.white.fixed / g.white.flagged];
            const where = g.counties.length === 1 ? g.counties[0]!.countyName : `the same ${g.counties.length} counties`;
            return (
              <li key={g.voters} className="space-y-1 py-3">
                <div className="flex flex-wrap justify-between gap-2 text-[15px]">
                  <strong>{capital(g.voters)} · {percent(own)}</strong>
                  <span>White voters in {where} · {percent(white)}</span>
                </div>
                <div className="relative mx-1.5 h-4 flex items-center" aria-hidden="true">
                  <span className="w-full h-px bg-[var(--ink-muted)]" />
                  <span className={`absolute -translate-x-1/2 ${square}`} style={{ left: pct(white, 3) }} />
                  <span className={`absolute -translate-x-1/2 ${circle}`} style={{ left: pct(own, 3) }} />
                </div>
                <p className={detail}>
                  {count(g.own.fixed)} of {count(g.own.flagged)} fixed, and {count(g.white.fixed)} of {count(g.white.flagged)} for white voters, in {joinWords(g.counties.map(c => c.countyName))}
                </p>
              </li>
            );
          })}
        </ul>
      </> : <p>No county has two groups large enough to show.</p>}
      {model.suppressedGroupCount > 0 && <p className={detail}><strong>{model.privacyHeading}.</strong></p>}
      <p className={detail}>{model.raceFooter}</p>
      <RaceNumbers groups={groups} />
    </section>
  );
}

function missingRepeatPhrase(
  group: NonNullable<Act1MailEssayModel['nationalNoCureSummary']>['withoutFix'],
  withRejected = false,
): string {
  const counties = `${countOf(group.missingRepeats, 'county', 'counties')}${withRejected ? ' with rejected ballots' : ''}`;
  return group.missingRepeats > 0 && group.missingRepeatReturnedShare !== null
    ? `${counties} (${pct(group.missingRepeatReturnedShare)} of returned ballots)`
    : counties;
}

export interface MailEssayAct1Props {
  readonly input: Act1MailEssayInput;
  readonly initialZipQuery?: string;
}

export function MailEssayAct1({ input, initialZipQuery = '' }: MailEssayAct1Props) {
  const id = useId();
  const [counties, setCounties] = useState(input.counties);
  const [failed, setFailed] = useState(false);
  const latest = useLatest();
  const model = useMemo(() => buildAct1MailEssay({ ...input, counties }), [input, counties]);
  const loadCounties = () => {
    setFailed(false);
    latest(api.getMailCounties(), setCounties, () => setFailed(true));
  };
  const national = model.nationalNoCureSummary;
  const answer = lateByDistance(model.cells);
  const reportYear = input.electionYear ?? national?.year;
  return (
    <div className="space-y-10 min-w-0" data-testid="mail-essay-act1">
      <section aria-labelledby={`${id}-fix`} className="flex flex-col gap-3">
        <h2 id={`${id}-fix`} className={question}>Did it help when voters could fix a problem?</h2>
        <p data-lead-insight="mail-essay-act1" className={lead}>
          {model.leadInsight}{national && <> {national.witnessNotaryCaveat}</>}
        </p>
        {national && <>
          <p className={detail}>
            Without a rule to fix problems, {count(national.withoutFix.matchedCount)} of {count(national.withoutFix.totalCount)} counties
            reported both counts ({count(national.withoutFix.numerator)} rejected out of {count(national.withoutFix.denominator)} returned).
            {' '}With that option, {count(national.withFix.matchedCount)} of {count(national.withFix.totalCount)} reported both
            ({count(national.withFix.numerator)} out of {count(national.withFix.denominator)}).
            {national.smallMailGapNote && <> {national.smallMailGapNote}</>}
          </p>
          {model.showsAdjustedRejectionRates && <p className={detail}>
            The adjusted rates remove only second ballots that offices reported:
            {' '}{count(national.withoutFix.repeats)} in states without a rule to fix problems and {count(national.withFix.repeats)} in states with one.
            {national.withoutFix.missingRepeats + national.withFix.missingRepeats > 0
              ? ` Repeat counts were missing for ${missingRepeatPhrase(national.withoutFix, true)} in states without a rule and ${missingRepeatPhrase(national.withFix)} in states with one.`
              : ' Every county with rejected ballots in both groups reported a repeat count.'}
          </p>}
          {national.uncuredShare !== null && <p className={detail}>
            In {count(national.cureReportingCounties)} counties that reported both counts, voters had
            {' '}{count(national.offeredCures)} chances to fix a ballot problem. {pct(national.uncuredShare)} remained unresolved.
          </p>}
        </>}
      </section>
      <NorthCarolina model={model} />
      <section aria-labelledby={id} className="flex flex-col gap-3">
        <h2 id={id} className={question}>{model.heading}</h2>
        {answer && <p className={lead}>{answer}</p>}
        {model.cells.length > 0 && (
          <details className="group space-y-4" open={initialZipQuery !== ''} onToggle={(e) => e.currentTarget.open && counties.length === 0 && loadCounties()}>
            <summary className="cursor-pointer min-h-[44px] py-3 font-medium text-[var(--blue)]">
              <span className="group-open:hidden">Look up your county and compare distances</span>
              <span className="hidden group-open:inline">Hide counties and distances</span>
            </summary>
            <p className={detail}>We compare 2026 Postal Service routes with {reportYear ? `${reportYear} ` : ''}election reports. Routes may have changed since the election.</p>
            {counties.length > 0 ? <>
              <CountyLookup model={model} initialQuery={initialZipQuery} />
              <DeadlineComparison model={model} />
            </> : failed ? (
              <p role="alert">
                We couldn't load the counties.{' '}
                <button type="button" onClick={loadCounties} className="dd-btn dd-btn-secondary">Try again</button>
              </p>
            ) : <p role="status">Loading the counties...</p>}
          </details>
        )}
      </section>
      <UnknownsBox items={[model.lostVotesUnderstatementNote,
        'These comparisons cannot tell us whether distance, deadlines or local ballot reviews explain the differences.']} />
    </div>
  );
}

/** Reserve space for the remaining labels, even when several rates coincide at the bottom. */
function labelPositions(values: number[]) {
  const result: number[] = [];
  let next = 41;
  values.map((y, i) => ({ y, i })).sort((a, b) => a.y - b.y).forEach(({ y, i }, index) => {
    const position = Math.min(172 - 22 * (values.length - index - 1), Math.max(next, y));
    result[i] = position;
    next = position + 22;
  });
  return result;
}

function shareChangeText(before: number, after: number) {
  const digits = before !== after && pct(before) === pct(after) ? 2 : 1;
  const start = pct(before, digits), end = pct(after, digits);
  if (start === end) return `was ${start} in both years`;
  return `${after > before ? 'rose' : 'fell'} from ${start} in 2020 to ${end} in 2024`;
}

function RateState({ state: s }: { state: NoticeRateState }) {
  const [start, end] = s.without ? [s.without.rate2020, s.without.rate2024].map(rate => (rate * 100).toFixed(2)) : [];
  return (
    <div className={aside}>
      {s.without && (
        <p className="m-0">
          <strong>Without {s.stateName},</strong> that number{' '}
          {start === end ? `was ${start} in both years` : `${s.without.rate2024 > s.without.rate2020 ? 'rose' : 'fell'} from ${start} in 2020 to ${end} in 2024`}.
        </p>
      )}
      {s.aboveRegistered.map(y => (
        <p key={y.year} className="m-0">
          In {y.year}, the {s.stateName} offices counted here reported {count(y.sent)} notices sent and {count(y.registered)} registered voters. <em>{UNUSUAL}.</em>
        </p>
      ))}
      {s.comments.length > 0 && <p className={detail}>Office notes filed in {s.stateName} about this section of the survey:</p>}
      {s.comments.map(c => <Quote key={`${c.year}|${c.questions}|${c.words}`} comment={c} year={c.year} stateName={s.stateName} />)}
    </div>
  );
}

function UnansweredNotices({ group: g }: { group: EricSlopeGroupSummary }) {
  if (!g.unreturnedStateCount) return <p className={detail}>No states in this group reported comparable unanswered counts in both years.</p>;
  const check = g.unreturnedSensitivity;
  return <>
    <p className={detail}>
      Unanswered notices ({g.unreturnedStateCount} of {g.stateCount} {g.stateCount === 1 ? 'state' : 'states'}) ·{' '}
      {pct(g.unreturnedShare2020)} ({count(g.pairedUnreturned2020)} of {count(g.pairedSent2020)}) in 2020 and{' '}
      {pct(g.unreturnedShare2024)} ({count(g.pairedUnreturned2024)} of {count(g.pairedSent2024)}) in 2024.
    </p>
    {check && <div className={aside}>
      {check.drivers.length < 3 ? check.drivers.map(d => (
        <p key={d.stateAbbr} className="m-0">
          <strong>Without {d.stateName},</strong> the unanswered share {shareChangeText(d.withoutShare2020, d.withoutShare2024)}.
        </p>
      )) : (
        <p className="m-0">
          <strong>This change hangs on single states.</strong> Leaving out any one of these reverses it or cuts it by more than half:
          {' '}{check.drivers.map(d => d.stateName).join(', ')}.
        </p>
      )}
      <details className="group">
        <summary className="cursor-pointer min-h-[44px] py-3 font-medium text-[var(--blue)]">
          <span className="group-open:hidden">Show the numbers by state</span>
          <span className="hidden group-open:inline">Hide the numbers by state</span>
          <span className="sr-only"> for {g.label}</span>
        </summary>
        <p className={detail}>
          We left out one state at a time in both years. We show when that reverses the change or reduces it by more than half.
        </p>
        {check.drivers.map(d => d.unansweredShare2024 !== null && (
          <p key={d.stateAbbr} className={detail}>
            In 2024, {d.stateName} accounted for {pct(d.sentShare2024)} of notices sent and {pct(d.unansweredShare2024)} of unanswered notices in this comparison.
          </p>
        ))}
        <p className="mt-3 mb-0 font-medium">Unanswered notices out of notices sent by offices that reported both counts</p>
        <dl className="m-0 divide-y divide-[var(--line)]">
          {check.states.map(s => (
            <div key={s.stateAbbr} className="grid gap-x-3 py-2 lg:grid-cols-[1fr_2fr_2fr]">
              <dt className="font-semibold">{s.stateName}</dt>
              <dd>2020 · {count(s.before.unanswered)} of {count(s.before.sent)} ({pct(s.before.unanswered / s.before.sent)})</dd>
              <dd>2024 · {count(s.after.unanswered)} of {count(s.after.sent)} ({pct(s.after.unanswered / s.after.sent)})</dd>
            </div>
          ))}
        </dl>
        <div className="flex flex-wrap gap-x-4">
          <Link className="inline-flex items-center min-h-[44px] text-[var(--blue)] underline" to="/data/timeseries">See the original office reports</Link>
          <Link className="inline-flex items-center min-h-[44px] text-[var(--blue)] underline" to="/how-we-know#errata">See which counts we leave out</Link>
        </div>
      </details>
    </div>}
  </>;
}

/** The part of 2024's rate that the 2020 survey asked about too. */
function ForOldReasons({ rate }: { rate: number | null }) {
  return rate === null ? null : <> At least {(rate * 100).toFixed(2)} of those in 2024 went to voters who may have moved or hadn’t voted.</>;
}

function AddressChecks({ model }: { model: Act2VoterRollModel }) {
  const pairs = model.slopeGroups.flatMap(group => group.noticeRate2020 === null || group.noticeRate2024 === null
    ? [] : [{ group, start: group.noticeRate2020, end: group.noticeRate2024 }]);
  const max = Math.max(0.01, ...pairs.flatMap(p => [p.start, p.end]));
  const y = (v: number) => 166 - v / max * 124;
  const left = labelPositions(pairs.map(p => y(p.start)));
  const right = labelPositions(pairs.map(p => y(p.end)));
  return (
    <section className={card}>
      <h3 className={subheading}>How many address checks did offices send per 100 registered voters?</h3>
      <p className={detail}>
        The Electronic Registration Information Center (ERIC) helps states compare voter lists.
        Each comparison uses the same states in both elections. We call a notice unanswered when nobody replied or the
        post office sent it back. We count both together because some offices don’t report them separately.
        For that share, we leave out offices whose reports don’t show how many notices went unanswered, so it covers fewer states.
      </p>
      {pairs.length > 0 && (
        <div className="hidden md:block max-w-[680px] mx-auto">
          <svg viewBox="0 0 680 190" className="w-full" fontSize="16" fill="var(--ink)" role="img"
            aria-label="2020 to 2024 address-check notice rates by ERIC membership group">
            {[106, 332].map((x, i) => (
              <g key={x}>
                <text x={x} y={21} textAnchor="middle">{i === 0 ? '2020' : '2024'}</text>
                <line x1={x} x2={x} y1={32} y2={176} stroke="var(--ink-muted)" />
              </g>
            ))}
            {pairs.map(({ group, start, end }, i) => {
              const ink = group.group === 'eric_exit' ? 'var(--blue-deep)' : 'var(--ink-muted)';
              return (
                <g key={group.group}>
                  <line x1={106} x2={332} y1={y(start)} y2={y(end)} stroke={ink}
                    strokeWidth={group.group === 'eric_exit' ? 4 : 2}
                    strokeDasharray={group.group === 'never_eric' ? '6 4' : undefined} />
                  <circle cx={106} cy={y(start)} r={4} fill={ink} />
                  <circle cx={332} cy={y(end)} r={4} fill={ink} />
                  <text x={94} y={left[i]} dy="0.33em" textAnchor="end">{(start * 100).toFixed(2)}</text>
                  <text x={345} y={right[i]} dy="0.33em">{(end * 100).toFixed(2)} · {group.label}</text>
                </g>
              );
            })}
          </svg>
        </div>
      )}
      <ul className="list-none p-0 m-0 divide-y divide-[var(--line)]">
        {model.slopeGroups.map(g => (
          <li key={g.group} className="py-3 space-y-1">
            <strong>{g.label} ({g.stateCount})</strong>
            {g.noticeRate2020 !== null && g.noticeRate2024 !== null ? <>
              <p className={detail}>
                Sent per 100 voters · {(g.noticeRate2020 * 100).toFixed(2)} in 2020 and {(g.noticeRate2024 * 100).toFixed(2)} in 2024.
                <ForOldReasons rate={g.likeForLikeRate2024} />
              </p>
              {g.rateStates.map(s => <RateState key={s.stateAbbr} state={s} />)}
              <UnansweredNotices group={g} />
            </> : <p className={detail}>No comparable reports.</p>}
          </li>
        ))}
      </ul>
    </section>
  );
}

function ExitStates({ model }: { model: Act2VoterRollModel }) {
  const rows = model.exitStateSparklines;
  const max = Math.max(0.01, ...rows.flatMap(r => [r.noticeRate2020, r.noticeRate2024]));
  const y = (v: number) => 31 - v / max * 26;
  return (
    <section className={card}>
      <h3 className={subheading}>What changed in each state that left ERIC?</h3>
      <p className={detail}>
        The lines show notices per 100 registered voters. For changes in the number taken off the voter list
        after moving, we compare only counties reporting that count in both years.
      </p>
      <ul className="list-none p-0 m-0 divide-y divide-[var(--line)]">
        {rows.map(r => (
          <li key={r.stateAbbr} className="py-3">
            <div className="flex flex-wrap justify-between items-center gap-2">
              <Link to={statePath(r.stateAbbr)} className="font-semibold text-[var(--blue)] underline underline-offset-2">{r.stateName}</Link>
              <svg width="84" height="36" viewBox="0 0 84 36" aria-hidden="true">
                <line x1="5" x2="79" y1={y(r.noticeRate2020)} y2={y(r.noticeRate2024)} stroke="var(--ink-muted)" strokeWidth={2} />
                <circle cx={5} cy={y(r.noticeRate2020)} r={4} fill="var(--ink)" />
                <circle cx={79} cy={y(r.noticeRate2024)} r={4} fill="var(--blue-deep)" />
              </svg>
            </div>
            <p className={detail}>
              {(r.noticeRate2020 * 100).toFixed(2)} in 2020 and {(r.noticeRate2024 * 100).toFixed(2)} in 2024.
              <ForOldReasons rate={r.likeForLikeRate2024} />
            </p>
            <p className={detail}>
              Taken off after moving · {r.movedRemovalChangePct === null ? 'No comparable percentage'
                : `${r.movedRemovalChangePct > 0 ? '+' : ''}${r.movedRemovalChangePct.toFixed(1)}%`}.
              {' '}{r.movedTotalCountyCount > 0 ? `${r.movedMatchedCountyCount} of ${r.movedTotalCountyCount} counties reported both years.`
                : 'County coverage unavailable.'}
            </p>
          </li>
        ))}
      </ul>
      <ExitNumbers rows={rows} />
    </section>
  );
}

export interface EricEssayAct2Props {
  readonly input: Act2VoterRollInput;
}

export function EricEssayAct2({ input }: EricEssayAct2Props) {
  const id = useId();
  const [hideOhio, setHideOhio] = useState(input.hideOhio ?? false);
  const model = useMemo(() => buildAct2VoterRollEssay({ ...input, hideOhio }), [input, hideOhio]);
  return (
    <section aria-labelledby={id} className="space-y-6 min-w-0" data-testid="voter-roll-essay-act2">
      <header className="space-y-3">
        <p className="eyebrow m-0">Voter lists</p>
        <h2 id={id} className="font-serif text-[26px] sm:text-[30px] font-semibold m-0">{model.heading}</h2>
        <p data-lead-insight="voter-roll-essay-act2" className={lead} aria-live="polite" aria-atomic="true">{model.leadInsight}</p>
        {model.excludedExitStates.length > 0 && (
          <p className={detail}>We lack comparable notice counts for both years in {joinWords(model.excludedExitStates)}.</p>
        )}
      </header>
      {input.rows.some(r => r.stateAbbr === 'OH') && (
        <div className="flex flex-wrap items-center gap-3">
          <button type="button" role="switch" aria-checked={hideOhio} aria-live="polite" aria-label={model.toggleLabel}
            onClick={() => setHideOhio(!hideOhio)} className={button(hideOhio)}>
            {model.toggleLabel} <span aria-hidden="true">· {hideOhio ? 'On' : 'Off'}</span>
          </button>
        </div>
      )}
      <aside aria-label="The survey’s question changed" className={aside}>
        <p className="m-0 max-w-[75ch]"><strong>{ACT2_COPY.questionChanged.heading}</strong> {ACT2_COPY.questionChanged.text}</p>
        {model.roseLikeForLike > 0 && (
          <p className="m-0 max-w-[75ch]">
            Counting only those two reasons in 2024, the number still rose in at least {model.roseLikeForLike} of the{' '}
            {model.exitStateSparklines.length} states shown that left ERIC.
          </p>
        )}
        <p className="m-0 flex flex-wrap gap-x-4">
          {ACT2_COPY.questionChanged.sources.map(s => (
            <NewTabLink key={s.href} href={s.href} className="inline-flex items-center min-h-[44px] text-[var(--blue)] underline">{s.label}</NewTabLink>
          ))}
        </p>
      </aside>
      {model.anomalies.length > 0 && (
        <aside aria-label="Inconsistent filing notice"
          className="bg-[var(--orange-soft)] border-l-4 border-[var(--orange)] rounded-r-[6px] p-4 space-y-3">
          <strong className="inline-block rounded border border-[var(--orange-deep)] px-2 py-1 text-[var(--orange-deep)]">{INCONSISTENT}</strong>
          <p className={detail}>
            {model.anomalies.length === 1 ? 'One report lists' : `${model.anomalies.length} reports list`} more unanswered notices than the office sent.
            {' '}We leave both counts out of the unanswered share.
          </p>
          <details className="group">
            <summary className="cursor-pointer min-h-[44px] py-3 font-medium text-[var(--blue)]">
              <span className="group-open:hidden">See which</span>
              <span className="hidden group-open:inline">Hide the list</span>
            </summary>
            <ul className="list-none m-0 p-0 space-y-3">
              {model.anomalies.map(a => (
                <li className={detail} key={`${a.stateAbbr}-${a.countyFips}-${a.year}`}>
                  {a.plainExplanation}{' '}
                  {/^\d{5}$/.test(a.countyFips) && <Link className="text-[var(--blue)] underline underline-offset-2" to={countyPath(a.stateAbbr, a.countyFips)}>See {a.countyName}, {a.stateAbbr}</Link>}
                </li>
              ))}
            </ul>
          </details>
          <Link className="inline-flex items-center min-h-[44px] text-[var(--blue)] underline underline-offset-2" to="/how-we-know#errata">Read how we handle inconsistent filings</Link>
        </aside>
      )}
      <AddressChecks model={model} />
      <ExitStates model={model} />
      <UnknownsBox items={[ACT2_COPY.competingExplanation, model.federalTwoCycleNote]} />
    </section>
  );
}

export interface MailVoterRollEssayProps {
  readonly act1: Act1MailEssayInput;
  readonly act2: Act2VoterRollInput;
}

export function MailVoterRollEssay({ act1, act2 }: MailVoterRollEssayProps) {
  return (
    <div className="space-y-12 min-w-0">
      <MailEssayAct1 input={act1} />
      <hr className="border-0 border-t border-[var(--line)]" />
      <EricEssayAct2 input={act2} />
    </div>
  );
}

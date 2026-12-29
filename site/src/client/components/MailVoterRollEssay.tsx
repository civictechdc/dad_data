import React, { useId, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { INCONSISTENT, UNUSUAL } from '../../inconsistent';
import { countyPath, statePath } from '../../places';
import {
  ACT1_COPY, ACT2_COPY, buildAct1MailEssay, buildAct2VoterRollEssay, buildDeadlineCells, lateByDistance, lookupZipMailExposure,
  type Act1MailEssayInput, type Act1MailEssayModel, type Act2VoterRollInput, type Act2VoterRollModel,
  type CureAdjustmentMode, type DeadlineDistanceCell, type EricSlopeGroupSummary, type MailExposureMode,
} from '../../server/mail-roll-essay';
import { count, CountyLink, CountyNumbers, dropBox, ExitNumbers, pct, RaceNumbers } from './EssayNumbers';
import { UnknownsBox } from './UiPrimitives';

const subheading = 'font-serif text-[21px] font-semibold m-0';
const card = 'dd-card p-4 sm:p-5 space-y-3 min-w-0';
const detail = 'text-[14px] text-[var(--ink-soft)] m-0';
const lead = 'text-[16px] bg-[var(--paper-sunk)] border-l-4 border-[var(--orange)] rounded-r-[6px] p-4 m-0 max-w-[75ch]';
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
                <strong className="font-mono-data">{pct(c.rate, 2)}</strong>
              </div>
              {c.wilsonCI && (
                <p className={detail}>
                  {count(c.numerator)} out of {count(c.denominator)} returned ballots.
                  {' '}95% margin (Wilson) {pct(c.wilsonCI.low, 2)} to {pct(c.wilsonCI.high, 2)}.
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
  const counties = model.allCountiesRanked;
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
  const matches = lookupZipMailExposure(model.allCountiesRanked, query);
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

function CountyRanking({ model, change }: { model: Act1MailEssayModel; change: (mode: MailExposureMode) => void }) {
  const rows = model.top15Lollipop;
  const caption = `Top ${rows.length} counties by ${model.exposureModeHeadingLabel}`;
  return (
    <section className={card}>
      <h3 className={subheading}>{rows.length ? caption : 'Which counties have the longest mail routes?'}</h3>
      <div className="flex flex-wrap gap-2" role="group" aria-label="Mail exposure weighting">
        {(['mail_weighted', 'raw_route'] as const).map(mode => (
          <button type="button" key={mode} aria-pressed={mode === model.exposureMode}
            className={button(mode === model.exposureMode)} onClick={() => change(mode)}>{ACT1_COPY.exposureModes[mode]}</button>
        ))}
      </div>
      <p className={detail}>
        {model.exposureMode === 'raw_route'
          ? 'The score is the share of residents who live over 50 miles from a mail plant.'
          : 'We multiply the share of residents over 50 miles from a mail plant by the share voting by mail.'}
        {' '}The score ranks counties. It cannot predict whether a ballot will arrive late.
      </p>
      {!rows.length ? <p>No counties reported all the numbers for this ranking.</p> : <>
        <ol className="list-none p-0 m-0 divide-y divide-[var(--line)]">
          {rows.map(r => (
            <li key={r.countyFips} className="grid sm:grid-cols-2 gap-2 py-2 items-center">
              <div className="flex justify-between gap-2 text-[15px]">
                <CountyLink row={r} /><span className="font-mono-data">{pct(r.exposureScore, 2)}</span>
              </div>
              <div className="relative h-3 mx-1.5" aria-hidden="true">
                <span className="absolute top-1/2 h-0.5 bg-[var(--ink-muted)]" style={{ width: pct(r.exposureScore, 3) }} />
                <span className="absolute -translate-x-1/2 size-3 rounded-full bg-[var(--blue-deep)]"
                  style={{ left: pct(r.exposureScore, 3) }} />
              </div>
            </li>
          ))}
        </ol>
        <CountyNumbers caption={caption} rows={rows} />
      </>}
    </section>
  );
}

const circle = 'inline-block size-3 rounded-full border-2 border-[var(--ink)] bg-[var(--surface)]';
const square = 'inline-block size-3 bg-[var(--blue-deep)]';

function NorthCarolina({ model, change }: { model: Act1MailEssayModel; change: (mode: CureAdjustmentMode) => void }) {
  const rows = model.cureDumbbellRows;
  const adjusted = rows.some(r => r.hasControlledRate);
  return (
    <section className={card}>
      <p className="eyebrow m-0">North Carolina</p>
      <h3 className={subheading}>Who gets a flagged mail ballot fixed in time?{model.ncElectionYear && ` (${model.ncElectionYear})`}</h3>
      <p className={detail}>
        We count ballots voters fixed plus ballots rejected for a signature, witness or envelope problem as flagged.
        The share fixed is the number voters fixed divided by all those flagged ballots.
      </p>
      <p className={detail}>
        <strong>Unsuppressed counties only.</strong> We hide small groups to protect voters.
        Different counties contribute to each row, so these rates may differ from statewide rates.
      </p>
      {adjusted && (
        <div className="flex flex-wrap gap-2" role="group" aria-label="Choose how to compare ballot fixes">
          {(['unadjusted', 'controlled'] as const).map(mode => (
            <button key={mode} type="button" aria-pressed={mode === model.adjustmentMode}
              className={button(mode === model.adjustmentMode)} onClick={() => change(mode)}>{ACT1_COPY.adjustmentModes[mode]}</button>
          ))}
        </div>
      )}
      {rows.length > 0 ? <>
        <div className="flex flex-wrap gap-4 items-center text-[14px]">
          <span><i aria-hidden="true" className={circle} /> Reported share fixed</span>
          {adjusted && <span><i aria-hidden="true" className={square} /> Adjusted for county and first-time mail voting</span>}
        </div>
        <ul className="list-none m-0 p-0 divide-y divide-[var(--line)]">
          {rows.map(r => (
            <li key={r.race} className="space-y-1 py-3">
              <div className="flex flex-wrap justify-between gap-2 text-[15px]">
                <strong>{r.groupLabel} · {pct(model.adjustmentMode === 'controlled' && adjusted ? r.controlledCureRate : r.unadjustedCureRate)}</strong>
                <span>{r.unsuppressedCountyCount} {r.unsuppressedCountyCount === 1 ? 'county' : 'counties'} shown</span>
              </div>
              <div className="relative mx-1.5 h-4 flex items-center" aria-hidden="true">
                <span className="w-full h-px bg-[var(--ink-muted)]" />
                {r.controlledCureRate !== null && <span className="absolute h-0.5 bg-[var(--ink-muted)]" style={{
                  left: pct(Math.min(r.unadjustedCureRate, r.controlledCureRate), 3),
                  width: pct(Math.abs(r.unadjustedCureRate - r.controlledCureRate), 3),
                }} />}
                <span className={`absolute -translate-x-1/2 ${circle}`} style={{ left: pct(r.unadjustedCureRate, 3) }} />
                {r.controlledCureRate !== null && (
                  <span className={`absolute -translate-x-1/2 ${square}`} style={{ left: pct(r.controlledCureRate, 3) }} />
                )}
              </div>
              <p className={detail}>
                {count(r.curedCount)} of {count(r.flaggedCount)} fixed
                {adjusted && ` · Reported ${pct(r.unadjustedCureRate)} · Adjusted ${pct(r.controlledCureRate)}`}
              </p>
            </li>
          ))}
        </ul>
      </> : <p>No groups with publishable counts of flagged ballots.</p>}
      {model.suppressedGroupCount > 0 && <p className={detail}><strong>{model.privacyHeading}.</strong></p>}
      <p className={detail}>{model.raceFooter}</p>
      <RaceNumbers rows={rows} adjusted={adjusted} />
    </section>
  );
}

export interface MailEssayAct1Props {
  readonly input: Act1MailEssayInput;
  readonly initialZipQuery?: string;
}

export function MailEssayAct1({ input, initialZipQuery = '' }: MailEssayAct1Props) {
  const id = useId();
  const [exposureMode, setExposure] = useState<MailExposureMode>(input.exposureMode ?? 'mail_weighted');
  const [adjustmentMode, setAdjustment] = useState<CureAdjustmentMode>(input.adjustmentMode ?? 'unadjusted');
  const model = useMemo(() => buildAct1MailEssay({ ...input, exposureMode, adjustmentMode }),
    [input, exposureMode, adjustmentMode]);
  const national = model.nationalNoCureSummary;
  const answer = lateByDistance(model.cells);
  return (
    <section aria-labelledby={id} className="space-y-6 min-w-0" data-testid="mail-essay-act1">
      <header className="space-y-3">
        <p className="eyebrow m-0">Mail delivery and ballot problems</p>
        <h2 id={id} className="font-serif text-[26px] sm:text-[30px] font-semibold m-0">{model.heading}</h2>
        {answer && <p className={lead}>{answer}</p>}
      </header>
      {input.counties.length > 0 && (() => {
        const reportYear = input.electionYear ?? national?.year;
        return <>
          <p className={detail}>We compare 2026 Postal Service routes with {reportYear ? `${reportYear} ` : ''}election reports. Routes may have changed since the election.</p>
          <CountyLookup model={model} initialQuery={initialZipQuery} />
          <DeadlineComparison model={model} />
          <CountyRanking model={model} change={setExposure} />
        </>;
      })()}
      <section aria-labelledby={`${id}-fix`} className="space-y-3">
        <h3 id={`${id}-fix`} className={subheading}>Did it help when voters could fix a problem?</h3>
        <p data-lead-insight="mail-essay-act1" className={lead}>
          {model.leadInsight}{national && <> {national.witnessNotaryCaveat}</>}
        </p>
        {national && <>
          <p className={detail}>
            Without a rule to fix problems, {count(national.withoutFix.matchedCount)} of {count(national.withoutFix.totalCount)} counties
            reported both counts ({count(national.withoutFix.numerator)} rejected out of {count(national.withoutFix.denominator)} returned).
            {' '}With that option, {count(national.withFix.matchedCount)} of {count(national.withFix.totalCount)} reported both
            ({count(national.withFix.numerator)} out of {count(national.withFix.denominator)}).
          </p>
          {national.uncuredShare !== null && <p className={detail}>
            In {count(national.cureReportingCounties)} counties that reported both counts, voters had
            {' '}{count(national.offeredCures)} chances to fix a ballot problem. {pct(national.uncuredShare)} remained unresolved.
          </p>}
        </>}
      </section>
      <NorthCarolina model={model} change={setAdjustment} />
      <UnknownsBox items={[model.lostVotesUnderstatementNote,
        'These comparisons cannot tell us whether distance, deadlines or local ballot reviews explain the differences.']} />
    </section>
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

function UnansweredNotices({ group: g }: { group: EricSlopeGroupSummary }) {
  if (!g.unreturnedStateCount) return <p className={detail}>No states in this group reported comparable unanswered counts in both years.</p>;
  const check = g.unreturnedSensitivity;
  return <>
    <p className={detail}>
      Unanswered notices ({g.unreturnedStateCount} of {g.stateCount} {g.stateCount === 1 ? 'state' : 'states'}) ·{' '}
      {pct(g.unreturnedShare2020)} ({count(g.pairedUnreturned2020)} of {count(g.pairedSent2020)}) in 2020 and{' '}
      {pct(g.unreturnedShare2024)} ({count(g.pairedUnreturned2024)} of {count(g.pairedSent2024)}) in 2024.
    </p>
    {check && <div className="border-l-2 border-dashed border-[var(--ink-muted)] pl-3 space-y-1 text-[14px]">
      {check.drivers.map(d => (
        <p className="m-0" key={d.stateAbbr}>
          <strong>Without {d.stateName},</strong> the unanswered share {shareChangeText(d.withoutShare2020, d.withoutShare2024)}.
          {d.totalSent2024 > d.registeredVoters2024 && <>
            {' '}The {d.stateName} offices included in the 2024 address-check rate reported {count(d.totalSent2024)} notices sent and {count(d.registeredVoters2024)} registered voters.
            {' '}<em>{UNUSUAL}.</em>
          </>}
        </p>
      ))}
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
        Each comparison uses the same states in both elections. Fewer states may have reports on unanswered notices.
        For that share, we use only offices that reported how many notices they sent and how many went unanswered that year.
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
              <p className={detail}>Sent per 100 voters · {(g.noticeRate2020 * 100).toFixed(2)} in 2020 and {(g.noticeRate2024 * 100).toFixed(2)} in 2024.</p>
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
              <Link to={statePath(r.stateAbbr)} className="font-semibold">{r.stateName}</Link>
              <svg width="84" height="36" viewBox="0 0 84 36" aria-hidden="true">
                <line x1="5" x2="79" y1={y(r.noticeRate2020)} y2={y(r.noticeRate2024)} stroke="var(--ink-muted)" strokeWidth={2} />
                <circle cx={5} cy={y(r.noticeRate2020)} r={4} fill="var(--ink)" />
                <circle cx={79} cy={y(r.noticeRate2024)} r={4} fill="var(--blue-deep)" />
              </svg>
            </div>
            <p className={detail}>{(r.noticeRate2020 * 100).toFixed(2)} in 2020 and {(r.noticeRate2024 * 100).toFixed(2)} in 2024.</p>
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
          <p className={detail}>We lack comparable notice counts for both years in {model.excludedExitStates.join(', ')}.</p>
        )}
      </header>
      {input.rows.some(r => r.stateAbbr === 'OH') && (
        <div className="flex flex-wrap items-center gap-3">
          <button type="button" role="switch" aria-checked={hideOhio} aria-live="polite" aria-label={model.toggleLabel}
            onClick={() => setHideOhio(!hideOhio)} className={button(hideOhio)}>
            {model.toggleLabel} <span aria-hidden="true">· {hideOhio ? 'On' : 'Off'}</span>
          </button>
          {model.replicatesWithoutOhio && <span className={detail}>The rate rose in every other state shown that left ERIC.</span>}
        </div>
      )}
      {model.anomalies.length > 0 && (
        <aside aria-label="Inconsistent filing notice"
          className="bg-[var(--orange-soft)] border-l-4 border-[var(--orange)] rounded-r-[6px] p-4 space-y-3">
          <strong className="inline-block rounded border border-[var(--orange-deep)] px-2 py-1 text-[var(--orange-deep)]">{INCONSISTENT}</strong>
          {model.anomalies.map(a => (
            <p className={detail} key={`${a.stateAbbr}-${a.countyFips}-${a.year}`}>
              {a.plainExplanation}{' '}
              {/^\d{5}$/.test(a.countyFips) && <Link to={countyPath(a.stateAbbr, a.countyFips)}>See {a.countyName}, {a.stateAbbr}</Link>}
            </p>
          ))}
          <Link to="/how-we-know#errata">Read how we handle inconsistent filings</Link>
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

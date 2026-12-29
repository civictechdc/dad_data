/**
 * Sections on the mail voting and voter rolls topics: late ballots by distance, fixed ballots in North Carolina,
 * and address-check notices in states that left ERIC. The sentences come from src/server/mail-roll-essay.
 */
import React, { useId, useMemo, useState } from 'react';
import {
  ACT1_COPY,
  ACT2_COPY,
  buildAct1MailEssay,
  buildAct2VoterRollEssay,
  lookupZipMailExposure,
  type Act1MailEssayInput,
  type Act2VoterRollInput,
  type CureAdjustmentMode,
} from '../../server/mail-roll-essay';

const fmtPct = (v: number | null, digits = 1): string =>
  v === null || !Number.isFinite(v) ? 'No number' : `${(v * 100).toFixed(digits)}%`;

/** Separates SVG right-side slope labels vertically by at least `minGap` px to prevent overlap. */
function deOverlapLabelY(rawYs: readonly number[], minGap = 20, minY = 26, maxY = 172): number[] {
  const indexed = rawYs.map((y, idx) => ({ y, idx })).sort((a, b) => a.y - b.y || a.idx - b.idx);
  const placed = new Array<number>(rawYs.length);
  let cursor = minY;
  for (const item of indexed) {
    const y = Math.min(maxY, Math.max(item.y, cursor));
    placed[item.idx] = y;
    cursor = y + minGap;
  }
  return placed;
}

export interface MailEssayAct1Props {
  readonly input: Act1MailEssayInput;
  readonly initialZipQuery?: string;
}

export function MailEssayAct1({ input, initialZipQuery = '' }: MailEssayAct1Props) {
  const uid = useId();
  const headingId = `${uid}-act1-heading`;
  const zipInputId = `${uid}-zip-input`;

  const [adjustmentMode, setAdjustmentMode] = useState<CureAdjustmentMode>(
    input.adjustmentMode ?? 'unadjusted',
  );
  const [zipQuery, setZipQuery] = useState(initialZipQuery);

  const model = useMemo(
    () => buildAct1MailEssay({ ...input, adjustmentMode }),
    [input, adjustmentMode],
  );

  const zipMatches = useMemo(
    () => lookupZipMailExposure(model.allCountiesRanked, zipQuery).slice(0, 5),
    [model.allCountiesRanked, zipQuery],
  );

  return (
    <section
      aria-labelledby={headingId}
      className="space-y-6 min-w-0"
      data-testid="mail-essay-act1"
    >
      <header className="space-y-2">
        <p className="eyebrow m-0">Postal Service plants and the federal survey{input.year ? `, ${input.year}` : ''}</p>
        <h2 id={headingId} className="font-serif text-[26px] sm:text-[30px] font-semibold m-0">
          {model.heading}
        </h2>
        {model.leadInsight && (
          <p
            data-lead-insight="mail-essay-act1"
            className="text-[16px] text-[var(--ink)] bg-[var(--paper-sunk)] border-l-4 border-[var(--orange)] rounded-r-[6px] p-4 m-0 max-w-[75ch]"
          >
            {model.leadInsight}
          </p>
        )}
      </header>

      {/* 390px-friendly ZIP Checker Card */}
      <div className="dd-card p-4 sm:p-5 space-y-3 min-w-0">
        <h3 className="font-serif text-[20px] font-semibold m-0">How far is your county from a mail hub?</h3>
        <div className="flex flex-wrap sm:flex-nowrap gap-2">
          <label htmlFor={zipInputId} className="sr-only">
            ZIP code or county name
          </label>
          <input
            id={zipInputId}
            type="search"
            value={zipQuery}
            onChange={(e) => setZipQuery(e.target.value)}
            placeholder="Enter a 5-digit ZIP or county"
            className="dd-input flex-1 min-w-0 w-full"
          />
        </div>
        {zipQuery.trim().length > 0 && (
          <div className="space-y-2" role="region" aria-live="polite" aria-label="ZIP exposure results">
            {zipMatches.length === 0 ? (
              <p className="text-[14px] text-[var(--ink-muted)] m-0">
                We found no county for “{zipQuery.trim()}”.
              </p>
            ) : (
              zipMatches.map((c) => (
                <div
                  key={c.countyFips}
                  className="p-3 rounded bg-[var(--paper)] border border-[var(--line)] flex flex-wrap justify-between gap-2 text-[14px]"
                >
                  <div className="min-w-0">
                    <div className="font-semibold text-[var(--ink)]">
                      {c.countyName}, {c.stateAbbr}
                    </div>
                    <div className="text-[var(--ink-soft)]">
                      {Math.round(c.distanceMiles)} mi to mail hub ·{' '}
                      {c.deadlineRule === 'receipt' ? 'Ballots must arrive by Election Day' : 'A postmark by Election Day is enough'} ·{' '}
                      {fmtPct(c.mailBallotShare, 0)} of ballots came by mail ·{' '}
                      {c.hasDropboxAccess ? 'Drop boxes available' : 'No drop-box access listed'}
                    </div>
                  </div>
                  <div className="font-mono-data text-[13px] text-[var(--ink)] shrink-0">
                    {c.lateRejectionRate === null ? 'No number of late ballots' : `${fmtPct(c.lateRejectionRate, 2)} rejected as late`}
                  </div>
                </div>
              ))
            )}
          </div>
        )}
      </div>

      {/* Deadline x Distance + Signature Control Check */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 min-w-0">
        <div className="dd-card p-4 sm:p-5 space-y-3 min-w-0">
          <h3 className="font-serif text-[20px] font-semibold m-0">Ballots rejected as late, by distance and deadline</h3>
          <ul className="list-none m-0 p-0 divide-y divide-[var(--line)]">
            {model.cells.map((cell) => (
              <li key={cell.id} className="py-2.5 flex items-baseline justify-between gap-3">
                <span className="text-[14px] text-[var(--ink-soft)]">{cell.label}</span>
                <span className="font-mono-data text-[14px] font-semibold text-[var(--ink)] shrink-0">
                  {fmtPct(cell.weightedLateRejectionRate, 2)}
                </span>
              </li>
            ))}
          </ul>
        </div>

        <div className="dd-card p-4 sm:p-5 space-y-3 min-w-0">
          <h3 className="font-serif text-[20px] font-semibold m-0">{model.signatureCheckHeading}</h3>
          <p className="text-[14px] text-[var(--ink-soft)] m-0">
            {ACT1_COPY.signatureCheckNote}
          </p>
          <ul className="list-none m-0 p-0 divide-y divide-[var(--line)]">
            {model.cells.map((cell) => (
              <li key={`${cell.id}-sig`} className="py-2.5 flex items-baseline justify-between gap-3">
                <span className="text-[14px] text-[var(--ink-soft)]">{cell.label}</span>
                <span className="font-mono-data text-[14px] font-semibold text-[var(--blue-deep)] shrink-0">
                  {fmtPct(cell.weightedSignatureMismatchRate, 2)}
                </span>
              </li>
            ))}
          </ul>
        </div>
      </div>

      {model.fixRuleNote && (
        <div className="dd-card p-4 sm:p-5 space-y-2 min-w-0">
          <h3 className="font-serif text-[20px] font-semibold m-0">Were fewer rejected where voters can fix a problem?</h3>
          <p className="text-[15px] text-[var(--ink-soft)] m-0 max-w-[75ch]">{model.fixRuleNote}</p>
        </div>
      )}

      {/* NC Self-Reported Cure-Gap Dumbbell */}
      {(() => {
        const hasAnyControlled = model.cureDumbbellRows.some((r) => r.hasControlledRate);
        const yearSuffix = model.ncElectionYear ? ` (${model.ncElectionYear})` : '';
        return (
          <div className="dd-card p-4 sm:p-5 space-y-4 min-w-0">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div>
                <h3 className="font-serif text-[20px] font-semibold m-0">
                  Who got a problem with their mail ballot fixed?{yearSuffix}
                </h3>
                <p className="text-[14px] text-[var(--ink-soft)] m-0 mt-1">
                  Of the ballots marked with a problem in North Carolina, the share that was fixed.
                  {hasAnyControlled ? '' : ' These are plain counts. They don’t take into account where people live or whether they had voted by mail before.'}
                </p>
              </div>
              {hasAnyControlled && (
                <div className="flex flex-wrap gap-2" role="group" aria-label="Cure rate adjustment">
                  {(['unadjusted', 'controlled'] as const).map((mode) => {
                    const active = adjustmentMode === mode;
                    return (
                      <button
                        key={mode}
                        type="button"
                        aria-pressed={active}
                        onClick={() => setAdjustmentMode(mode)}
                        className={`dd-btn min-h-[44px] text-[13px] ${active ? 'dd-btn-primary' : 'dd-btn-secondary'}`}
                      >
                        {ACT1_COPY.adjustmentModes[mode]}
                      </button>
                    );
                  })}
                </div>
              )}
            </div>

        {model.cureDumbbellRows.length > 0 ? (
          <ul className="list-none m-0 p-0 space-y-3">
            {model.cureDumbbellRows.map((row) => {
              const unadjPct = Math.max(0, Math.min(100, row.unadjustedCureRate * 100));
              const ctrlPct =
                row.controlledCureRate !== null
                  ? Math.max(0, Math.min(100, row.controlledCureRate * 100))
                  : null;
              const lo = ctrlPct !== null ? Math.min(unadjPct, ctrlPct) : unadjPct;
              const span = ctrlPct !== null ? Math.abs(ctrlPct - unadjPct) : 0;
              return (
                <li key={row.race} className="space-y-1">
                  <div className="flex flex-wrap items-baseline justify-between gap-2 text-[14px]">
                    <span className="font-medium text-[var(--ink)]">{row.groupLabel}</span>
                    <span className="font-mono-data text-[13px] text-[var(--ink-soft)] shrink-0">
                      {fmtPct(row.activeCureRate, 1)} fixed ({row.curedCount.toLocaleString('en-US')} of{' '}
                      {row.flaggedCount.toLocaleString('en-US')})
                      {adjustmentMode === 'controlled' && !row.hasControlledRate && ' · unadjusted only'}
                    </span>
                  </div>
                  <div className="relative h-4 flex items-center" aria-hidden="true">
                    <div className="w-full h-[2px] bg-[var(--paper-sunk)] rounded" />
                    {ctrlPct !== null && (
                      <div
                        className="absolute h-[3px] bg-[var(--line-strong)] rounded"
                        style={{ left: `${lo}%`, width: `${span}%` }}
                      />
                    )}
                    <span
                      className={`absolute w-3 h-3 rounded-full -translate-x-1/2 border-2 ${
                        adjustmentMode === 'unadjusted'
                          ? 'bg-[var(--blue)] border-[var(--blue-deep)] z-10'
                          : 'bg-[var(--surface)] border-[var(--ink-muted)]'
                      }`}
                      style={{ left: `${unadjPct}%` }}
                    />
                    {ctrlPct !== null && (
                      <span
                        className={`absolute w-3 h-3 rounded-full -translate-x-1/2 border-2 ${
                          adjustmentMode === 'controlled'
                            ? 'bg-[var(--orange)] border-[var(--orange-deep)] z-10'
                            : 'bg-[var(--surface)] border-[var(--orange)]'
                        }`}
                        style={{ left: `${ctrlPct}%` }}
                      />
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
        ) : (
          <p className="text-[14px] text-[var(--ink-muted)] m-0">{model.privacyHeading}.</p>
        )}

        {(model.suppressedGroupCount > 0 || model.collapsedStratumCount > 0) && (
          <p className="text-[13px] text-[var(--ink-muted)] m-0">
            {model.privacyHeading}: {model.suppressedGroupCount.toLocaleString('en-US')} rows are left out.
          </p>
        )}

        <div className="pt-3 border-t border-[var(--line)] space-y-1.5 text-[13px] text-[var(--ink-muted)]">
          <p className="m-0">{model.lostVotesUnderstatementNote}</p>
          <p className="m-0">{model.raceFooter}</p>
        </div>
          </div>
        );
      })()}
    </section>
  );
}

export interface EricEssayAct2Props {
  readonly input: Act2VoterRollInput;
}

export function EricEssayAct2({ input }: EricEssayAct2Props) {
  const uid = useId();
  const headingId = `${uid}-act2-heading`;
  const [hideOhio, setHideOhio] = useState(input.hideOhio === true);

  const model = useMemo(
    () => buildAct2VoterRollEssay({ ...input, hideOhio }),
    [input, hideOhio],
  );

  const maxRate = Math.max(
    ...model.slopeGroups.flatMap((g) => [g.noticeRate2020 ?? 0, g.noticeRate2024 ?? 0]),
    0.05,
  );
  const rawY24 = model.slopeGroups.map((g) => 160 - ((g.noticeRate2024 ?? 0) / maxRate) * 125);
  const placedLabelY24 = deOverlapLabelY(rawY24, 20, 26, 174);

  return (
    <section
      aria-labelledby={headingId}
      className="space-y-6 min-w-0"
      data-testid="voter-roll-essay-act2"
    >
      <header className="space-y-2">
        <p className="eyebrow m-0">Federal election survey, 2020 and 2024</p>
        <h2 id={headingId} className="font-serif text-[26px] sm:text-[30px] font-semibold m-0">
          {model.heading}
        </h2>
        <p
          data-lead-insight="voter-roll-essay-act2"
          className="text-[16px] text-[var(--ink)] bg-[var(--paper-sunk)] border-l-4 border-[var(--blue)] rounded-r-[6px] p-4 m-0 max-w-[75ch]"
        >
          {model.leadInsight} {model.federalTwoCycleNote}
        </p>
      </header>

      <div className="flex flex-wrap items-center gap-3">
        <button
          type="button"
          role="switch"
          aria-checked={hideOhio}
          onClick={() => setHideOhio((prev) => !prev)}
          className={`dd-btn min-h-[44px] ${hideOhio ? 'dd-btn-primary' : 'dd-btn-secondary'}`}
        >
          {ACT2_COPY.hideOhioToggle}
        </button>
      </div>

      {/* Paired 2020 -> 2024 Slopegraph (Desktop, wide viewBox with label de-overlap) + Summary Cards */}
      <div className="dd-card p-4 sm:p-5 space-y-4 min-w-0">
        <h3 className="font-serif text-[20px] font-semibold m-0">
          Notices sent, as a share of registered voters
        </h3>

        <div className="hidden sm:block">
          <svg
            viewBox="0 0 680 190"
            className="w-full h-auto max-w-[680px]"
            role="img"
            aria-label="2020 to 2024 address-check notice rates by ERIC membership group"
          >
            <line x1="115" y1="22" x2="115" y2="165" stroke="var(--line-strong)" strokeWidth="1" />
            <line x1="365" y1="22" x2="365" y2="165" stroke="var(--line-strong)" strokeWidth="1" />
            <text x="115" y="14" textAnchor="middle" fontSize="12" fill="var(--ink-muted)">
              2020
            </text>
            <text x="365" y="14" textAnchor="middle" fontSize="12" fill="var(--ink-muted)">
              2024
            </text>
            {model.slopeGroups.map((g, idx) => {
              const r20 = g.noticeRate2020 ?? 0;
              const y20 = 160 - (r20 / maxRate) * 125;
              const y24 = rawY24[idx]!;
              const labelY24 = placedLabelY24[idx]!;
              const stroke =
                g.group === 'eric_exit'
                  ? 'var(--orange)'
                  : g.group === 'eric_stayed'
                    ? 'var(--blue)'
                    : 'var(--ink-muted)';
              return (
                <g key={g.group}>
                  <line x1="115" y1={y20} x2="365" y2={y24} stroke={stroke} strokeWidth={g.group === 'eric_exit' ? 3 : 2} />
                  <circle cx="115" cy={y20} r="4" fill={stroke} />
                  <circle cx="365" cy={y24} r="4" fill={stroke} />
                  <text x="106" y={y20 + 4} textAnchor="end" fontSize="11" fill="var(--ink-soft)">
                    {fmtPct(g.noticeRate2020, 1)}
                  </text>
                  <text x="376" y={labelY24 + 4} textAnchor="start" fontSize="12" fill="var(--ink)">
                    {fmtPct(g.noticeRate2024, 1)} · {g.label}
                  </text>
                </g>
              );
            })}
          </svg>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
          {model.slopeGroups.map((g) => (
            <div key={g.group} className="p-3 rounded bg-[var(--paper)] border border-[var(--line)]">
              <div className="text-[13px] font-semibold text-[var(--ink)]">{g.label}</div>
              <div className="font-mono-data text-[18px] font-semibold mt-1">
                {fmtPct(g.noticeRate2020, 2)} → {fmtPct(g.noticeRate2024, 2)}
              </div>
              <div className="font-mono-data text-[12px] text-[var(--ink-muted)] mt-0.5">
                {g.stateCount} states ·{' '}
                {g.deltaPp !== null ? `${g.deltaPp >= 0 ? '+' : ''}${g.deltaPp.toFixed(1)} points` : '—'}
              </div>
            </div>
          ))}
        </div>
      </div>

      {/* Compact 390px-safe Sparklines for Exit States */}
      <div className="space-y-3 min-w-0">
        <h3 className="font-serif text-[20px] font-semibold m-0">
          The {model.exitStateSparklines.length} states that left and gave usable numbers
        </h3>
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
          {model.exitStateSparklines.map((st) => {
            const r20 = st.noticeRate2020 ?? 0;
            const r24 = st.noticeRate2024 ?? 0;
            const peak = Math.max(r20, r24, 0.2);
            const y1 = 26 - (r20 / peak) * 20;
            const y2 = 26 - (r24 / peak) * 20;
            return (
              <div key={st.stateAbbr} className="dd-card p-3.5 flex items-center justify-between gap-3">
                <div className="min-w-0">
                  <div className="font-semibold text-[15px] text-[var(--ink)]">
                    {st.stateName} ({st.stateAbbr})
                  </div>
                  <div className="font-mono-data text-[13px] text-[var(--ink-soft)]">
                    {fmtPct(st.noticeRate2020, 2)} → {fmtPct(st.noticeRate2024, 2)}
                  </div>
                  {st.movedRemovalChangePct !== null && (
                    <div className="text-[12px] text-[var(--ink-muted)]">
                      Taken off for moving: {st.movedRemovalChangePct >= 0 ? 'up' : 'down'}{' '}
                      {Math.abs(Math.round(st.movedRemovalChangePct))}%
                    </div>
                  )}
                </div>
                <svg
                  width="64"
                  height="32"
                  viewBox="0 0 64 32"
                  aria-hidden="true"
                  className="shrink-0"
                >
                  <line x1="6" y1={y1} x2="58" y2={y2} stroke="var(--orange)" strokeWidth="2.5" />
                  <circle cx="6" cy={y1} r="3" fill="var(--ink-muted)" />
                  <circle cx="58" cy={y2} r="3.5" fill="var(--orange)" />
                </svg>
              </div>
            );
          })}
        </div>
      </div>

      {model.anomalies.length > 0 && (
        <details className="bg-[var(--orange-soft)] border-l-4 border-[var(--orange)] rounded-r-[6px] p-4 text-[15px]">
          <summary className="cursor-pointer min-h-[44px] flex items-center font-semibold">
            Inconsistent: {model.anomalies.length} {model.anomalies.length === 1 ? 'office’s' : 'offices’'} count of unreturned notices
          </summary>
          <p className="m-0 mt-2 max-w-[75ch]">{ACT2_COPY.anomalyNote}</p>
          <ul className="m-0 mt-2 pl-5 space-y-1">
            {model.anomalies.map((a) => (
              <li key={`${a.stateAbbr}-${a.countyFips}-${a.year}`}>{a.plainExplanation}</li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}

export interface MailVoterRollEssayProps {
  readonly act1: Act1MailEssayInput;
  readonly act2: Act2VoterRollInput;
}

/** Combined Two-Act Mail & Voter-Roll Visual Essay. */
export function MailVoterRollEssay({ act1, act2 }: MailVoterRollEssayProps) {
  return (
    <div className="space-y-12 min-w-0">
      <MailEssayAct1 input={act1} />
      <hr className="border-0 border-t border-[var(--line)]" />
      <EricEssayAct2 input={act2} />
    </div>
  );
}

/**
 * Live-table adapters powering the mounted Two-Act Mail & Voter-Roll Visual Essay (`dd-nw0l`)
 * and Cash-vs-Ceiling archival Vendor Ledger (`dd-fiqc`) on `/topics/{mail-voting,voter-rolls,money}`.
 * Enforces EAVS 3-Rule integrity (`answers/assets/corrections.csv` blanking, paired denominators,
 * impossible-filing separation), `law-in-force-elections` deadline alignment, and validated outbound links.
 */
import { cleanNumeric, hasBallotCuring } from './analytics.js';
import { hasMailOverlap } from './mail-gap.js';
import { isEligibleMailReasonRow } from './site-integrity.js';
import { blankedNumbers } from './blanked-numbers.js';
import { boolVal, is50StateOrDc, normalizeFips, str, type CoreStore } from './core-store.js';
import {
  buildCourtCaseUrl,
  buildGrantEntityLinks,
  validatedSourceUrl,
  type Se2EntityRef,
  type GrantEntityLinks,
  type VendorPaymentInputRow,
} from './county-press-kit.js';
import {
  applyK11CureSuppression,
  K_SUPPRESSION_THRESHOLD,
  k11StratumKey,
  pairedBallotRate,
  statesToExplain,
} from './mail-roll-essay.js';
import { nationalMailComparison } from './national-mail-comparison.js';
import type {
  Act1MailEssayInput,
  Act2VoterRollInput,
  CountyMailExposureRow,
  EricGroup,
  EricNoticeStateRow,
  ImpossibleCountyNoticeFiling,
  MailDeadlineRule,
  NcMailRaceInputRow,
  NcMailRaceSuppressedRow,
} from './mail-roll-essay.js';
import { commentsOfStates } from './office-comments.js';
import { buildOfficeCountyMap, matchMovedCounties, officeCountyKey, movedOrNotVotedNotices, TRACKED_NOTICE_FIELDS, unansweredNotices } from './notice-pairs.js';
import { loadRepeats, repeatsIn, type RepeatIndex } from './repeat-ballots.js';
import { loadCorrections, loadOptionalParquetTable, loadZipPlaces } from './sources.js';
import { MAX_MISSING_COUNTY_SHARE, MIN_COVERAGE } from './state-rate-math.js';
import type { MoneyTables, Row } from './topic-panels.js';
import type { TopicVendorLedgerPayload } from './types.js';

function intOrNull(v: unknown): number | null {
  const num = cleanNumeric(v);
  return num !== null && Number.isSafeInteger(num) ? num : null;
}

/**
 * Resolves each state's mail receipt deadline rule (`postmark` vs `receipt`) for `targetYear`
 * from `law-in-force-elections`, falling back to `store.lawEvents` (`policy` / `value` active on Election Day).
 */
async function mailRulesByState(
  store: CoreStore,
  targetYear: number,
  loadOptional: typeof loadOptionalParquetTable,
) {
  const deadlines = new Map<string, MailDeadlineRule>();
  const fixes = new Map<string, boolean>();
  const electionRows = await loadOptional<Row>(
    'law-in-force-elections',
    ['State_Abbr', 'Year', 'mail_receipt_deadline', 'mail_cure'],
    { year: targetYear },
  );
  for (const r of electionRows) {
    const st = str(r.State_Abbr).toUpperCase();
    if (!st || Number(r.Year) !== targetYear) continue;
    const rule = str(r.mail_cure).toLowerCase();
    if (hasBallotCuring(rule)) fixes.set(st, true);
    else if (rule === 'no_notice' || rule === 'notice_only') fixes.set(st, false);
    const val = str(r.mail_receipt_deadline).toLowerCase();
    if (!val) continue;
    deadlines.set(st, val.includes('postmark') ? 'postmark' : 'receipt');
  }
  if (fixes.size === 0) {
    for (const c of store.countiesByYear.get(targetYear) ?? []) {
      if (c.lifMailCure !== null) fixes.set(c.stateAbbr, c.lifMailCure);
    }
  }
  if (deadlines.size > 0) return { deadlines, fixes };

  const electionCutoff = `${targetYear}-11-08`;
  const sorted = [...store.lawEvents]
    .filter((e) => {
      const policy = str(e.policy) || str(e.policy_key);
      if (policy !== 'mail_receipt_deadline' && !/receipt_deadline/i.test(policy)) return false;
      const eff = str(e.effective_date);
      const end = str(e.end_date);
      if (eff && eff > electionCutoff) return false;
      if (end && end <= `${targetYear}-11-01`) return false;
      return true;
    })
    .sort((a, b) => str(a.effective_date).localeCompare(str(b.effective_date)));

  for (const e of sorted) {
    const st = str(e.State_Abbr).toUpperCase();
    const val = `${str(e.value) || str(e.policy_value)} ${str(e.notes)}`.toLowerCase();
    if (!st) continue;
    deadlines.set(st, val.includes('postmark') ? 'postmark' : 'receipt');
  }
  return { deadlines, fixes };
}

/** Builds Act 1 (`MailEssayAct1`) input from `usps-rto-county-exposure-2026`, `nc-mail-arrival-county-race-k11`, `law-in-force-elections`, and `CoreStore`. */
export async function buildTopicMailEssayInput(
  store: CoreStore,
  loadOptional: typeof loadOptionalParquetTable = loadOptionalParquetTable,
  loadZips: typeof loadZipPlaces = loadZipPlaces,
  readRepeats: (year: number) => Promise<RepeatIndex | null> = async (year) =>
    loadOptional === loadOptionalParquetTable && store.catalog?.tableMap?.has('timeseries') ? loadRepeats(year) : null,
): Promise<Act1MailEssayInput | null> {
  const [rtoRows, ncRows, zipRows, { deadlines, fixes }, repeats] = await Promise.all([
    loadOptional<Row>('usps-rto-county-exposure-2026', [
      'county_fips_2022', 'State_Abbr', 'county_name',
      'res_weighted_dist_to_hub_miles', 'rto_gt50mi_res_share',
    ]),
    loadOptional<Row>('nc-mail-arrival-county-race-k11', [
      'Year', 'county_fips_2022', 'county_name', 'mail_channel', 'race', 'ethnicity', 'k_suppressed',
      'ballots_sent', 'ballots_returned', 'ballots_accepted', 'ballots_cured',
      'ballots_rejected_total', 'rej_postal_late', 'rej_signature_witness_envelope',
    ]),
    loadZips().catch(() => [] as Array<Record<string, string>>),
    mailRulesByState(store, store.latestYear, loadOptional),
    readRepeats(store.latestYear),
  ]);

  const zipsByFips = new Map<string, Set<string>>();
  for (const zr of zipRows) {
    const z5 = str(zr.zip5);
    if (!/^\d{5}$/.test(z5)) continue;
    for (const part of str(zr.counties).split(' ')) {
      const fips = part.split(':')[0]?.trim() ?? '';
      if (!/^\d{5}$/.test(fips)) continue;
      let set = zipsByFips.get(fips);
      if (!set) {
        set = new Set<string>();
        zipsByFips.set(fips, set);
      }
      set.add(z5);
    }
  }

  // Where one office's mail ballots contradict each other, nobody knows how many came back to the whole county.
  const latestOffices = [...store.officesByStateYear.values()].flat().filter((o) => o.year === store.latestYear);
  const contradicted = new Set(
    latestOffices
      .filter((o) => o.countyFips !== null && (o.rejected.has('mail_return_rate') || o.rejected.has('mail_rejection_rate')))
      .map((o) => o.countyFips!),
  );
  const smallGapCounties = new Set(
    latestOffices
      .filter((o) => o.countyFips !== null && !contradicted.has(o.countyFips) && hasMailOverlap(o))
      .map((o) => o.countyFips!),
  );
  // Counted mail ballots by county (`mail_count`, M9): used for "Share voting by mail" so rejected mail ballots are not counted as votes cast.
  const mailCountedByFips = new Map<string, number | null>();
  for (const o of latestOffices) {
    if (!o.countyFips) continue;
    const prev = mailCountedByFips.get(o.countyFips);
    const counted = o.held.has('mail_counted') ? null : (o.mailCounted ?? null);
    if (counted === null || prev === null) mailCountedByFips.set(o.countyFips, null);
    else mailCountedByFips.set(o.countyFips, (prev ?? 0) + counted);
  }

  const counties: CountyMailExposureRow[] = [];
  for (const r of rtoRows) {
    const abbr = str(r.State_Abbr).toUpperCase();
    const fips = normalizeFips(r.county_fips_2022);
    if (!is50StateOrDc(store, abbr) || !/^\d{5}$/.test(fips)) continue;
    const distanceMiles = cleanNumeric(r.res_weighted_dist_to_hub_miles);
    const rtoShare = cleanNumeric(r.rto_gt50mi_res_share, { maxRate: 1 });
    if (distanceMiles === null || rtoShare === null) continue;

    const rec = store.countyYearMap.get(`${store.latestYear}:${fips}`);
    // Keep contradictory offices and counties without usable, consistent mail reason counts out of every mail share (B8).
    const mailReturnedCount = contradicted.has(fips) ? null : (rec?.mailRet ?? null);
    const mailCounted = contradicted.has(fips) ? null : (mailCountedByFips.get(fips) ?? null);
    const hasRejectionRate = !contradicted.has(fips) && rec?.rates.mail_rejection_rate?.value != null;
    const hasEligibleReasons = !contradicted.has(fips) && rec != null && isEligibleMailReasonRow(rec);
    const mailLateRejectedCount = hasEligibleReasons ? (rec.mailRejLate ?? null) : null;
    const mailSignatureRejectedCount = hasEligibleReasons ? (rec.mailRejMismatch ?? null) : null;
    // M9: Share voting by mail uses counted mail votes (mail_count) ÷ total ballots cast (fallback to returned - rejected only when offices lack mail_count).
    const countedForShare =
      mailCounted !== null
        ? mailCounted
        : mailReturnedCount !== null && hasRejectionRate && rec?.mailRej != null && rec.mailRej <= mailReturnedCount
          ? mailReturnedCount - rec.mailRej
          : null;
    const mailBallotShare = pairedBallotRate(countedForShare, rec?.turnoutTot ?? null);
    // A zero share of returns via drop box alone says nothing about availability.
    const count = cleanNumeric(rec?.dropboxes);
    const hasDropboxAccess = count != null ? count > 0 : (rec?.dropboxShare ?? 0) > 0 ? true : null;
    const zipCodes = [...(zipsByFips.get(fips) ?? [])].sort();

    counties.push({
      countyFips: fips,
      countyName: store.countiesByFips.get(fips)?.name ?? str(r.county_name) ?? fips,
      stateAbbr: abbr,
      zipCodes,
      zipPrefixes: [...new Set(zipCodes.map((zip) => zip.slice(0, 3)))],
      mailReturnedCount,
      mailLateRejectedCount,
      mailSignatureRejectedCount,
      distanceMiles,
      rtoGt50MiShare: rtoShare,
      mailBallotShare,
      hasDropboxAccess,
      deadlineRule: deadlines.get(abbr) ?? null,
      lateRejectionRate: pairedBallotRate(mailLateRejectedCount, mailReturnedCount),
      signatureMismatchRate: pairedBallotRate(mailSignatureRejectedCount, mailReturnedCount),
    });
  }

  // Align NC cure-gap year with `store.latestYear` (2024) when available; otherwise fall back to newest year present.
  const ncYears = new Set<number>();
  for (const r of ncRows) {
    const yr = intOrNull(r.Year);
    if (yr) ncYears.add(yr);
  }
  const chosenNcYear = ncYears.has(store.latestYear)
    ? store.latestYear
    : ncYears.size > 0
      ? Math.max(...ncYears)
      : null;

  const ncRaceRows: NcMailRaceInputRow[] = [];
  const upstreamSuppressedByStratum = new Map<string, number>();
  let upstreamSuppressedGroupCount = 0;
  const recordUpstreamSuppressed = (yr: number, countyFips: string, mailChannel: string) => {
    upstreamSuppressedGroupCount += 1;
    if (/^\d{5}$/.test(countyFips)) {
      const key = k11StratumKey(yr, countyFips, mailChannel);
      upstreamSuppressedByStratum.set(key, (upstreamSuppressedByStratum.get(key) ?? 0) + 1);
    }
  };
  const isMissingCell = (v: unknown) => v === null || v === undefined || v === '';

  for (const r of ncRows) {
    const yr = intOrNull(r.Year);
    if (!chosenNcYear || yr !== chosenNcYear) continue;
    const countyFips = normalizeFips(r.county_fips_2022);
    const mailChannel = str(r.mail_channel) || 'domestic_mail';
    if (boolVal(r.k_suppressed) !== false || str(r.race) === 'ALL_SUPPRESSED') {
      recordUpstreamSuppressed(yr, countyFips, mailChannel);
      continue;
    }
    const race = str(r.race);
    const ethnicity = str(r.ethnicity) || 'ALL';
    if (!race || !/^\d{5}$/.test(countyFips)) continue;

    const rawCounts = [
      r.ballots_sent,
      r.ballots_returned,
      r.ballots_accepted,
      r.ballots_cured,
      r.ballots_rejected_total,
      r.rej_postal_late,
      r.rej_signature_witness_envelope,
    ];
    if (rawCounts.some(isMissingCell)) {
      // Upstream 2D cell-level suppression blanks cells while leaving `k_suppressed === false`.
      recordUpstreamSuppressed(yr, countyFips, mailChannel);
      continue;
    }
    const ballotsSent = intOrNull(r.ballots_sent);
    const ballotsReturned = intOrNull(r.ballots_returned);
    const ballotsAccepted = intOrNull(r.ballots_accepted);
    const ballotsCured = intOrNull(r.ballots_cured);
    const ballotsRejected = intOrNull(r.ballots_rejected_total);
    const rejPostalLate = intOrNull(r.rej_postal_late);
    const rejSignatureWitness = intOrNull(r.rej_signature_witness_envelope);
    if (
      ballotsSent === null || ballotsReturned === null || ballotsAccepted === null ||
      ballotsCured === null || ballotsRejected === null || rejPostalLate === null || rejSignatureWitness === null
    ) continue;
    const ballotsFlagged = ballotsCured + rejSignatureWitness;
    if (
      ballotsReturned > ballotsSent ||
      ballotsAccepted + ballotsRejected > ballotsReturned ||
      ballotsCured > ballotsAccepted ||
      rejPostalLate + rejSignatureWitness > ballotsRejected
    ) {
      continue;
    }

    ncRaceRows.push({
      year: yr,
      countyFips,
      countyName: store.countiesByFips.get(countyFips)?.name ?? (str(r.county_name) || countyFips),
      mailChannel,
      race,
      ethnicity,
      ballotsSent,
      ballotsReturned,
      ballotsAccepted,
      ballotsFlagged,
      ballotsCured,
      ballotsRejected,
      rejPostalLate,
      rejSignatureWitness,
    });
  }

  // Never serialize a small count to the browser, even when the chart would hide it.
  const safe = applyK11CureSuppression(ncRaceRows, K_SUPPRESSION_THRESHOLD, { upstreamSuppressedByStratum });
  const publicRows = safe.rows.filter((r): r is NcMailRaceSuppressedRow & NcMailRaceInputRow => !r.isSuppressed);
  const reports = (store.countiesByYear.get(store.latestYear) ?? []).filter((r) => is50StateOrDc(store, r.stateAbbr));
  const officesByCounty = new Map<string, typeof latestOffices>();
  for (const o of latestOffices) {
    if (!o.countyFips) continue;
    const inCounty = officesByCounty.get(o.countyFips);
    if (inCounty) inCounty.push(o);
    else officesByCounty.set(o.countyFips, [o]);
  }
  const nationalNoCureSummary = nationalMailComparison(
    store.latestYear,
    reports,
    fixes,
    contradicted,
    (c) =>
      !repeats || repeats.isBlankedInTotal(store.latestYear, c.stateAbbr)
        ? null
        : repeatsIn(officesByCounty.get(c.fips) ?? [], 'county', c.rates.mail_rejection_rate?.numerator ?? null, repeats, c.fips, store.latestYear),
    smallGapCounties,
  );
  if (!counties.length && !ncRaceRows.length && !nationalNoCureSummary && !upstreamSuppressedGroupCount) return null;
  return {
    counties,
    electionYear: store.latestYear,
    nationalNoCureSummary,
    ncRaceRows: publicRows,
    ncElectionYear: chosenNcYear,
    upstreamSuppressedGroupCount: upstreamSuppressedGroupCount + ncRaceRows.length - publicRows.length,
  };
}

function classifyEricGroup(store: CoreStore, stateAbbr: string): EricGroup {
  const entries = store.ericTimeline.filter((e) => str(e.state_abbr).toUpperCase() === stateAbbr);
  if (entries.length === 0) return 'never_eric';
  const exited2021To2024 = entries.some((e) => {
    const exitDate = str(e.exit_effective_date) || str(e.exit_announced_date);
    const yr = Number(exitDate.slice(0, 4));
    return Number.isFinite(yr) && yr >= 2021 && yr <= 2024;
  });
  if (exited2021To2024) return 'eric_exit';
  const joinedBy2024 = entries.some((e) => {
    const yr = Number(str(e.join_date).slice(0, 4));
    return Number.isFinite(yr) && yr > 0 && yr <= 2024;
  });
  return joinedBy2024 ? 'eric_stayed' : 'never_eric';
}

/**
 * Builds Act 2 (`EricEssayAct2`) input from 2020 & 2024 `timeseries` confirmation notices and `ericTimeline`.
 * Applies `answers/assets/corrections.csv` Rule 3 blanking, strictly pairs `regist_tot` with `confnotc_tot`,
 * and excludes impossible county filings (`confnotc_unret > confnotc_tot`) from state unreturned totals
 * while preserving their as-filed evidence in `impossibleCounties`.
 */
export async function buildTopicVoterRollEssayInput(
  store: CoreStore,
  loadOptional: typeof loadOptionalParquetTable = loadOptionalParquetTable,
  loadCorrectionsFn: typeof loadCorrections = loadCorrections,
): Promise<Act2VoterRollInput | null> {
  const tsCols = ['Year', 'State_Abbr', 'FIPSCode', 'Jurisdiction_Name', 'county_fips', ...TRACKED_NOTICE_FIELDS];
  const [ts2020, ts2024] = await Promise.all([
    loadOptional<Row>('timeseries', tsCols, { year: 2020 }),
    loadOptional<Row>('timeseries', tsCols, { year: 2024 }),
  ]);
  const tsRows = [...ts2020, ...ts2024];
  if (tsRows.length === 0) return null;

  const corrections = loadCorrectionsFn();
  const blanked = blankedNumbers(corrections, TRACKED_NOTICE_FIELDS);
  const correctionOfficeCounty = buildOfficeCountyMap(corrections);

  const officeCounty = new Map<string, string>();
  for (const offices of store.officesByStateYear.values()) {
    for (const o of offices) {
      if (o.countyFips) {
        officeCounty.set(officeCountyKey(o.year, o.stateAbbr, o.code, o.name), o.countyFips);
        const fallback = officeCountyKey(o.year, o.stateAbbr, '', o.name);
        if (o.code === o.countyFips && !officeCounty.has(fallback)) officeCounty.set(fallback, o.countyFips);
      }
    }
  }
  const agg = new Map<string, {
    totalStateReg: number;
    missingRegByCounty: Map<string, number>;
    registered: number;
    sent: number;
    pairedUnretNum: number;
    pairedUnretDen: number;
    movedOrNotVoted: number | null;
    moved: Map<string, number | null>;
    impossibleCounties: ImpossibleCountyNoticeFiling[];
  }>();

  for (const r of tsRows) {
    const yr = Number(r.Year);
    if (yr !== 2020 && yr !== 2024) continue;
    const abbr = str(r.State_Abbr).toUpperCase();
    if (!is50StateOrDc(store, abbr)) continue;
    const key = `${yr}:${abbr}`;
    const rawFips = str(r.FIPSCode);
    const rawName = str(r.Jurisdiction_Name);
    const officeKey = officeCountyKey(yr, abbr, rawFips, rawName);
    const county = officeCounty.get(officeKey) ?? correctionOfficeCounty.get(officeKey) ?? normalizeFips(r.county_fips);
    const rowBlanks = blanked.onRow(r);
    const countyBlanks = /^\d{5}$/.test(county) ? blanked.inTotal(yr, county) : null;
    const stateBlanks = blanked.inTotal(yr, abbr);
    const field = (name: (typeof TRACKED_NOTICE_FIELDS)[number]) =>
      rowBlanks.has(name) || countyBlanks?.has(name) ? null : cleanNumeric(r[name]);
    const reg = field('regist_tot');
    const tot = field('confnotc_tot');
    const unanswered = unansweredNotices(field);
    const rawTot = cleanNumeric(r.confnotc_tot);
    const rawUnret = cleanNumeric(r.confnotc_unret);
    const entry = agg.get(key) ?? {
      totalStateReg: 0, missingRegByCounty: new Map<string, number>(),
      registered: 0, sent: 0, pairedUnretNum: 0, pairedUnretDen: 0, movedOrNotVoted: null,
      moved: new Map<string, number | null>(), impossibleCounties: [] as ImpossibleCountyNoticeFiling[],
    };
    // Keep evidence from the original columns even when a correction removes the value.
    const isAsFiledImpossible = rawTot !== null && rawUnret !== null && rawUnret > rawTot;
    if (isAsFiledImpossible) {
      entry.impossibleCounties.push({
        countyFips: county || rawFips || rawName,
        countyName: store.countiesByFips.get(county)?.name || rawName || abbr,
        filedUnreturned: rawUnret,
        filedTotalSent: rawTot,
      });
    }
    if (reg !== null && reg > 0) {
      entry.totalStateReg += reg;
      if (tot !== null) {
        entry.registered += reg;
        entry.sent += tot;
        const forOldReasons = movedOrNotVotedNotices(field);
        if (forOldReasons !== null) entry.movedOrNotVoted = (entry.movedOrNotVoted ?? 0) + forOldReasons;
        if (unanswered !== null && tot > 0 && unanswered <= tot) {
          entry.pairedUnretNum += unanswered;
          entry.pairedUnretDen += tot;
        }
      } else {
        const missKey = county || rawFips || rawName || abbr;
        entry.missingRegByCounty.set(missKey, (entry.missingRegByCounty.get(missKey) ?? 0) + reg);
      }
    }
    if (/^\d{5}$/.test(county)) {
      const moved = stateBlanks.has('remov_moved') ? null : field('remov_moved');
      const prior = entry.moved.get(county);
      entry.moved.set(county, moved === null || prior === null ? null : (prior ?? 0) + moved);
    }
    agg.set(key, entry);
  }

  const rows: EricNoticeStateRow[] = [];
  const excludedExitStates: string[] = [];
  const usable = (yr: 2020 | 2024, abbr: string) => {
    const fields = blanked.inTotal(yr, abbr);
    if (fields.has('regist_tot') || fields.has('confnotc_tot')) return false;
    const e = agg.get(`${yr}:${abbr}`);
    if (!e || e.registered <= 0 || e.totalStateReg <= 0) return false;
    // M9: Enforce office-matched minimum voter coverage floor (>= 80%, no single missing county > 15%)
    // so tiny notice samples (e.g., 0.08% UT 2024 or 4.48% KS 2020) never drive comparative state claims.
    const coverageShare = e.registered / e.totalStateReg;
    if (coverageShare < MIN_COVERAGE) return false;
    const maxMissing = Math.max(0, ...e.missingRegByCounty.values()) / e.totalStateReg;
    if (maxMissing > MAX_MISSING_COUNTY_SHARE) return false;
    return true;
  };
  for (const [abbr, state] of store.statesByAbbr) {
    if (state.isTerritory) continue;
    const ericGroup = classifyEricGroup(store, abbr);
    const before = `2020:${abbr}`;
    const after = `2024:${abbr}`;
    if (!usable(2020, abbr) || !usable(2024, abbr)) {
      if (ericGroup === 'eric_exit') excludedExitStates.push(state.name);
      continue;
    }
    const moved = matchMovedCounties(agg.get(before)!.moved, agg.get(after)!.moved);
    for (const year of [2020, 2024] as const) {
      const key = `${year}:${abbr}`;
      const e = agg.get(key)!;
      const inTotal = blanked.inTotal(year, abbr);
      const paired = e.pairedUnretDen > 0 && !inTotal.has('confnotc_unret') && !inTotal.has('confnotc_udeliv');
      rows.push({
        year, stateAbbr: abbr, stateName: state.name, ericGroup,
        registeredVoters: e.registered, confnotcTot: e.sent, movedOrNotVotedNotices: e.movedOrNotVoted,
        noticeCoverageShare: e.totalStateReg > 0 ? e.registered / e.totalStateReg : null,
        confnotcUnret: paired ? e.pairedUnretNum : null,
        pairedUnretNum: paired ? e.pairedUnretNum : null,
        pairedUnretDen: paired ? e.pairedUnretDen : null,
        movedRemovals: moved.matchedCount ? (year === 2020 ? moved.moved2020 : moved.moved2024) : null,
        movedMatchedCountyCount: moved.matchedCount,
        movedTotalCountyCount: moved.totalCount,
        ...(e.impossibleCounties.length > 0 ? { impossibleCounties: e.impossibleCounties } : {}),
      });
    }
  }
  if (!rows.length) return null;
  const input: Act2VoterRollInput = { rows, hideOhio: false, excludedExitStates: excludedExitStates.sort() };
  const explained = statesToExplain(input);
  const written = await Promise.all([ts2020, ts2024].map((filed, i) => {
    const offices = new Map(explained.map((abbr) => [abbr, filed.filter((r) => str(r.State_Abbr).toUpperCase() === abbr).length]));
    return commentsOfStates(i === 0 ? 2020 : 2024, offices, ['confnotc_tot'], loadOptional);
  }));
  const stateComments = Object.fromEntries(
    explained.map((abbr) => [abbr, written.flatMap((byState) => byState.get(abbr) ?? [])] as const).filter(([, comments]) => comments.length > 0),
  );
  return Object.keys(stateComments).length ? { ...input, stateComments } : input;
}

function vendorReference(row: Row): Se2EntityRef | undefined {
  const entityId = str(row.vendor_entity_id) || str(row.entity_id);
  if (entityId) return { entityId };
  const ein = str(row.vendor_ein) || str(row.ein);
  if (ein) return { scheme: 'ein', identifierValue: ein };
  const uei = str(row.vendor_uei) || str(row.uei);
  return uei ? { scheme: 'uei', identifierValue: uei } : undefined;
}

/** Builds the strictly separated Cash-vs-Ceiling archival Vendor Ledger payload for `/topics/money`. */
export function buildTopicVendorLedgerPayload(
  store: CoreStore,
  money: MoneyTables,
): TopicVendorLedgerPayload | null {
  const grouped = new Map<string, VendorPaymentInputRow & { amountUsd: number }>();
  const portals = new Set<string>();

  for (const r of money.allVendorRows) {
    const basis = str(r.award_or_paid_basis);
    if (basis !== 'cash_disbursement' && basis !== 'contract_ceiling_award') continue;
    const amount = cleanNumeric(r.award_or_paid_usd);
    const year = intOrNull(r.Year);
    const payer = str(r.jurisdiction_name);
    const stateAbbr = str(r.State_Abbr).toUpperCase();
    const vendorParent = str(r.vendor_parent_lineage);
    const vendorCanonical = str(r.vendor_canonical) || vendorParent;
    const vendorName = str(r.vendor_raw) ? String(r.vendor_raw) : vendorCanonical;
    if (amount === null || amount <= 0 || !year || !payer || !stateAbbr || !vendorName) continue;

    const isRebrand = boolVal(r.rebrand_post_oct2025_flag) === true;
    const se2Ref = vendorReference(r);
    const sourcePortal = str(r.source_portal) || null;
    const sourcePortalUrl = validatedSourceUrl(r.source_portal_url) ?? validatedSourceUrl(r.source_url) ?? validatedSourceUrl(sourcePortal);
    if (sourcePortal) portals.add(sourcePortal);
    const rawFips = str(r.county_fips_2022).replace(/\D/g, '');
    const countyFips = rawFips.length === 5 ? rawFips : null;

    // Never assign one portal's link or one payee's spelling to another record.
    const key = JSON.stringify([year, stateAbbr, countyFips, payer, vendorCanonical, vendorName, isRebrand, basis, sourcePortal, sourcePortalUrl, se2Ref]);
    const existing = grouped.get(key);
    if (existing) {
      existing.amountUsd += amount;
    } else {
      grouped.set(key, {
        year,
        payer,
        stateAbbr,
        countyFips,
        vendorName,
        canonicalCompany: vendorParent || vendorCanonical,
        sourcePortal,
        sourcePortalUrl,
        se2Ref,
        amountKind: basis,
        amountUsd: amount,
        ...(isRebrand ? { isLibertyVoteRebrand: true } : {}),
      });
    }
  }

  const rows = [...grouped.values()];
  if (rows.length === 0) return null;

  const grantLinks: GrantEntityLinks[] = [];
  const seenGrants = new Set<string>();
  for (const g of money.grants) {
    const funderName = str(g.funder_name);
    const recipientName = str(g.recipient_name);
    const recipientEin = str(g.recipient_ein) || null;
    const funderEin = str(g.funder_ein) || null;
    if (!funderName || !recipientName) continue;
    const key = `${funderName}|${recipientEin ?? recipientName}`;
    if (seenGrants.has(key)) continue;
    seenGrants.add(key);
    grantLinks.push(buildGrantEntityLinks({ funderName, funderEin, recipientName, recipientEin }));
    if (grantLinks.length >= 12) break;
  }

  const courtCases: Array<{ title: string; court: string; href: string }> = [];
  const seenCases = new Set<string>();
  for (const c of store.purcellCases) {
    const text = `${str(c.case_name)} ${str(c.case_parties)} ${str(c.topics)}`;
    if (!/fund(ing|ed) election|private (grant|fund)|ctcl|vendor/i.test(text)) continue;
    const uid = str(c.case_uid);
    const title = str(c.case_name) || str(c.case_parties) || uid;
    const href = buildCourtCaseUrl(title, str(c.source_url));
    if (!href || !title) continue;
    const dedupKey = title.toLowerCase().replace(/\s+/g, ' ');
    if (seenCases.has(dedupKey)) continue;
    seenCases.add(dedupKey);
    courtCases.push({
      title,
      court: str(c.court_name) || 'Court record',
      href,
    });
    if (courtCases.length >= 8) break;
  }

  return {
    rows,
    portalCount: portals.size,
    grantLinks,
    courtCases,
  };
}

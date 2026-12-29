/**
 * Live-table adapters powering the mounted Two-Act Mail & Voter-Roll Visual Essay (`dd-nw0l`)
 * and 15-portal Cash-vs-Ceiling archival Vendor Ledger (`dd-fiqc`) on `/topics/{mail-voting,voter-rolls,money}`.
 * Enforces EAVS 3-Rule integrity (`answers/assets/corrections.csv` blanking, paired denominators,
 * impossible-filing separation), `law-in-force-elections` deadline alignment, and validated outbound links.
 */
import { cleanNumeric, hasBallotCuring } from './analytics.js';
import { boolVal, is50StateOrDc, str, type CoreStore } from './core-store.js';
import {
  buildCourtCaseUrl,
  buildGrantEntityLinks,
  VENDOR_LEDGER_PORTAL_COUNT,
  type GrantEntityLinks,
  type VendorPaymentInputRow,
} from './county-press-kit.js';
import type {
  Act1MailEssayInput,
  Act2VoterRollInput,
  CountyMailExposureRow,
  EricGroup,
  EricNoticeStateRow,
  FixRuleComparison,
  ImpossibleCountyNoticeFiling,
  MailDeadlineRule,
  NcMailRaceInputRow,
} from './mail-roll-essay.js';
import { loadCorrections, loadOptionalParquetTable, loadZipPlaces } from './sources.js';
import type { MoneyTables, Row } from './topic-panels.js';
import type { TopicVendorLedgerPayload } from './types.js';

function intOrNull(v: unknown): number | null {
  const num = cleanNumeric(v);
  if (num === null || !Number.isFinite(num) || num < 0) return null;
  return Math.round(num);
}

function validateHttpsUrl(rawUrl: string | null | undefined): string | null {
  const trimmed = rawUrl?.trim();
  if (!trimmed) return null;
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol !== 'https:' || parsed.username || parsed.password) return null;
    return parsed.toString();
  } catch {
    return null;
  }
}

/**
 * Resolves each state's mail receipt deadline rule (`postmark` vs `receipt`) for `targetYear`
 * from `law-in-force-elections`, falling back to `store.lawEvents` (`policy` / `value` active on Election Day).
 */
async function deadlineByState(
  store: CoreStore,
  targetYear: number,
  loadOptional: typeof loadOptionalParquetTable,
): Promise<Map<string, MailDeadlineRule>> {
  const map = new Map<string, MailDeadlineRule>();
  const electionRows = await loadOptional<Row>(
    'law-in-force-elections',
    ['State_Abbr', 'Year', 'mail_receipt_deadline'],
    { year: targetYear },
  );
  for (const r of electionRows) {
    const st = str(r.State_Abbr).toUpperCase();
    const val = str(r.mail_receipt_deadline).toLowerCase();
    if (!st || !val) continue;
    map.set(st, val.includes('postmark') ? 'postmark' : 'receipt');
  }
  if (map.size > 0) return map;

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
    map.set(st, val.includes('postmark') ? 'postmark' : 'receipt');
  }
  return map;
}

/** Rejected and returned mail ballots in states with and without a statewide rule for fixing a ballot problem. */
export function compareFixRules(store: CoreStore): FixRuleComparison {
  const total = () => ({ states: new Set<string>(), rejected: 0, returned: 0 });
  const groups = { withRule: total(), withoutRule: total() };
  for (const c of store.countyYearMap.values()) {
    if (c.year !== store.latestYear || !is50StateOrDc(store, c.stateAbbr)) continue;
    const rule = store.lawPanelByStateYear.get(`${c.year}:${c.stateAbbr}`);
    // A state's rule is unknown when the law table has no row for it, and that is not "no rule".
    if (!rule?.tpm_mail_cure || c.rates.mail_rejection_rate?.value == null || c.mailRej === null || !c.mailRet) continue;
    const g = groups[hasBallotCuring(rule.tpm_mail_cure) ? 'withRule' : 'withoutRule'];
    g.states.add(c.stateAbbr);
    g.rejected += c.mailRej;
    g.returned += c.mailRet;
  }
  const sum = (g: ReturnType<typeof total>) => ({ states: g.states.size, rejected: g.rejected, returned: g.returned });
  return { withRule: sum(groups.withRule), withoutRule: sum(groups.withoutRule) };
}

/** Builds Act 1 (`MailEssayAct1`) input from `usps-rto-county-exposure-2026`, `nc-mail-arrival-county-race-k11`, `law-in-force-elections`, and `CoreStore`. */
export async function buildTopicMailEssayInput(
  store: CoreStore,
  loadOptional: typeof loadOptionalParquetTable = loadOptionalParquetTable,
  loadZips: typeof loadZipPlaces = loadZipPlaces,
): Promise<Act1MailEssayInput | null> {
  const [rtoRows, ncRows, zipRows, deadlines] = await Promise.all([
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
    deadlineByState(store, store.latestYear, loadOptional),
  ]);

  const zipPrefixesByFips = new Map<string, Set<string>>();
  for (const zr of zipRows) {
    const z5 = str(zr.zip5).replace(/\D/g, '').padStart(5, '0');
    const prefix3 = z5.slice(0, 3);
    if (z5.length !== 5 || !/^\d{3}$/.test(prefix3)) continue;
    for (const part of str(zr.counties).split(' ')) {
      const fips = part.split(':')[0]?.trim() ?? '';
      if (!/^\d{5}$/.test(fips)) continue;
      let set = zipPrefixesByFips.get(fips);
      if (!set) {
        set = new Set<string>();
        zipPrefixesByFips.set(fips, set);
      }
      set.add(prefix3);
    }
  }

  const counties: CountyMailExposureRow[] = [];
  for (const r of rtoRows) {
    const abbr = str(r.State_Abbr).toUpperCase();
    const fips = str(r.county_fips_2022).padStart(5, '0');
    if (!is50StateOrDc(store, abbr) || !/^\d{5}$/.test(fips)) continue;
    const distanceMiles = cleanNumeric(r.res_weighted_dist_to_hub_miles);
    const rtoShare = cleanNumeric(r.rto_gt50mi_res_share, { maxRate: 1 });
    if (distanceMiles === null || rtoShare === null) continue;

    const rec = store.countyYearMap.get(`${store.latestYear}:${fips}`);
    const mailBallotShare =
      rec?.mailRet !== null &&
      rec?.mailRet !== undefined &&
      rec?.turnoutTot !== null &&
      rec?.turnoutTot !== undefined &&
      rec.turnoutTot > 0
        ? Math.min(1, Math.max(0, rec.mailRet / rec.turnoutTot))
        : 0;
    const hasDropboxAccess = Boolean((rec?.dropboxes ?? 0) > 0 || (rec?.dropboxShare ?? 0) > 0);
    const lateRejectionRate =
      rec?.mailRejLate !== null &&
      rec?.mailRejLate !== undefined &&
      rec?.mailRet !== null &&
      rec?.mailRet !== undefined &&
      rec.mailRet > 0
        ? Math.min(1, rec.mailRejLate / rec.mailRet)
        : null;
    const signatureMismatchRate =
      rec?.mailRejMismatch !== null &&
      rec?.mailRejMismatch !== undefined &&
      rec?.mailRet !== null &&
      rec?.mailRet !== undefined &&
      rec.mailRet > 0
        ? Math.min(1, rec.mailRejMismatch / rec.mailRet)
        : null;

    counties.push({
      countyFips: fips,
      countyName: store.countiesByFips.get(fips)?.name ?? str(r.county_name) ?? fips,
      stateAbbr: abbr,
      zipPrefixes: [...(zipPrefixesByFips.get(fips) ?? [])].sort(),
      distanceMiles,
      rtoGt50MiShare: rtoShare,
      mailBallotShare,
      hasDropboxAccess,
      deadlineRule: deadlines.get(abbr) ?? 'receipt',
      lateRejectionRate,
      signatureMismatchRate,
      mailReturned: rec?.mailRet ?? null,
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
  let upstreamSuppressedGroupCount = 0;

  for (const r of ncRows) {
    const yr = intOrNull(r.Year);
    if (!chosenNcYear || yr !== chosenNcYear) continue;
    if (boolVal(r.k_suppressed) === true || str(r.race) === 'ALL_SUPPRESSED') {
      upstreamSuppressedGroupCount += 1;
      continue;
    }
    const race = str(r.race);
    const ethnicity = str(r.ethnicity) || 'ALL';
    if (!race) continue;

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
      countyFips: str(r.county_fips_2022).padStart(5, '0'),
      countyName: str(r.county_name) || str(r.county_fips_2022),
      mailChannel: str(r.mail_channel) || 'domestic_mail',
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

  if (counties.length === 0 && ncRaceRows.length === 0) return null;
  return {
    year: store.latestYear,
    fixRule: compareFixRules(store),
    counties,
    ncRaceRows,
    ncElectionYear: chosenNcYear,
    upstreamSuppressedGroupCount,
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

type NoticeField = 'regist_tot' | 'confnotc_tot' | 'confnotc_unret' | 'remov_moved';
const TRACKED_NOTICE_FIELDS: readonly NoticeField[] = [
  'regist_tot',
  'confnotc_tot',
  'confnotc_unret',
  'remov_moved',
];

const patternCovers = (pattern: string, col: string) =>
  pattern.endsWith('*') ? col.startsWith(pattern.slice(0, -1)) : pattern === col;

interface CorrectionBlankIndex {
  readonly rowByFips: Map<string, Set<NoticeField>>;
  readonly rowByName: Map<string, Set<NoticeField>>;
  readonly countyTotal: Map<string, Set<NoticeField>>;
  readonly stateTotal: Map<string, Set<NoticeField>>;
}

function buildCorrectionBlankIndex(
  corrections: readonly Record<string, string>[],
): CorrectionBlankIndex {
  const rowByFips = new Map<string, Set<NoticeField>>();
  const rowByName = new Map<string, Set<NoticeField>>();
  const countyTotal = new Map<string, Set<NoticeField>>();
  const stateTotal = new Map<string, Set<NoticeField>>();

  const add = (map: Map<string, Set<NoticeField>>, key: string, fields: readonly NoticeField[]) => {
    let set = map.get(key);
    if (!set) {
      set = new Set<NoticeField>();
      map.set(key, set);
    }
    for (const f of fields) set.add(f);
  };

  for (const c of corrections) {
    if (str(c.action) !== 'blank') continue;
    const yr = Number(c.Year);
    if (yr !== 2020 && yr !== 2024) continue;
    const st = str(c.State_Abbr).toUpperCase();
    if (!st) continue;
    const patterns = str(c.columns)
      .split(';')
      .map((s) => s.trim())
      .filter(Boolean);
    const matched = TRACKED_NOTICE_FIELDS.filter((f) => patterns.some((p) => patternCovers(p, f)));
    if (matched.length === 0) continue;

    const level = str(c.level);
    if (level === 'state_total') {
      add(stateTotal, `${yr}:${st}`, matched);
    } else if (level === 'county_total') {
      const geo = str(c.canonical_geo_id).replace(/\D/g, '').slice(0, 5);
      if (geo.length === 5) add(countyTotal, `${yr}:${st}:${geo}`, matched);
    } else if (level === 'row') {
      const fips = str(c.FIPSCode).trim();
      const name = str(c.Jurisdiction_Name).trim().toUpperCase();
      if (fips) add(rowByFips, `${yr}:${st}:${fips}`, matched);
      if (name) add(rowByName, `${yr}:${st}:${name}`, matched);
    }
  }
  return { rowByFips, rowByName, countyTotal, stateTotal };
}

function isFieldBlanked(
  idx: CorrectionBlankIndex,
  year: 2020 | 2024,
  stateAbbr: string,
  rawFips: string,
  rawName: string,
  field: NoticeField,
): boolean {
  if (rawFips && idx.rowByFips.get(`${year}:${stateAbbr}:${rawFips}`)?.has(field)) return true;
  if (rawName && idx.rowByName.get(`${year}:${stateAbbr}:${rawName.toUpperCase()}`)?.has(field)) return true;
  const fips5 = rawFips.replace(/\D/g, '').slice(0, 5);
  if (fips5.length === 5 && idx.countyTotal.get(`${year}:${stateAbbr}:${fips5}`)?.has(field)) return true;
  return false;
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
  const tsCols = [
    'Year', 'State_Abbr', 'FIPSCode', 'Jurisdiction_Name',
    'regist_tot', 'confnotc_tot', 'confnotc_unret', 'remov_moved',
  ];
  const [ts2020, ts2024] = await Promise.all([
    loadOptional<Row>('timeseries', tsCols, { year: 2020 }),
    loadOptional<Row>('timeseries', tsCols, { year: 2024 }),
  ]);
  const tsRows = [...ts2020, ...ts2024];
  if (tsRows.length === 0) return null;

  const blanks = buildCorrectionBlankIndex(loadCorrectionsFn());

  const agg = new Map<
    string,
    {
      year: 2020 | 2024;
      stateAbbr: string;
      pairedRegisteredVoters: number;
      pairedConfnotcTot: number;
      hasPairedTot: boolean;
      cleanConfnotcUnret: number;
      hasCleanUnret: boolean;
      movedRemovals: number;
      hasMoved: boolean;
      impossibleCounties: ImpossibleCountyNoticeFiling[];
    }
  >();

  for (const r of tsRows) {
    const yr = Number(r.Year);
    if (yr !== 2020 && yr !== 2024) continue;
    const abbr = str(r.State_Abbr).toUpperCase();
    if (!is50StateOrDc(store, abbr)) continue;

    const rawFips = str(r.FIPSCode).trim();
    const rawName = str(r.Jurisdiction_Name).trim();
    const rawTot = cleanNumeric(r.confnotc_tot);
    const rawUnret = cleanNumeric(r.confnotc_unret);

    const reg = isFieldBlanked(blanks, yr, abbr, rawFips, rawName, 'regist_tot')
      ? null
      : cleanNumeric(r.regist_tot);
    const tot = isFieldBlanked(blanks, yr, abbr, rawFips, rawName, 'confnotc_tot') ? null : rawTot;
    const unret = isFieldBlanked(blanks, yr, abbr, rawFips, rawName, 'confnotc_unret') ? null : rawUnret;
    const moved = isFieldBlanked(blanks, yr, abbr, rawFips, rawName, 'remov_moved')
      ? null
      : cleanNumeric(r.remov_moved);

    const key = `${yr}:${abbr}`;
    const entry = agg.get(key) ?? {
      year: yr,
      stateAbbr: abbr,
      pairedRegisteredVoters: 0,
      pairedConfnotcTot: 0,
      hasPairedTot: false,
      cleanConfnotcUnret: 0,
      hasCleanUnret: false,
      movedRemovals: 0,
      hasMoved: false,
      impossibleCounties: [],
    };

    // Strict paired numerator/denominator: only sum regist_tot on offices reporting valid confnotc_tot.
    if (reg !== null && reg > 0 && tot !== null && tot >= 0) {
      entry.pairedRegisteredVoters += reg;
      entry.pairedConfnotcTot += tot;
      entry.hasPairedTot = true;
    }

    // Rule 1 + Rule 3: detect impossible filings from as-filed counts (before corrections blanking)
    // so as-filed evidence stays visible in `impossibleCounties`, while excluding them from totals.
    const isAsFiledImpossible = rawTot !== null && rawUnret !== null && rawUnret > rawTot;
    if (isAsFiledImpossible) {
      const fipsDigits = rawFips.replace(/\D/g, '');
      entry.impossibleCounties.push({
        countyFips: fipsDigits.length >= 5 ? fipsDigits.slice(0, 5) : `${abbr}_OFFICE`,
        countyName: rawName || fipsDigits || abbr,
        filedUnreturned: Math.round(rawUnret),
        filedTotalSent: Math.round(rawTot),
      });
    } else if (unret !== null && unret >= 0 && tot !== null && tot >= 0) {
      entry.cleanConfnotcUnret += unret;
      entry.hasCleanUnret = true;
    }

    if (moved !== null && moved >= 0) {
      entry.movedRemovals += moved;
      entry.hasMoved = true;
    }
    agg.set(key, entry);
  }

  const rows: EricNoticeStateRow[] = [];
  const stateUsable = (yr: 2020 | 2024, abbr: string): boolean => {
    const stateBlank = blanks.stateTotal.get(`${yr}:${abbr}`);
    if (stateBlank?.has('regist_tot') || stateBlank?.has('confnotc_tot')) return false;
    const e = agg.get(`${yr}:${abbr}`);
    return Boolean(e && e.hasPairedTot && e.pairedRegisteredVoters > 0);
  };

  const statesWithBothYears = new Set(
    [...agg.values()]
      .filter((e) => e.year === 2024 && stateUsable(2024, e.stateAbbr) && stateUsable(2020, e.stateAbbr))
      .map((e) => e.stateAbbr),
  );

  for (const abbr of [...statesWithBothYears].sort()) {
    const ericGroup = classifyEricGroup(store, abbr);
    const stateName = store.statesByAbbr.get(abbr)?.name ?? abbr;
    for (const yr of [2020, 2024] as const) {
      const e = agg.get(`${yr}:${abbr}`)!;
      const stateBlank = blanks.stateTotal.get(`${yr}:${abbr}`);
      const unretBlanked = stateBlank?.has('confnotc_unret') === true;
      const movedBlanked = stateBlank?.has('remov_moved') === true;
      rows.push({
        year: yr,
        stateAbbr: abbr,
        stateName,
        ericGroup,
        registeredVoters: Math.round(e.pairedRegisteredVoters),
        confnotcTot: e.hasPairedTot ? Math.round(e.pairedConfnotcTot) : null,
        confnotcUnret: !unretBlanked && e.hasCleanUnret ? Math.round(e.cleanConfnotcUnret) : null,
        movedRemovals: !movedBlanked && e.hasMoved ? Math.round(e.movedRemovals) : null,
        ...(e.impossibleCounties.length > 0 ? { impossibleCounties: e.impossibleCounties } : {}),
      });
    }
  }

  if (rows.length === 0) return null;
  return { rows, hideOhio: false };
}

function formatVendorAsFiledName(vendorParent: string, vendorCanonical: string, isRebrand: boolean): string {
  if (/dominion|liberty vote/i.test(`${vendorParent} ${vendorCanonical}`)) {
    return isRebrand ? 'Dominion, listed as Liberty Vote' : 'Dominion Voting Systems';
  }
  return vendorParent;
}

/** Builds the strictly separated Cash-vs-Ceiling archival Vendor Ledger payload for `/topics/money`. */
export function buildTopicVendorLedgerPayload(
  store: CoreStore,
  money: MoneyTables,
): TopicVendorLedgerPayload | null {
  const grouped = new Map<string, VendorPaymentInputRow & { amountUsd: number; isLibertyVoteRebrand?: boolean }>();
  const portals = new Set<string>();

  for (const r of money.allVendorRows) {
    const basis = str(r.award_or_paid_basis);
    if (basis !== 'cash_disbursement' && basis !== 'contract_ceiling_award') continue;
    const amount = cleanNumeric(r.award_or_paid_usd);
    const year = intOrNull(r.Year);
    const payer = str(r.jurisdiction_name);
    const stateAbbr = str(r.State_Abbr).toUpperCase();
    const vendorParent = str(r.vendor_parent_lineage);
    if (amount === null || amount <= 0 || !year || !payer || !stateAbbr || !vendorParent) continue;

    const vendorCanonical = str(r.vendor_canonical) || vendorParent;
    const isRebrand = boolVal(r.rebrand_post_oct2025_flag) === true;
    const vendorName = formatVendorAsFiledName(vendorParent, vendorCanonical, isRebrand);
    const portal = str(r.source_portal);
    portals.add(portal || `${stateAbbr}|${payer.toLowerCase()}`);
    const rawFips = str(r.county_fips_2022).replace(/\D/g, '');
    const countyFips = rawFips.length === 5 ? rawFips : null;

    // Keep pre- and post-Oct 2025 rebrand entries distinct as filed (matching LIBERTY_VOTE_REBRAND_FOOTNOTE).
    const key = `${year}|${stateAbbr}|${payer}|${vendorCanonical}|${isRebrand ? 'rebrand' : 'orig'}|${basis}`;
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
        canonicalCompany: vendorParent,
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
    // Only link SpicyGov court-opinion entities for genuine CourtListener opinion IDs;
    // use validated https:// source_url for other case trackers so no broken entity URLs are emitted.
    const href = uid.startsWith('courtlistener:')
      ? buildCourtCaseUrl(uid)
      : validateHttpsUrl(str(c.source_url));
    if (!href) continue;
    const title = str(c.case_name) || str(c.case_parties) || uid;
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
    portalCount: Math.max(VENDOR_LEDGER_PORTAL_COUNT, portals.size),
    grantLinks,
    courtCases,
  };
}

/**
 * Shared money loaders and dark-gold topic panel builders carved cleanly out of `topic-pages.ts`
 * so `topic-pages.ts` stays well below the 1,000-line god-file threshold (`CODE_STYLE.md#7`).
 */
import { INCONSISTENT } from '../inconsistent.js';
import { countyPath } from '../places.js';
import { cleanNumeric, formatMeasureValue } from './analytics.js';
import { boolVal, is50StateOrDc, str, type CoreStore } from './core-store.js';
import { capitalize, countOf, joinWords } from './narrative.js';
import { loadOptionalParquetTable, loadParquetTable } from './sources.js';
import type { DataPanel } from './types.js';

export type Row = Record<string, any>;

const n = (v: number) => Math.round(v).toLocaleString('en-US');
const pct = (v: number | null) => formatMeasureValue(v, 'percent');
const MAX_ROWS = 10;
const statePath = (abbr: string) => `/places/${abbr.toLowerCase()}`;
const nameOf = (store: CoreStore, abbr: string) => store.statesByAbbr.get(abbr)?.name ?? abbr;

export interface MoneyTables {
  readonly payments: Row[];
  readonly ceilings: Row[];
  readonly allVendorRows: Row[];
  readonly grants: Row[];
}

export async function loadMoney(): Promise<MoneyTables> {
  // Older releases omit the payee spelling, portal or identifiers. Never infer an ID from a name.
  const optionalColumns = [
    'county_fips_2022', 'source_portal', 'source_url', 'source_portal_url',
    'vendor_raw', 'vendor_canonical', 'rebrand_post_oct2025_flag',
    'vendor_entity_id', 'entity_id', 'vendor_ein', 'ein', 'vendor_uei', 'uei',
  ];
  const [vendor, grants] = await Promise.all([
    loadParquetTable<Row>(
      'election-vendor-checkbooks',
      ['Year', 'State_Abbr', 'jurisdiction_name', 'vendor_parent_lineage', 'award_or_paid_basis', 'award_or_paid_usd', ...optionalColumns],
      { optionalColumns },
    ),
    loadParquetTable<Row>(
      'irs-990-election-grants-2021-2025',
      [
        'funder_name',
        'funder_ein',
        'recipient_ein',
        'recipient_name',
        'tax_year',
        'total_grant_usd',
        'is_government_grantee',
      ],
      { optionalColumns: ['funder_ein'] },
    ),
  ]);
  const payments = vendor.filter((r) => r.award_or_paid_basis === 'cash_disbursement');
  const ceilings = vendor.filter((r) => r.award_or_paid_basis === 'contract_ceiling_award');
  return {
    // A contract's ceiling is not money spent, so cash payments and ceilings stay strictly separate.
    payments,
    ceilings,
    allVendorRows: [...payments, ...ceilings],
    grants: grants.filter((r) => boolVal(r.is_government_grantee) === true),
  };
}

/** An office can get more than one grant in a year. */
export const officesGranted = (rows: Row[]) =>
  new Set(rows.map((r) => str(r.recipient_ein) || str(r.recipient_name))).size;

export function groupSum<T>(
  rows: T[],
  key: (r: T) => string,
  value: (r: T) => number | null,
): Array<{ key: string; sum: number; rows: T[] }> {
  const groups = new Map<string, { key: string; sum: number; rows: T[] }>();
  for (const r of rows) {
    const k = key(r);
    if (!k) continue;
    const g = groups.get(k) ?? { key: k, sum: 0, rows: [] };
    g.sum += value(r) ?? 0;
    g.rows.push(r);
    groups.set(k, g);
  }
  return [...groups.values()].sort((a, b) => b.sum - a.sum);
}

const DRE_STATUS_LABELS: ReadonlyArray<[key: string, label: string]> = [
  ['agree_no_paperless_dre', 'Both say paper record used'],
  ['agree_paperless_dre', 'Both say no paper record'],
  ['eavs_missing', 'Left blank in federal survey'],
  ['verifier_unmatched', 'No Verified Voting match'],
  ['verifier_only_paperless_dre', 'Verified Voting only (no paper)'],
  ['eavs_only_paperless_dre', 'Federal survey only (no paper)'],
];

/** Washoe County's three ways of counting the same ballots, and the groups of each, in the order to show them. */
const WASHOE_GROUPS: Record<string, { label: string; groups: Record<string, string> }> = {
  cure_status: {
    label: 'Signature problem',
    groups: { CURED: 'Fixed', CURE_NEEDED: 'Not fixed', NONE: 'None on record' },
  },
  transit_bucket: {
    label: 'Days from mailing to return',
    groups: {
      '0_3_days': 'Up to 3 days',
      '4_7_days': '4 to 7 days',
      '8_14_days': '8 to 14 days',
      '15_30_days': '15 to 30 days',
      '31_plus_days': 'More than 30 days',
      negative_date_order: 'Returned before it was mailed, so a date is wrong',
      missing_mail_or_return_date: 'Not returned, or a date is missing',
    },
  },
  uocava_flag: {
    label: 'Voter in the military or overseas',
    groups: { true: 'Yes', false: 'No', unknown: 'Not recorded' },
  },
};

/** Maine's codes, read as `answers/tables/mail_ballots_by_status.sql` reads them. */
const MAINE_STATUS: Record<string, string> = {
  ACT: 'Accepted (ACT)',
  ACU: 'Accepted after a problem was fixed (ACU)',
  ACH: 'Accepted, challenged (ACH)',
  RNC: 'Returned, not fixed or counted (RNC)',
  REJ: 'Rejected or replaced (REJ)',
};

/**
 * In these rows of the mail ballot table, a blank returned count is one we hide ourselves
 * (`answers/tables/mail_ballot_totals.sql`).
 */
const NO_REJECTED_COUNT_DATASETS = new Set(['nv_washoe_mail_k11_2026_general']);
const isPanelHidden = (r: Row) =>
  ['ballot_level_panel', 'county_k11_aggregate'].includes(str(r.source_granularity));
const returnedBlankIsHidden = (r: Row) =>
  isPanelHidden(r) || str(r.source_dataset_id).startsWith('pa_dos_mail_summary');
/**
 * `pa_dos_mail_summary` never reports rejected ballots (`CAST(NULL AS DOUBLE)`),
 * `nv_washoe_mail_k11_2026_general` omits rejected counts upstream (`wording.json`,
 * `answers/tables/mail_ballots_by_status.sql`), and in `ballot_level_panel` /
 * `county_k11_aggregate`, `returned` and `rejected` share `hidden_outcome` / `hide_outcome`:
 * if `returned` is present on a row, a blank `rejected` count was not hidden with it.
 */
const rejectedBlankIsHidden = (r: Row, returned: number | null) =>
  isPanelHidden(r) &&
  !NO_REJECTED_COUNT_DATASETS.has(str(r.source_dataset_id)) &&
  !str(r.source_dataset_id).startsWith('pa_dos_mail_summary') &&
  returned === null;

const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
const HIDDEN_GROUP_LABEL = 'Small groups, put together';
/** Not "under 11": a large group is hidden too where it would give a small one away. */
const HIDDEN_CELL = { text: 'Hidden', missing: true as const };
const INCONSISTENT_CELL = { text: INCONSISTENT, missing: true as const };
const NOT_SAID_CELL = { text: 'Not given', missing: true as const };
const CANNOT_CALC_CELL = { text: 'Cannot calculate', missing: true as const };

function latestIsoSnapshot(rows: readonly Row[], year: number): string | undefined {
  return rows
    .filter((r) => cleanNumeric(r.Year) === year)
    .map((r) => str(r.snapshot_date))
    .filter((d) => ISO_DATE_RE.test(d))
    .sort()
    .at(-1);
}

function plainCohortLabel(raw: unknown): string {
  const value = str(raw);
  if (!value) return 'Not recorded';
  return value.toUpperCase() === 'ALL_SUPPRESSED' ? HIDDEN_GROUP_LABEL : value;
}

function pickWashoeElection(rows: readonly Row[], year: number): string | undefined {
  const ids = [
    ...new Set(
      rows
        .filter((r) => cleanNumeric(r.Year) === year)
        .map((r) => str(r.election_id))
        .filter(Boolean),
    ),
  ].sort();
  if (ids.length === 0) return undefined;
  const canonical = `${year}_general`;
  const exactGeneral = ids.find((id) => id.toLowerCase() === canonical);
  if (exactGeneral) return exactGeneral;
  const general = ids.filter((id) => /general/i.test(id)).at(-1);
  return general ?? ids.at(-1);
}

function plainWashoeElectionLabel(electionId: string | undefined, year: number): string {
  if (!electionId) return String(year);
  if (/general/i.test(electionId)) return `${year} general`;
  if (/primary/i.test(electionId)) return `${year} primary`;
  if (/special/i.test(electionId)) return `${year} special`;
  if (/runoff/i.test(electionId)) return `${year} runoff`;
  return String(year);
}

export type OptionalPanelLoader = (tableName: string, columns?: string[]) => Promise<Row[]>;

interface MailCounts {
  returned: number;
  counted: number;
  rejected: number;
  hiddenReturned: boolean;
  hiddenRejected: boolean;
  missingReturned: boolean;
  missingCounted: boolean;
  missingRejected: boolean;
  badIdentity: number;
  counties: Set<string>;
}

interface StateMail extends MailCounts {
  abbr: string;
  year: number;
  channels: Set<string>;
  byChannel: Map<string, MailCounts>;
}

const MAIL_CHANNEL_SUFFIX: Readonly<Record<string, string>> = {
  uocava_mail: 'military and overseas',
  domestic_mail: 'without military and overseas',
  mail_combined_unsplit: 'all mail',
  electronic_accessible_other: 'electronic/accessible delivery (statutory subset)',
};

const SINGLE_CHANNEL_LABEL: Readonly<Record<string, string>> = {
  mail_combined_unsplit: 'Mail and drop box combined',
  uocava_mail: 'Military and overseas only',
  domestic_mail: 'Mail only (drop box separated)',
  electronic_accessible_other: 'Electronic/accessible delivery (statutory subset, not all mail)',
};

const mailChannelSuffix = (channel: string) => MAIL_CHANNEL_SUFFIX[channel] ?? channel.replace(/_/g, ' ');

function describeMailChannels(channels: ReadonlySet<string>): string {
  if (channels.size === 1) {
    const only = [...channels][0]!;
    return SINGLE_CHANNEL_LABEL[only] ?? only.replace(/_/g, ' ');
  }
  if (channels.has('mail_combined_unsplit')) return 'Mail and drop box combined';
  if (channels.has('uocava_mail')) return 'Mail incl. military/overseas; drop box separated';
  if (channels.has('domestic_mail') && channels.has('electronic_accessible_other')) {
    return 'Mail and electronic/accessible; drop box separated';
  }
  if (channels.has('electronic_accessible_other')) return 'Electronic and accessible only';
  return 'Mail only (drop box separated)';
}

function emptyMailCounts(): MailCounts {
  return {
    returned: 0,
    counted: 0,
    rejected: 0,
    hiddenReturned: false,
    hiddenRejected: false,
    missingReturned: false,
    missingCounted: false,
    missingRejected: false,
    badIdentity: 0,
    counties: new Set<string>(),
  };
}

function addFunnelRow(target: MailCounts, r: Row): void {
  const returned = cleanNumeric(r.stage_4_returned, { allowNegative: true });
  const counted = cleanNumeric(r.stage_7_counted, { allowNegative: true });
  const rej = cleanNumeric(r.stage_8_rejected_total, { allowNegative: true });
  const invalid =
    boolVal(r.funnel_identity_ok) !== true ||
    (returned !== null && returned < 0) ||
    (counted !== null && counted < 0) ||
    (rej !== null && rej < 0) ||
    (returned !== null && (counted ?? 0) + (rej ?? 0) > returned);
  if (invalid) {
    target.badIdentity += 1;
  } else {
    if (returned === null) {
      if (returnedBlankIsHidden(r)) target.hiddenReturned = true;
      else target.missingReturned = true;
    } else target.returned += returned;
    if (counted === null) target.missingCounted = true;
    else target.counted += counted;
    if (rej === null) {
      if (rejectedBlankIsHidden(r, returned)) target.hiddenRejected = true;
      else target.missingRejected = true;
    } else target.rejected += rej;
  }
  const fips = str(r.county_fips_2022);
  if (fips) target.counties.add(fips);
}

function isBadStateTotal(t: Row): boolean {
  const returned = cleanNumeric(t.ballots_returned, { allowNegative: true });
  const counted = cleanNumeric(t.ballots_counted, { allowNegative: true });
  const rejected = cleanNumeric(t.ballots_rejected, { allowNegative: true });
  return (
    boolVal(t.counts_fit) !== true ||
    (returned !== null && returned < 0) ||
    (counted !== null && counted < 0) ||
    (rejected !== null && rejected < 0) ||
    (returned !== null && (counted ?? 0) + (rejected ?? 0) > returned)
  );
}

export async function darkGoldMailPanels(
  store: CoreStore,
  loadOptional: OptionalPanelLoader = loadOptionalParquetTable,
): Promise<DataPanel[]> {
  const [funnel, stateTotals, spm, rto, meCohorts, washoe] = await Promise.all([
    loadOptional('mail-lifecycle-funnel-7state', [
      'Year',
      'election_id',
      'State_Abbr',
      'county_fips_2022',
      'mail_channel',
      'source_granularity',
      'source_dataset_id',
      'stage_4_returned',
      'stage_7_counted',
      'stage_8_rejected_total',
      'funnel_identity_ok',
    ]),
    loadOptional('mail-ballot-state-totals', [
      'Year',
      'election_id',
      'State_Abbr',
      'mail_channel',
      'counts_fit',
      'ballots_returned',
      'ballots_counted',
      'ballots_rejected',
    ]),
    loadOptional('usps-spm-county-rollup', [
      'Year',
      'county_fips_2022',
      'mail_class',
      'weighted_on_time_pct',
      'weighted_avg_days_to_deliver',
      'native_zcta3_weight_share',
    ]),
    loadOptional('usps-rto-county-exposure-2026', [
      'State_Abbr',
      'rto_gt50mi_res_share',
      'is_rto_gt50mi_majority_county',
      'rto_postmark_lag_risk_tier',
    ]),
    loadOptional('me-absentee-panel-cohorts', [
      'Year',
      'State_Abbr',
      'county_fips_2022',
      'snapshot_date',
      'cohort_view',
      'ballot_status',
      'panel_ballot_records',
      'k_suppressed',
      'gold_overlap_guard',
    ]),
    loadOptional('nv-washoe-mail-cure-transit', [
      'Year',
      'State_Abbr',
      'county_fips_2022',
      'election_id',
      'metric_kind',
      'metric_value',
      'ballot_records',
      'k_suppressed',
    ]),
  ]);

  const panels: DataPanel[] = [];

  if (funnel.length > 0) {
    const chosenElection = new Map<string, { year: number; electionId: string }>();
    const isCanonicalGeneral = (eid: string, yr: number) => eid === `${yr}_general`;
    for (const r of funnel) {
      const abbr = str(r.State_Abbr).toUpperCase();
      const yr = cleanNumeric(r.Year);
      const eid = str(r.election_id);
      if (!abbr || !yr || !eid.includes('general')) continue;
      const cur = chosenElection.get(abbr);
      const wins =
        !cur ||
        yr > cur.year ||
        (yr === cur.year &&
          ((isCanonicalGeneral(eid, yr) && !isCanonicalGeneral(cur.electionId, cur.year)) ||
            (isCanonicalGeneral(eid, yr) === isCanonicalGeneral(cur.electionId, cur.year) &&
              eid > cur.electionId)));
      if (wins) chosenElection.set(abbr, { year: yr, electionId: eid });
    }
    const byState = new Map<string, StateMail>();
    for (const r of funnel) {
      const abbr = str(r.State_Abbr).toUpperCase();
      const chosen = chosenElection.get(abbr);
      if (!chosen || str(r.election_id) !== chosen.electionId || cleanNumeric(r.Year) !== chosen.year) continue;
      const target = byState.get(abbr) ?? {
        ...emptyMailCounts(),
        abbr,
        year: chosen.year,
        channels: new Set<string>(),
        byChannel: new Map<string, MailCounts>(),
      };
      addFunnelRow(target, r);
      const ch = str(r.mail_channel);
      if (ch) {
        target.channels.add(ch);
        const chAgg = target.byChannel.get(ch) ?? emptyMailCounts();
        addFunnelRow(chAgg, r);
        target.byChannel.set(ch, chAgg);
      }
      byState.set(abbr, target);
    }
    // Counties that we hide don't add up to the state. Its own totals then take their place, one for each kind of mail ballot.
    const withStateTotals = (s: StateMail): (StateMail & { kind?: string })[] => {
      const own = stateTotals.filter(
        (t) =>
          str(t.State_Abbr).toUpperCase() === s.abbr &&
          cleanNumeric(t.Year) === s.year &&
          str(t.election_id) === chosenElection.get(s.abbr)!.electionId,
      );
      if (own.length === 0) return [s];

      const ownByChannel = new Map<string, Row>();
      const duplicateChannel = new Set<string>();
      let blankChannelBad = false;
      for (const t of own) {
        const ch = str(t.mail_channel);
        if (!ch) {
          blankChannelBad = true;
          continue;
        }
        if (ownByChannel.has(ch)) duplicateChannel.add(ch);
        else ownByChannel.set(ch, t);
      }

      const rowBad = (ch: string, t: Row) => duplicateChannel.has(ch) || isBadStateTotal(t);
      const anyOwnBad = blankChannelBad || [...ownByChannel.entries()].some(([ch, t]) => rowBad(ch, t));

      if (s.badIdentity > 0 || !(s.hiddenReturned || s.hiddenRejected) || blankChannelBad) {
        return anyOwnBad ? [{ ...s, badIdentity: s.badIdentity + 1 }] : [s];
      }

      const hasValidVisible = [...ownByChannel.entries()].some(([ch, t]) => {
        if (rowBad(ch, t)) return false;
        const ret = cleanNumeric(t.ballots_returned);
        return ret !== null && ret > 0;
      });
      if (!hasValidVisible) {
        return anyOwnBad ? [{ ...s, badIdentity: s.badIdentity + 1 }] : [s];
      }

      const unionChannels = [...new Set([...s.byChannel.keys(), ...ownByChannel.keys()])];
      const needsKind = unionChannels.length > 1;
      return unionChannels.map((channel) => {
        const ch = s.byChannel.get(channel);
        const t = ownByChannel.get(channel);
        const kind = needsKind ? mailChannelSuffix(channel) : undefined;
        if (!t) {
          const fallback = ch ?? emptyMailCounts();
          return {
            ...s,
            ...fallback,
            counties: s.counties,
            kind,
            channels: new Set([channel]),
          };
        }
        const bad = (ch?.badIdentity ?? 0) + (rowBad(channel, t) ? 1 : 0);
        const returned = cleanNumeric(t.ballots_returned, { allowNegative: true });
        const counted = cleanNumeric(t.ballots_counted, { allowNegative: true });
        const rejected = cleanNumeric(t.ballots_rejected, { allowNegative: true });
        const missingReturned = returned === null && (ch?.missingReturned ?? false);
        const hiddenReturned = returned === null && ((ch?.hiddenReturned ?? true) || !(ch?.missingReturned ?? false));
        const missingRejected = rejected === null && (ch?.missingRejected ?? false);
        const hiddenRejected =
          rejected === null && ((ch?.hiddenRejected ?? false) || !(ch?.missingRejected ?? false));
        return {
          ...s,
          kind,
          channels: new Set([channel]),
          returned: returned ?? 0,
          counted: counted ?? 0,
          rejected: rejected ?? 0,
          hiddenReturned,
          hiddenRejected,
          missingReturned,
          missingCounted: counted === null,
          missingRejected,
          badIdentity: bad,
        };
      });
    };
    const rows = [...byState.values()]
      .flatMap(withStateTotals)
      .filter((s) => s.badIdentity > 0 || s.hiddenReturned || s.hiddenRejected || s.missingReturned || s.returned > 0)
      .map((s) => {
        // Only one county of the state is in the file (Washoe in Nevada), so its numbers aren't the state's.
        const isCounty = s.counties.size === 1;
        const county = isCounty ? store.countiesByFips.get([...s.counties][0]!) : undefined;
        // No ballot is listed as rejected, and some that came back weren't counted (or counted is missing): the file doesn't say.
        const unexplainedZeroRejected =
          !s.hiddenReturned &&
          !s.missingReturned &&
          !s.hiddenRejected &&
          !s.missingRejected &&
          s.rejected === 0 &&
          (s.missingCounted || s.counted < s.returned);
        const rejectedKnown =
          !s.hiddenRejected &&
          !s.missingRejected &&
          !s.hiddenReturned &&
          !s.missingReturned &&
          !unexplainedZeroRejected;
        return {
          ...s,
          name: `${isCounty ? `${county?.name ?? 'One county'}, ` : ''}${nameOf(store, s.abbr)}${s.kind ? ` (${s.kind})` : ''}`,
          to: county ? countyPath(s.abbr, county.fips) : statePath(s.abbr),
          isCounty,
          unexplainedZeroRejected,
          rejectedKnown,
          rate:
            s.badIdentity === 0 && rejectedKnown && s.returned > 0
              ? s.rejected / s.returned
              : null,
        };
      })
      .sort((a, b) => (b.rate ?? -1) - (a.rate ?? -1));
    const stateCount = new Set(rows.filter((s) => !s.isCounty).map((s) => s.abbr)).size;
    const places = [
      ...(stateCount > 0 ? [countOf(stateCount, 'state')] : []),
      ...rows.filter((s) => s.isCounty).map((s) => s.name),
    ].join(' and ');
    const withHidden = rows.filter((s) => (s.hiddenReturned || s.hiddenRejected) && s.badIdentity === 0);
    // States first, so that "Washoe County, Nevada" ends the list and its comma can't split it.
    const hiddenNames = [...withHidden.filter((s) => !s.isCounty), ...withHidden.filter((s) => s.isCounty)].map((s) => s.name);
    const hiddenNote = hiddenNames.length > 0
      ? ` We hide some counts for ${joinWords(hiddenNames)}, because they could reveal groups of 1 to 10 ballots. So we can’t give ${hiddenNames.length === 1 ? 'its total' : 'their totals'} here.`
      : '';
    const unsaid = rows
      .flatMap((s) => {
        if (s.badIdentity > 0) {
          return [` Some counts for ${s.name} conflict. The full table shows the reported counts. We left out the totals and share here.`];
        }
        if (s.missingReturned) {
          return [` The file of ${s.name} doesn’t give a complete return count.`];
        }
        if (s.missingRejected || s.unexplainedZeroRejected) {
          const gap = !s.hiddenReturned && !s.missingCounted && s.returned > s.counted
            ? ` ${n(s.returned - s.counted)} of the returned ballots there weren’t counted.`
            : '';
          return [` The file of ${s.name} doesn’t say how many were rejected.${gap}`];
        }
        return [];
      })
      .join('');
    if (rows.length > 0) {
      panels.push({
        id: 'mail-lifecycle-7state',
        eyebrow: 'State ballot files',
        heading: 'What the available mail-ballot records show',
        text: `Latest general election tracked for ${places}, showing returned ballots and rejected ballots.`,
        table: {
          columns: ['Place', 'Year', 'Returned', 'Rejected', 'Rejected share', 'What is counted'],
          rows: rows.map((s) => {
            const returnedCell = s.badIdentity
              ? INCONSISTENT_CELL
              : s.hiddenReturned
                ? HIDDEN_CELL
                : s.missingReturned
                  ? NOT_SAID_CELL
                  : { text: n(s.returned), sort: s.returned };
            const blankOutcome = s.badIdentity
              ? INCONSISTENT_CELL
              : s.hiddenRejected
                ? HIDDEN_CELL
                : s.missingRejected || s.unexplainedZeroRejected || s.missingReturned
                  ? NOT_SAID_CELL
                  : HIDDEN_CELL;
            const channelText = describeMailChannels(s.channels);
            return [
              { text: s.name, to: s.to },
              { text: String(s.year), sort: s.year },
              returnedCell,
              s.rate === null ? blankOutcome : { text: n(s.rejected), sort: s.rejected },
              s.rate === null ? CANNOT_CALC_CELL : { text: pct(s.rate), sort: s.rate },
              { text: channelText },
            ];
          }),
        },
        note: `Key: Hidden = hidden for privacy (groups of 1–10); Not given = not provided in the state file; Inconsistent = conflicting counts; Cannot calculate = missing or hidden count prevents a share.${hiddenNote}${unsaid}`,
        link: { label: 'Open the full mail-tracking table', to: '/data/mail-lifecycle-funnel-7state' },
      });
    }
  }

  if (spm.length > 0) {
    const SPM_MAIL_CLASS_LABELS: Record<string, string> = {
      election_mail: 'Election mail',
      single_piece_first_class: 'First-class letters',
    };
    const validFips = new Set(
      [...store.countiesByFips.values()].filter((c) => is50StateOrDc(store, c.stateAbbr)).map((c) => c.fips),
    );
    const grouped = new Map<
      string,
      {
        year: number;
        mailClass: string;
        onTimeSum: number;
        onTimeN: number;
        daysSum: number;
        daysN: number;
        nativeSum: number;
        nativeN: number;
      }
    >();
    for (const r of spm) {
      const yr = cleanNumeric(r.Year);
      const fips = str(r.county_fips_2022);
      const mailClass = str(r.mail_class);
      if (!yr || !mailClass || !SPM_MAIL_CLASS_LABELS[mailClass] || !validFips.has(fips)) continue;
      const key = `${yr}:${mailClass}`;
      const g = grouped.get(key) ?? {
        year: yr,
        mailClass,
        onTimeSum: 0,
        onTimeN: 0,
        daysSum: 0,
        daysN: 0,
        nativeSum: 0,
        nativeN: 0,
      };
      const ot = cleanNumeric(r.weighted_on_time_pct);
      const dy = cleanNumeric(r.weighted_avg_days_to_deliver);
      const nat = cleanNumeric(r.native_zcta3_weight_share);
      if (ot !== null) {
        g.onTimeSum += ot;
        g.onTimeN += 1;
      }
      if (dy !== null) {
        g.daysSum += dy;
        g.daysN += 1;
      }
      if (nat !== null) {
        g.nativeSum += nat;
        g.nativeN += 1;
      }
      grouped.set(key, g);
    }
    const entries = [...grouped.values()]
      .filter((g) => g.onTimeN > 0)
      .sort((a, b) => b.year - a.year || a.mailClass.localeCompare(b.mailClass));
    if (entries.length > 0) {
      panels.push({
        id: 'usps-spm-delivery',
        eyebrow: 'Postal Service weekly scores',
        heading: 'How often did election mail arrive on time?',
        text: 'County-week averages before Election Day across the 50 states and D.C., separating election mail from regular first-class letters.',
        table: {
          columns: ['Year', 'Mail type', 'On time', 'Average days', 'Share scored by ZIP area'],
          rows: entries.map((g) => {
            const onTime = g.onTimeSum / g.onTimeN;
            const days = g.daysN > 0 ? g.daysSum / g.daysN : 0;
            const nativePct = g.nativeN > 0 ? Math.round((g.nativeSum / g.nativeN) * 100) : null;
            return [
              { text: String(g.year), sort: g.year },
              { text: SPM_MAIL_CLASS_LABELS[g.mailClass]! },
              { text: `${onTime.toFixed(1)}%`, sort: onTime },
              {
                text: g.daysN > 0 ? `${days.toFixed(2)} days` : 'Not recorded',
                ...(g.daysN > 0 ? { sort: days } : { missing: true as const }),
              },
              {
                text: nativePct !== null ? `${nativePct}%` : 'Not recorded',
                ...(nativePct !== null ? { sort: nativePct } : { missing: true as const }),
              },
            ];
          }),
        },
        note: 'County figures are weighted estimates built from postal area scores. Do not compare 2024 and 2026 scores directly: in 2024 the Postal Service published whole-district scores, whereas in 2026 most scores cover smaller three-digit ZIP areas.',
        link: { label: 'Open county mail delivery scores', to: '/data/usps-spm-county-rollup' },
      });
    }
  }

  if (rto.length > 0) {
    const counties = rto.filter((r) => is50StateOrDc(store, str(r.State_Abbr)));
    const majority = counties.filter((r) => boolVal(r.is_rto_gt50mi_majority_county) === true).length;
    const bars = [
      { label: 'Most residents live more than 50 miles away', value: majority },
      { label: 'Most residents live closer', value: counties.length - majority },
    ].flatMap((b) => (b.value > 0 ? [{ ...b, formatted: countOf(b.value, 'county', 'counties') }] : []));
    if (bars.length > 0) {
      panels.push({
        id: 'usps-rto-exposure',
        eyebrow: 'Postal Service plant distances, 2026',
        heading: 'How many counties sit far from a mail processing plant?',
        text: `${n(majority)} of ${n(counties.length)} counties have most residents living more than 50 straight-line miles from a mail plant, where pickup changes can mean later postmarks.`,
        bars,
        note: 'This measures distance and who may be affected, not actual mail delays.',
        link: { label: 'Open county pickup-exposure data', to: '/data/usps-rto-county-exposure-2026' },
      });
    }
  }

  const meScoped = meCohorts.filter(
    (r) =>
      str(r.State_Abbr).toUpperCase() === 'ME' &&
      str(r.gold_overlap_guard) === 'do_not_union_with_me_absentee_summary' &&
      str(r.cohort_view) === 'county_party_status_reason',
  );
  if (meScoped.length > 0) {
    const latestYear = Math.max(...meScoped.map((r) => cleanNumeric(r.Year) ?? 0));
    const latestSnapshot = latestIsoSnapshot(meScoped, latestYear);
    const byStatus = new Map<string, { status: string; visibleRecords: number; visibleCells: number; hiddenCells: number }>();
    for (const r of meScoped) {
      if (cleanNumeric(r.Year) !== latestYear) continue;
      if (latestSnapshot && str(r.snapshot_date) !== latestSnapshot) continue;
      const code = plainCohortLabel(r.ballot_status);
      const status = MAINE_STATUS[code] ?? code;
      const g = byStatus.get(status) ?? { status, visibleRecords: 0, visibleCells: 0, hiddenCells: 0 };
      const suppressed = boolVal(r.k_suppressed) === true;
      const count = suppressed ? null : cleanNumeric(r.panel_ballot_records);
      if (suppressed || count === null) {
        g.hiddenCells += 1;
      } else {
        g.visibleRecords += count;
        g.visibleCells += 1;
      }
      byStatus.set(status, g);
    }
    const rows = [...byStatus.values()].sort((a, b) => b.visibleRecords - a.visibleRecords || b.hiddenCells - a.hiddenCells);
    if (rows.length > 0) {
      panels.push({
        id: 'me-absentee-panel-cohorts',
        eyebrow: `Maine, ${latestSnapshot ? `state file of ${latestSnapshot}` : latestYear}`,
        heading: 'What happened to absentee ballots in Maine?',
        text: 'We counted ballots by county, party, status and reason, hid the groups under 11, and added up the rest by status.',
        table: {
          columns: ['Ballot status', 'Ballots in groups we can show', 'Groups we hide'],
          rows: rows.slice(0, MAX_ROWS).map((g) => [
            { text: g.status },
            g.visibleCells > 0
              ? { text: n(g.visibleRecords), sort: g.visibleRecords }
              : HIDDEN_CELL,
            { text: n(g.hiddenCells), sort: g.hiddenCells },
          ]),
        },
        note: 'Never add these to Maine’s official county absentee totals, because both count the same ballots. We hide groups under 11, and groups that would reveal them by subtraction, to protect voters. So the ballots here are fewer than all ballots.',
        link: { label: 'Open the table on Maine’s absentee ballots', to: '/data/me-absentee-panel-cohorts' },
      });
    }
  }

  const washoeScoped = washoe.filter(
    (r) => str(r.State_Abbr).toUpperCase() === 'NV' && str(r.county_fips_2022) === '32031',
  );
  if (washoeScoped.length > 0) {
    const latestYear = Math.max(...washoeScoped.map((r) => cleanNumeric(r.Year) ?? 0));
    const latestElection = pickWashoeElection(washoeScoped, latestYear);
    const ballots = washoeScoped.filter(
      (r) => cleanNumeric(r.Year) === latestYear && (!latestElection || str(r.election_id) === latestElection),
    );
    const rows = Object.entries(WASHOE_GROUPS).flatMap(([kind, { label, groups }]) => {
      const order = Object.keys(groups);
      const place = (r: Row) => (order.indexOf(str(r.metric_value)) + 1 || order.length + 1);
      return ballots
        .filter((r) => str(r.metric_kind) === kind)
        .sort((a, b) => place(a) - place(b))
        .map((r) => {
          const count = boolVal(r.k_suppressed) === true ? null : cleanNumeric(r.ballot_records);
          return [
            { text: label },
            { text: groups[str(r.metric_value)] ?? plainCohortLabel(r.metric_value) },
            count === null ? HIDDEN_CELL : { text: n(count), sort: count },
          ];
        });
    });
    if (rows.length > 0) {
      panels.push({
        id: 'nv-washoe-mail-cure-transit',
        eyebrow: `Washoe County, Nevada, ${plainWashoeElectionLabel(latestElection, latestYear)}`,
        heading: 'Mail ballots in Washoe County: signature problems and days to come back',
        text: 'The same ballots, counted in three ways.',
        table: {
          columns: ['Counted by', 'Group', 'Ballots'],
          rows,
        },
        note: 'The days include the time a ballot spent at the voter’s home, not only in the mail. We hide groups under 11, and groups that would reveal them by subtraction, to protect voters.',
        link: { label: 'Open the table on Washoe County’s mail ballots', to: '/data/nv-washoe-mail-cure-transit' },
      });
    }
  }

  return panels;
}

export async function darkGoldVoterRollPanels(
  _store: CoreStore,
  loadOptional: OptionalPanelLoader = loadOptionalParquetTable,
): Promise<DataPanel[]> {
  const utCohorts = await loadOptional('ut-nvra-panel-cohorts', [
    'Year',
    'State_Abbr',
    'county_fips_2022',
    'snapshot_date',
    'removal_reason',
    'panel_removal_records',
    'k_suppressed',
    'gold_overlap_guard',
  ]);
  const scoped = utCohorts.filter(
    (r) =>
      str(r.State_Abbr).toUpperCase() === 'UT' &&
      str(r.gold_overlap_guard) === 'do_not_union_with_ut_nvra_monthly',
  );
  if (scoped.length === 0) return [];

  const latestYear = Math.max(...scoped.map((r) => cleanNumeric(r.Year) ?? 0));
  const latestSnapshot = latestIsoSnapshot(scoped, latestYear);
  const byReason = new Map<string, { reason: string; visibleRecords: number; visibleCells: number; hiddenCells: number }>();
  for (const r of scoped) {
    if (cleanNumeric(r.Year) !== latestYear) continue;
    if (latestSnapshot && str(r.snapshot_date) !== latestSnapshot) continue;
    const reason = plainCohortLabel(r.removal_reason);
    const g = byReason.get(reason) ?? { reason, visibleRecords: 0, visibleCells: 0, hiddenCells: 0 };
    const suppressed = boolVal(r.k_suppressed) === true;
    const count = suppressed ? null : cleanNumeric(r.panel_removal_records);
    if (suppressed || count === null) {
      g.hiddenCells += 1;
    } else {
      g.visibleRecords += count;
      g.visibleCells += 1;
    }
    byReason.set(reason, g);
  }
  const rows = [...byReason.values()]
    .sort((a, b) => b.visibleRecords - a.visibleRecords || b.hiddenCells - a.hiddenCells)
    .slice(0, MAX_ROWS);
  if (rows.length === 0) return [];

  return [
    {
      id: 'ut-nvra-panel-cohorts',
      eyebrow: `Utah, ${latestSnapshot ? `state file of ${latestSnapshot}` : latestYear}`,
      heading: 'Why were voters taken off the list in Utah?',
      text: 'We counted voters taken off the list by county and reason, hid the groups under 11, and added up the rest by reason.',
      table: {
        columns: ['Reason', 'Voters in groups we can show', 'Groups we hide'],
        rows: rows.map((g) => [
          { text: g.reason },
          g.visibleCells > 0
            ? { text: n(g.visibleRecords), sort: g.visibleRecords }
            : HIDDEN_CELL,
          { text: n(g.hiddenCells), sort: g.hiddenCells },
        ]),
      },
      note: 'Never add these to Utah’s official monthly voter-removal totals, because both count the same voters. We hide groups under 11, and groups that would reveal them by subtraction, to protect voters. So the voters here are fewer than all voters taken off.',
      link: { label: 'Open the table on Utah’s removals', to: '/data/ut-nvra-panel-cohorts' },
    },
  ];
}

export async function darkGoldMoneyPanel(store: CoreStore): Promise<DataPanel[]> {
  const budgets = await loadOptionalParquetTable<Row>('county-election-budgets-harmonized', [
    'Year',
    'State_Abbr',
    'is_preferred_source',
    'is_headline_comparable',
    'cycle4_total_spend_per_active_voter',
  ]);
  const preferred = budgets.filter(
    (r) => boolVal(r.is_preferred_source) === true && is50StateOrDc(store, str(r.State_Abbr)),
  );
  if (preferred.length === 0) return [];
  const byState = new Map<
    string,
    { abbr: string; compMinY: number; compMaxY: number; preferred: number; comparable: number; latest: boolean }
  >();
  for (const r of preferred) {
    const abbr = str(r.State_Abbr).toUpperCase();
    const yr = cleanNumeric(r.Year);
    if (!yr) continue;
    const g = byState.get(abbr) ?? {
      abbr,
      compMinY: Infinity,
      compMaxY: -Infinity,
      preferred: 0,
      comparable: 0,
      latest: false,
    };
    g.preferred += 1;
    if (
      boolVal(r.is_headline_comparable) === true &&
      cleanNumeric(r.cycle4_total_spend_per_active_voter) !== null
    ) {
      g.comparable += 1;
      g.latest ||= yr === store.latestYear;
      g.compMinY = Math.min(g.compMinY, yr);
      g.compMaxY = Math.max(g.compMaxY, yr);
    }
    byState.set(abbr, g);
  }
  const comparableStates = [...byState.values()].filter((s) => s.comparable > 0);
  const upToDate = comparableStates.filter((s) => s.latest).length;
  const rows = comparableStates
    .sort((a, b) => b.compMaxY - a.compMaxY || b.comparable - a.comparable)
    .slice(0, MAX_ROWS);
  if (rows.length === 0) return [];
  return [
    {
      id: 'county-budgets-harmonized',
      eyebrow: 'County budgets',
      heading: 'Which states have budgets we can compare?',
      text: `${capitalize(countOf(comparableStates.length, 'state'))} ${comparableStates.length === 1 ? 'has' : 'have'} county election budgets we can compare for some years, and ${upToDate} of them for the four years to ${store.latestYear}. We count each county once a year, from its best source.`,
      table: {
        columns: ['State', 'Years we can compare', 'County budgets we can compare', 'All county budgets'],
        rows: rows.map((s) => [
          { text: nameOf(store, s.abbr), to: statePath(s.abbr) },
          { text: s.compMinY === s.compMaxY ? String(s.compMinY) : `${s.compMinY}–${s.compMaxY}`, sort: s.compMaxY },
          { text: n(s.comparable), sort: s.comparable },
          { text: n(s.preferred), sort: s.preferred },
        ]),
      },
      note: 'Dollars are not adjusted for inflation. Some older budgets bundle elections with other clerk work and are excluded from comparable totals; partial and full county tiers are never added together.',
      link: { label: 'Open the full county-budget table', to: '/data/county-election-budgets-harmonized' },
    },
  ];
}

export async function darkGoldDreOfficePanel(
  store: CoreStore,
  focus: 'machines' | 'records',
): Promise<DataPanel[]> {
  const offices = await loadOptionalParquetTable<Row>('verified-voting-dre-audit-2024-jurisdiction', [
    'State_Abbr',
    'dre_agreement_status',
  ]);
  const scoped = offices.filter((r) => is50StateOrDc(store, str(r.State_Abbr)));
  if (scoped.length === 0) return [];
  if (focus === 'records') {
    const missing = scoped.filter((r) => str(r.dre_agreement_status) === 'eavs_missing').length;
    const unmatched = scoped.filter((r) => str(r.dre_agreement_status) === 'verifier_unmatched').length;
    const bars = [
      { label: 'Left blank in federal survey', value: missing, formatted: countOf(missing, 'office') },
      { label: 'No Verified Voting match', value: unmatched, formatted: countOf(unmatched, 'office') },
    ].filter((b) => b.value > 0);
    if (bars.length === 0) return [];
    return [
      {
        id: 'dre-audit-missing',
        eyebrow: 'Verified Voting cross-check, 2024',
        heading: 'Where was the equipment question missing or unmatched?',
        text: `Out of ${n(scoped.length)} local election offices checked across the federal survey and Verified Voting, some could not be compared.`,
        bars,
        note: 'A blank answer means the office did not fill in the federal survey item, not that it lacked paper records.',
        link: { label: 'Open office-by-office equipment checks', to: '/data/verified-voting-dre-audit-2024-jurisdiction' },
      },
    ];
  }
  const bars = DRE_STATUS_LABELS.map(([status, label]) => {
    const count = scoped.filter((r) => str(r.dre_agreement_status) === status).length;
    return { label, value: count, formatted: countOf(count, 'office') };
  }).filter((b) => b.value > 0);
  if (bars.length === 0) return [];
  return [
    {
      id: 'dre-audit-offices',
      eyebrow: 'Verified Voting and federal survey, 2024',
      heading: 'Office-by-office check of paperless voting machines',
      text: `Compares ${n(scoped.length)} local election offices between the federal survey and Verified Voting's independent list.`,
      bars,
      note: 'Machines used mainly for accessibility alongside paper ballots are kept separate from primary voting machines without paper records.',
      link: { label: 'Open office-by-office equipment checks', to: '/data/verified-voting-dre-audit-2024-jurisdiction' },
    },
  ];
}

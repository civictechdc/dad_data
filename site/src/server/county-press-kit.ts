/**
 * Pure functional core for verified SpicyGov / SpicyGov Congress / SE2 sister links,
 * County Press Kit citation/Markdown/CSV export, and Cash-vs-Ceiling vendor
 * ledger (dd-fiqc). Reuses Wilson CI and formula-safe CSV helpers from `analytics.ts`.
 */
import { classifyEavsSentinel, EAVS_SENTINEL_LABELS, formatMeasureValue, formatWilsonCI, toCsv, wilsonInterval } from './analytics.js';
import { DDK_CATALOG_ID, DDK_VIEWER_ORIGIN, type DdkCatalogState } from './catalog.js';
import { STATE_NAME_BY_ABBR } from '../places.js';
import { INCONSISTENT, UNUSUAL } from '../inconsistent.js';
import { plainErratum } from './errata-text.js';
import { erratumMatchesPlace, MEASURE_ERRATA_PATTERNS } from './errata-match.js';
import {
  ERRATA_PATH, INTEGRITY_HEADING, NO_NOTICES, integrityNotices, publicEvidence,
  type CountyFiling, type IntegrityNotice,
} from './press-kit-integrity.js';
import type { MeasureUnit, WilsonCI } from './types.js';

// County page order and the primary published table behind each measure.
const MAIL = 'mart-2-mail-rejection-lost-votes';
const ROLLS = 'mart-3-list-maintenance-policy';
const POLLS = 'mart-4-polling-access-voter-exp';
const COUNTY_MEASURE_TABLES: Readonly<Record<string, string>> = {
  mail_rejection_rate: MAIL,
  mail_return_rate: MAIL,
  purge_rate: ROLLS,
  nonvoting_removal_rate: ROLLS,
  voters_per_polling_place: POLLS,
  dropboxes_per_100k: POLLS,
  wait_minutes: 'polling-wait-times-mrp-county',
  voters_per_pollworker: POLLS,
  provisional_rejection_per_1k: 'mart-7-equity-disability-tribal-litigation',
  spending_per_voter: 'mart-6-governance-finance-shocks',
  reporting_score: 'transparency-scorecard-jurisdiction',
};
export const COUNTY_MEASURE_KEYS = Object.keys(COUNTY_MEASURE_TABLES);
export const COUNTY_PRESS_KIT_SOURCE_ALIASES = [...new Set(Object.values(COUNTY_MEASURE_TABLES))];

export const PRESS_KIT_SOURCE_NOTE =
  'Each SHA-256 identifies the published table for that measure. We calculate survey rates from offices that reported both counts.';

export const PRESS_KIT_FALLBACK_MANIFEST_NOTE =
  'See active release manifest at https://dad.spicygov.ai/ddk-catalogs/eavs-clc/current.json';

export interface CountyPressKitSourceDigest {
  readonly alias: string;
  readonly sha256: string | null;
}

export interface CountyPressKitProvenance {
  readonly activeReleaseId: string | null;
  readonly datasetAlias: string;
  readonly datasetSha256: string | null;
  readonly sourceDatasets: readonly CountyPressKitSourceDigest[];
}

function validSha(raw?: string | null): string | null {
  const sha = raw?.trim() ?? '';
  return /^[0-9a-f]{64}$/i.test(sha) ? sha : null;
}

export function countyMeasureSource(key: string, sources: readonly CountyPressKitSourceDigest[]) {
  const sourceTableAlias = Object.hasOwn(COUNTY_MEASURE_TABLES, key) ? COUNTY_MEASURE_TABLES[key]! : null;
  const sourceTableSha256 = validSha(sources.find((d) => d.alias === sourceTableAlias)?.sha256);
  return { sourceTableAlias, sourceTableSha256 };
}

export function normalizeReleaseId(raw?: string | null): string | null {
  const trimmed = raw?.trim() ?? '';
  return trimmed && trimmed.toLowerCase() !== 'unknown' ? trimmed : null;
}

/**
 * Resolves the active release ID and verified primary county table alias + SHA-256 digest
 * from the live DDK catalog tableMap (never emits fabricated or state-only table aliases).
 */
export function resolveCountyPressKitProvenance(
  catalog: Pick<DdkCatalogState, 'activeReleaseId' | 'tableMap'>,
): CountyPressKitProvenance {
  const activeReleaseId = normalizeReleaseId(catalog.activeReleaseId);
  const sourceDatasets: CountyPressKitSourceDigest[] = [];
  for (const alias of COUNTY_PRESS_KIT_SOURCE_ALIASES) {
    const entry = catalog.tableMap.get(alias);
    if (!entry) continue;
    sourceDatasets.push({ alias, sha256: validSha(entry.sha256) });
  }
  const primary = sourceDatasets.find((d) => d.sha256 !== null) ?? sourceDatasets[0];
  return {
    activeReleaseId,
    datasetAlias: primary?.alias ?? MAIL,
    datasetSha256: primary?.sha256 ?? null,
    sourceDatasets,
  };
}

/** Returns the provenance fields spread into `CountyDetailResponse`. */
export function countyPressKitFields(catalog: Pick<DdkCatalogState, 'activeReleaseId' | 'tableMap'>): {
  activeReleaseId: string | null;
  pressKitProvenance: CountyPressKitProvenance;
} {
  const pressKitProvenance = resolveCountyPressKitProvenance(catalog);
  return { activeReleaseId: pressKitProvenance.activeReleaseId, pressKitProvenance };
}

export const SPICYGOV_BASE_URL = 'https://spicygov.ai';
export const CONGRESS_BASE_URL = 'https://congress.spicygov.ai';
export const VENDOR_CASH_LABEL = 'Money actually paid';
export const VENDOR_CEILING_LABEL = 'Maximum contract value (not actual spending)';
export const LIBERTY_VOTE_REBRAND_FOOTNOTE =
  'Dominion Voting Systems became Liberty Vote in October 2025. Some portals also changed the name on older payments.';

const DELEGATE_JURISDICTIONS: ReadonlySet<string> = new Set(['DC', 'AS', 'GU', 'MP', 'PR', 'VI']);
const VALID_EIN_RE = /^\d{2}-?\d{7}$/;

export interface SisterLink {
  readonly label: string;
  readonly href: string;
  readonly description: string;
}

export interface DistrictSisterLinks {
  readonly slug: string;
  readonly spicyGovDistrictUrl: string;
  readonly spicyGovCongressUrl: string;
  readonly federationFooterLinks: readonly SisterLink[];
}

export interface Se2EntityRef {
  readonly entityId?: string | null;
  readonly scheme?: string | null;
  readonly identifierValue?: string | null;
}

export interface GrantEntityLinks {
  readonly funderName: string;
  readonly funderEin: string | null;
  readonly funderUrl: string | null;
  readonly recipientName: string;
  readonly recipientEin: string | null;
  readonly recipientUrl: string | null;
}

/**
 * Formats a canonical `<ST-NN>` district slug (e.g. `OH-03`, `AK-00`, `DC-98`).
 * Fails closed (`null`) on non-US codes or out-of-range district numbers.
 */
export function formatDistrictSlug(stateAbbr: string, districtCode: string): string | null {
  const st = stateAbbr.trim().toUpperCase();
  if (!STATE_NAME_BY_ABBR.has(st) && !DELEGATE_JURISDICTIONS.has(st)) return null;
  const raw = districtCode.trim().toLowerCase();
  if (raw === 'at-large' || raw === 'al' || raw === '0' || raw === '00') {
    return DELEGATE_JURISDICTIONS.has(st) ? `${st}-98` : `${st}-00`;
  }
  if (!/^\d{1,2}$/.test(raw)) return null;
  const num = Number(raw);
  if (DELEGATE_JURISDICTIONS.has(st)) {
    return num === 98 ? `${st}-98` : null;
  }
  if (num < 1 || num > 53) return null;
  return `${st}-${String(num).padStart(2, '0')}`;
}

/**
 * Builds verified SpicyGov district entity & SpicyGov Congress sister links plus
 * the catalog search. Congress lists lawmakers by state, not by district or session.
 */
export function buildDistrictSisterLinks(
  stateAbbr: string,
  districtCode: string,
  _congress?: number,
): DistrictSisterLinks | null {
  const slug = formatDistrictSlug(stateAbbr, districtCode);
  if (!slug) return null;
  const encodedSlug = encodeURIComponent(slug);
  const spicyGovDistrictUrl = `${SPICYGOV_BASE_URL}/#/entity/place-district/${encodedSlug}`;
  const spicyGovCongressUrl = `${CONGRESS_BASE_URL}/lawmakers/?state=${stateAbbr.trim().toUpperCase()}`;
  const federationFooterLinks: SisterLink[] = [
    {
      label: 'Find election data in the Data Design Kit catalog',
      href: `${DDK_VIEWER_ORIGIN}/find?catalog=${encodeURIComponent(DDK_CATALOG_ID)}`,
      description: 'Inspect source contracts and Parquet tables',
    },
  ];

  return {
    slug,
    spicyGovDistrictUrl,
    spicyGovCongressUrl,
    federationFooterLinks,
  };
}

/**
 * Builds a `spicyentities-v2` (SE2) entity URL using `entities` ID or `scheme` + `identifier_value`.
 * Never targets retired v1 `organization-crosswalk` or `source_identifier` paths.
 */
export function buildSe2EntityUrl(ref: Se2EntityRef): string | null {
  const entityId = ref.entityId?.trim();
  if (entityId) {
    return `${SPICYGOV_BASE_URL}/#/entities/${encodeURIComponent(entityId)}`;
  }
  const scheme = ref.scheme?.trim().toLowerCase();
  const identifierValue = ref.identifierValue?.trim();
  if (!scheme || !identifierValue) return null;
  if (scheme === 'ein' && VALID_EIN_RE.test(identifierValue)) {
    return `${SPICYGOV_BASE_URL}/#/entity/nonprofit/${identifierValue.replace('-', '')}`;
  }
  return searchUrl(identifierValue);
}

/** Builds verified SE2 EIN links for both `funder_ein` and `recipient_ein` on IRS 990 grants. */
export function buildGrantEntityLinks(grant: {
  readonly funderName: string;
  readonly funderEin?: string | null;
  readonly recipientName: string;
  readonly recipientEin?: string | null;
}): GrantEntityLinks {
  const normEin = (raw?: string | null): string | null => {
    const cleaned = raw?.trim();
    if (!cleaned || !VALID_EIN_RE.test(cleaned)) return null;
    const digits = cleaned.replace(/-/g, '');
    return `${digits.slice(0, 2)}-${digits.slice(2)}`;
  };
  const funderEin = normEin(grant.funderEin);
  const recipientEin = normEin(grant.recipientEin);
  return {
    funderName: grant.funderName,
    funderEin,
    funderUrl: funderEin ? buildSe2EntityUrl({ scheme: 'ein', identifierValue: funderEin }) : null,
    recipientName: grant.recipientName,
    recipientEin,
    recipientUrl: recipientEin
      ? buildSe2EntityUrl({ scheme: 'ein', identifierValue: recipientEin })
      : null,
  };
}

function searchUrl(query: string): string {
  return `${SPICYGOV_BASE_URL}/#/search?q=${encodeURIComponent(query)}`;
}

/** Only use absolute, credential-free HTTPS links supplied with a public record. */
export function validatedSourceUrl(raw?: string | null): string | null {
  const text = raw?.trim() ?? '';
  if (!/^https:\/\/[^/\\\s]/i.test(text) || /[\\\s]/.test(text)) return null;
  try {
    const url = new URL(text);
    return url.username || url.password ? null : url.href;
  } catch {
    return null;
  }
}

/** A tracker or opinion ID is not a CourtListener docket ID. */
export function buildCourtCaseUrl(caseNameOrId: string | number, sourceUrl?: string | null): string | null {
  const query = String(caseNameOrId).trim();
  return validatedSourceUrl(sourceUrl) ?? (query ? searchUrl(query) : null);
}

export interface PressKitMeasureSource {
  readonly sourceTableAlias?: string | null;
  readonly sourceTableSha256?: string | null;
  readonly usesHeldCount?: boolean;
  readonly usesUnusual?: boolean;
  readonly usesChanged?: boolean;
}

export interface PressKitMeasureInput extends PressKitMeasureSource {
  readonly key: string;
  readonly label: string;
  readonly unit: MeasureUnit;
  readonly value: number | null;
  readonly formattedValue: string;
  readonly numerator: number | null;
  readonly denominator: number | null;
  readonly wilsonCI?: WilsonCI | null;
  readonly peerMedian: number | null;
  readonly formattedPeerMedian: string;
  readonly statusLabel: string;
  readonly source: string;
}

export interface PressKitErratumInput {
  readonly basis?: string | null;
  readonly year: string;
  readonly item: string;
  readonly issue: string;
  readonly source: string;
}

export interface CountyPressKitInput extends CountyFiling {
  readonly countyFips: string;
  readonly countyName: string;
  readonly stateAbbr: string;
  readonly stateName: string;
  readonly year: number;
  readonly peerGroupLabel: string | null;
  readonly peerCount: number;
  readonly measures: readonly PressKitMeasureInput[];
  readonly errata: readonly PressKitErratumInput[];
  readonly wordingLimitations: readonly string[];
  readonly datasetAlias: string;
  readonly datasetSha256: string | null;
  readonly activeReleaseId?: string | null;
  readonly sourceDatasets?: readonly CountyPressKitSourceDigest[];
  readonly siteUrl?: string;
}

export interface PressKitMeasureReceipt {
  readonly sourceTableAlias: string | null;
  readonly sourceTableSha256: string | null;
  readonly filingStatus: string;
  readonly publishableAsFact: boolean;
  readonly key: string;
  readonly label: string;
  readonly formattedValue: string;
  readonly exactFraction: string;
  readonly numerator: number | null;
  readonly denominator: number | null;
  readonly wilsonCI: WilsonCI | null;
  readonly formattedWilsonCI: string | null;
  readonly formattedPeerMedian: string;
  readonly statusLabel: string;
  readonly source: string;
}

export interface CountyPressKitPacket {
  readonly siteUrl: string;
  readonly notices: readonly IntegrityNotice[];
  readonly title: string;
  readonly citationLine: string;
  readonly countyFips: string;
  readonly countyName: string;
  readonly stateAbbr: string;
  readonly stateName: string;
  readonly year: number;
  readonly peerSummary: string;
  readonly measures: readonly PressKitMeasureReceipt[];
  readonly errata: readonly PressKitErratumInput[];
  readonly wordingLimitations: readonly string[];
  readonly datasetAlias: string;
  readonly datasetSha256: string;
  readonly hasVerifiedSha256: boolean;
  readonly activeReleaseId: string | null;
  readonly sourceDatasets: readonly CountyPressKitSourceDigest[];
}

const PROPORTION_UNITS = new Set<MeasureUnit>(['percent', 'per1k']);
const finiteCount = (v: number | null): number | null =>
  v !== null && Number.isFinite(v) && v >= 0 ? v : null;

/** Assembles a verified County Press Kit packet with 95% Wilson CI, peer medians, errata, and SHA-256. */
export function buildCountyPressKit(input: CountyPressKitInput): CountyPressKitPacket {
  const siteUrl = (input.siteUrl ?? 'https://vote.civictechdc.org').replace(/\/+$/, '');
  const sha = validSha(input.datasetSha256);
  const sourceDatasets = (input.sourceDatasets ?? []).map((d) => ({ alias: d.alias, sha256: validSha(d.sha256) }));
  const notices = integrityNotices(input);
  const errata = input.errata.map((e) => ({
    ...e,
    source: publicEvidence(e.source),
    issue: publicEvidence(e.issue),
    item: publicEvidence(plainErratum(e.item.replace(/;\s*/g, ', '))),
  }));

  const measures: PressKitMeasureReceipt[] = input.measures.map((m) => {
    const source = countyMeasureSource(m.key, sourceDatasets);
    // Old snapshots can have only one digest. Use it solely for its own table.
    if (!input.sourceDatasets && source.sourceTableAlias) {
      if (source.sourceTableAlias === m.sourceTableAlias) source.sourceTableSha256 = validSha(m.sourceTableSha256);
      else if (source.sourceTableAlias === input.datasetAlias) source.sourceTableSha256 = sha;
    }
    const sentinel = classifyEavsSentinel(m.value) ?? classifyEavsSentinel(m.numerator) ?? classifyEavsSentinel(m.denominator);
    const num = finiteCount(m.numerator);
    const den = finiteCount(m.denominator);
    const proportion = PROPORTION_UNITS.has(m.unit);
    const inconsistent = m.statusLabel === INCONSISTENT || m.statusLabel === "Doesn't add up" ||
      (proportion && den !== null && ((num !== null && num > den) || (den === 0 && m.value !== null)));
    const missing = sentinel !== null || finiteCount(m.value) === null || inconsistent;
    const ci = !missing && proportion && num !== null && den !== null && den > 0
      ? m.wilsonCI ?? wilsonInterval(num, den) : null;
    // County records are already filtered by place and year. Match the original column names before display.
    const hasErratum = Object.hasOwn(MEASURE_ERRATA_PATTERNS, m.key) && input.errata.some((e) =>
      erratumMatchesPlace(
        { state_abbr: input.stateAbbr, affected_columns: e.item, evidence_summary: e.issue },
        { stateAbbr: input.stateAbbr, measureKey: m.key },
      ),
    );
    const flags = [
      (inconsistent || m.usesHeldCount) && INCONSISTENT,
      m.usesUnusual && UNUSUAL,
      m.usesChanged && 'Changed',
      hasErratum && 'Reporting error',
    ].filter(Boolean);
    const formattedValue = sentinel ? EAVS_SENTINEL_LABELS[sentinel] : inconsistent ? INCONSISTENT :
      m.formattedValue || formatMeasureValue(m.value, m.unit);
    return {
      ...source,
      filingStatus: flags.join(' | ') || (missing ? formattedValue : 'No notice'),
      publishableAsFact: !missing && flags.length === 0 && source.sourceTableSha256 !== null,
      key: m.key,
      label: m.label,
      formattedValue,
      exactFraction: num !== null && den !== null
        ? `${num.toLocaleString('en-US')} / ${den.toLocaleString('en-US')}`
        : sentinel ? EAVS_SENTINEL_LABELS[sentinel] : 'Not reported',
      numerator: num,
      denominator: den,
      wilsonCI: ci,
      formattedWilsonCI: formatWilsonCI(ci, m.unit),
      formattedPeerMedian: m.formattedPeerMedian,
      statusLabel: missing ? formattedValue : m.statusLabel,
      source: publicEvidence(m.source),
    };
  });

  const peerSummary =
    Number.isFinite(input.peerCount) && input.peerCount > 0 && input.peerGroupLabel
      ? `Compared with ${input.peerCount.toLocaleString('en-US')} ${input.peerGroupLabel}`
      : 'No comparison with similar counties is available.';

  return {
    title: `${input.countyName}, ${input.stateAbbr} (${input.year}) — Election Data Press Kit`,
    citationLine: `Civic Tech DC Data and Democracy (${input.year}). ${input.countyName}, ${input.stateName} (FIPS ${input.countyFips}). ${siteUrl}/places/${input.stateAbbr.toLowerCase()}/${input.countyFips}?year=${input.year}`,
    countyFips: input.countyFips,
    countyName: input.countyName,
    stateAbbr: input.stateAbbr,
    stateName: input.stateName,
    year: input.year,
    peerSummary,
    measures,
    siteUrl,
    notices,
    errata,
    wordingLimitations: input.wordingLimitations.map(publicEvidence),
    datasetAlias: input.datasetAlias.trim() || MAIL,
    datasetSha256: sha ?? PRESS_KIT_FALLBACK_MANIFEST_NOTE,
    hasVerifiedSha256: sha !== null,
    activeReleaseId: normalizeReleaseId(input.activeReleaseId),
    sourceDatasets,
  };
}

const mdInline = (value: string): string =>
  value.replace(/\\/g, '\\\\').replace(/`/g, '\\`').replace(/\r?\n+/g, ' ').trim();
const mdCode = (value: string): string => value.replace(/[`\r\n]+/g, ' ').trim();
const mdCell = (value: string): string => mdInline(value).replace(/\|/g, '\\|');

/** Formats a County Press Kit packet as escaped plain-English Markdown ready for reporters. */
export function formatPressKitMarkdown(packet: CountyPressKitPacket): string {
  const lines: string[] = [
    `# ${mdInline(packet.title)}`,
    '',
    `**Citation:** ${mdInline(packet.citationLine)}`,
    mdInline(packet.peerSummary),
    ...(packet.activeReleaseId ? [`**Release:** \`${mdCode(packet.activeReleaseId)}\``] : []),
    '',
    `## ${INTEGRITY_HEADING}`,
    '',
  ];
  for (const n of packet.notices) {
    lines.push(`- **[${n.label}](${packet.siteUrl}${n.path})**`);
    for (const detail of n.details) lines.push(`  - ${mdInline(detail)}`);
  }
  for (const e of packet.errata) {
    lines.push(`- [${mdInline(e.year)} (${mdInline(e.item)})](${packet.siteUrl}${ERRATA_PATH}) — ${mdInline(e.issue)} (${mdInline(e.basis || 'Basis unavailable')}). Source: ${mdInline(e.source)}`);
  }
  if (!packet.notices.length && !packet.errata.length) lines.push(NO_NOTICES);

  lines.push('', '## Measures', '', PRESS_KIT_SOURCE_NOTE, '',
    '| Measure | Value | Count (out of total) | 95% margin (Wilson) | Typical similar county | Standing | Filing status | Source | Source table | SHA-256 |',
    '| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |',
  );
  for (const m of packet.measures) {
    const cells = [
      m.label, m.formattedValue, m.exactFraction, m.formattedWilsonCI ?? '—', m.formattedPeerMedian,
      m.statusLabel, m.filingStatus, m.source, m.sourceTableAlias ?? 'Unavailable', m.sourceTableSha256 ?? PRESS_KIT_FALLBACK_MANIFEST_NOTE,
    ];
    lines.push(`| ${cells.map(mdCell).join(' | ')} |`);
  }
  if (packet.wordingLimitations.length > 0) {
    lines.push('', "## What don't we know?", '', ...packet.wordingLimitations.map((note) => `- ${mdInline(note)}`));
  }
  return lines.join('\n') + '\n';
}

/** Preserve county-wide evidence even when there are no usable measures. */
export function formatPressKitCsv(packet: CountyPressKitPacket): string {
  const headers = [
    'county_fips', 'county_name', 'state_abbr', 'year', 'measure_key', 'measure_label', 'formatted_value',
    'numerator_k', 'denominator_n', 'wilson_ci_95', 'peer_median', 'standing', 'source', 'errata_count',
    'errata_summary', 'wording_limitations', 'source_table_alias', 'source_table_sha256', 'active_release_id',
    'filing_status', 'publishable_as_fact', 'errata_basis', 'errata_url', 'data_integrity_notices',
  ];
  const errata = packet.errata.map((e) => `${e.year} (${e.item}): ${e.issue} [${e.basis || 'Basis unavailable'} · ${e.source}]`).join(' | ');
  const basis = [...new Set(packet.errata.map((e) => e.basis).filter(Boolean))].join(' | ');
  const notices = packet.notices.map((n) => `${n.label}: ${n.details.join(' · ')} ${packet.siteUrl}${n.path}`).join(' | ');
  const measures = packet.measures.length ? packet.measures : [null];
  return toCsv(headers, measures.map((m) => [
    packet.countyFips, packet.countyName, packet.stateAbbr, packet.year, m?.key, m?.label, m?.formattedValue,
    m?.numerator, m?.denominator, m?.formattedWilsonCI, m?.formattedPeerMedian, m?.statusLabel, m?.source,
    packet.errata.length, errata, packet.wordingLimitations.join(' | '), m?.sourceTableAlias, m?.sourceTableSha256,
    packet.activeReleaseId, m?.filingStatus ?? 'No measures', m?.publishableAsFact ?? false, basis,
    packet.errata.length ? packet.siteUrl + ERRATA_PATH : '', notices,
  ]));
}

export type VendorAmountKind = 'cash_disbursement' | 'contract_ceiling_award';

export interface VendorPaymentInputRow {
  readonly year: number;
  readonly payer: string;
  readonly stateAbbr: string;
  readonly countyFips: string | null;
  readonly vendorName: string;
  readonly canonicalCompany: string;
  readonly amountKind: VendorAmountKind;
  readonly amountUsd: number;
  readonly sourcePortal?: string | null;
  readonly sourcePortalUrl?: string | null;
  readonly se2Ref?: Se2EntityRef;
  readonly isLibertyVoteRebrand?: boolean;
}

export interface VendorLedgerEntry extends VendorPaymentInputRow {
  readonly entityUrl: string | null;
  readonly isChicagoBoard: boolean;
}

export interface VendorLedgerModel {
  readonly portalCount: number;
  readonly exceptionPill: string;
  readonly scopeSentence: string;
  readonly cashLabel: string;
  readonly ceilingLabel: string;
  readonly actualPayments: {
    readonly label: string;
    readonly totalUsd: number;
    readonly rows: readonly VendorLedgerEntry[];
  };
  readonly contractCeilings: {
    readonly label: string;
    readonly totalUsd: number;
    readonly rows: readonly VendorLedgerEntry[];
  };
  readonly neverSumNotice: string;
  readonly hasLibertyVoteRebrand: boolean;
  readonly rebrandFootnote: string | null;
  readonly hasChicagoBoard: boolean;
  readonly chicagoBoardFootnote: string | null;
}

const LIBERTY_VOTE_RE = /\b(dominion|liberty\s*vote)\b/i;
const CHICAGO_BOARD_RE = /\bchicago\b/i;

/**
 * Builds the archival vendor ledger with strict structural separation between
 * actual cash disbursements and contract ceiling maximums (never summed).
 */
export function buildVendorLedger(
  rows: readonly VendorPaymentInputRow[],
  portalCount = new Set(rows.map((r) => r.sourcePortal).filter(Boolean)).size,
): VendorLedgerModel {
  if (!Number.isInteger(portalCount) || portalCount < 0) {
    throw new RangeError(`portalCount must be a nonnegative integer, got ${String(portalCount)}`);
  }

  const cashRows: VendorLedgerEntry[] = [];
  const ceilingRows: VendorLedgerEntry[] = [];
  let cashTotalUsd = 0;
  let ceilingTotalUsd = 0;
  let hasLibertyVoteRebrand = false;
  let hasChicagoBoard = false;

  for (const r of rows) {
    if (!Number.isFinite(r.amountUsd) || r.amountUsd < 0) {
      throw new RangeError(`Invalid vendor amountUsd (${String(r.amountUsd)}) for ${r.vendorName}`);
    }
    const isChicagoBoard = CHICAGO_BOARD_RE.test(r.payer);
    if (isChicagoBoard) hasChicagoBoard = true;
    if (
      r.isLibertyVoteRebrand ||
      LIBERTY_VOTE_RE.test(r.vendorName) ||
      LIBERTY_VOTE_RE.test(r.canonicalCompany)
    ) {
      hasLibertyVoteRebrand = true;
    }

    const entry: VendorLedgerEntry = {
      ...r,
      entityUrl: r.se2Ref ? buildSe2EntityUrl(r.se2Ref) : null,
      isChicagoBoard,
    };

    if (r.amountKind === 'cash_disbursement') {
      cashRows.push(entry);
      cashTotalUsd += r.amountUsd;
    } else if (r.amountKind === 'contract_ceiling_award') {
      ceilingRows.push(entry);
      ceilingTotalUsd += r.amountUsd;
    } else {
      const exhaustive: never = r.amountKind;
      throw new Error(`Unsupported amountKind: ${String(exhaustive)}`);
    }
  }

  cashRows.sort((a, b) => b.amountUsd - a.amountUsd || a.vendorName.localeCompare(b.vendorName));
  ceilingRows.sort((a, b) => b.amountUsd - a.amountUsd || a.vendorName.localeCompare(b.vendorName));

  return {
    portalCount,
    exceptionPill: portalCount ? `${portalCount}-portal sample` : 'Portal count unavailable',
    scopeSentence: 'These records cover a sample of state and local spending. They cannot show national market share.',
    cashLabel: VENDOR_CASH_LABEL,
    ceilingLabel: VENDOR_CEILING_LABEL,
    actualPayments: {
      label: VENDOR_CASH_LABEL,
      totalUsd: cashTotalUsd,
      rows: cashRows,
    },
    contractCeilings: {
      label: VENDOR_CEILING_LABEL,
      totalUsd: ceilingTotalUsd,
      rows: ceilingRows,
    },
    neverSumNotice:
      'Contract maximums are spending ceilings, not actual money paid, and are never added to actual payments.',
    hasLibertyVoteRebrand,
    rebrandFootnote: hasLibertyVoteRebrand ? LIBERTY_VOTE_REBRAND_FOOTNOTE : null,
    hasChicagoBoard,
    chicagoBoardFootnote: hasChicagoBoard
      ? 'Chicago Board of Election Commissioners spending is kept separate from suburban Cook County.'
      : null,
  };
}

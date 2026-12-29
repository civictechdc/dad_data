/**
 * Pure functional core for verified SpicyGov / SpicyGov Congress / SE2 sister links,
 * County Press Kit citation/Markdown/CSV export, and 15-portal Cash-vs-Ceiling vendor
 * ledger (dd-fiqc). Reuses Wilson CI and formula-safe CSV helpers from `analytics.ts`.
 */
import { formatMeasureValue, formatWilsonCI, toCsv, wilsonInterval } from './analytics.js';
import type { DdkCatalogState } from './catalog.js';
import type { MeasureUnit, WilsonCI } from './types.js';

export const COUNTY_PRESS_KIT_SOURCE_ALIASES = [
  'mart-2-mail-rejection-lost-votes',
  'mart-3-list-maintenance-policy',
  'mart-4-polling-access-voter-exp',
  'mart-6-governance-finance-shocks',
  'mart-7-equity-disability-tribal-litigation',
  'polling-wait-times-mrp-county',
  'transparency-scorecard-jurisdiction',
] as const;

export const PRESS_KIT_FALLBACK_MANIFEST_NOTE =
  'See active release manifest at https://dad.spicygov.ai/current.json';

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

const HEX_SHA256_RE = /^[0-9a-f]{64}$/i;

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
    const sha = entry.sha256?.trim() ?? '';
    sourceDatasets.push({ alias, sha256: HEX_SHA256_RE.test(sha) ? sha : null });
  }
  const primary = sourceDatasets.find((d) => d.sha256 !== null) ?? sourceDatasets[0];
  return {
    activeReleaseId,
    datasetAlias: primary?.alias ?? COUNTY_PRESS_KIT_SOURCE_ALIASES[0],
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
export const DDK_CATALOG_BASE_URL = 'https://ddk.spicygov.ai';

export const VENDOR_LEDGER_PORTAL_COUNT = 15;
export const VENDOR_LEDGER_EXCEPTION_PILL = '15 public spending websites';
export const VENDOR_LEDGER_SCOPE_SENTENCE =
  'Covers 15 state and local spending websites, not the whole country.';
export const VENDOR_CASH_LABEL = 'Actual payments made';
export const VENDOR_CEILING_LABEL = 'Maximum contract value (not actual spending)';
export const LIBERTY_VOTE_REBRAND_FOOTNOTE =
  'Dominion Voting Systems became Liberty Vote in October 2025. Some records use the new name for earlier payments too.';

const VALID_US_STATES: ReadonlySet<string> = new Set([
  'AL', 'AK', 'AZ', 'AR', 'CA', 'CO', 'CT', 'DE', 'FL', 'GA',
  'HI', 'ID', 'IL', 'IN', 'IA', 'KS', 'KY', 'LA', 'ME', 'MD',
  'MA', 'MI', 'MN', 'MS', 'MO', 'MT', 'NE', 'NV', 'NH', 'NJ',
  'NM', 'NY', 'NC', 'ND', 'OH', 'OK', 'OR', 'PA', 'RI', 'SC',
  'SD', 'TN', 'TX', 'UT', 'VT', 'VA', 'WA', 'WV', 'WI', 'WY',
  'DC', 'AS', 'GU', 'MP', 'PR', 'VI',
]);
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
  readonly nextQuestions: readonly SisterLink[];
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
  if (!VALID_US_STATES.has(st)) return null;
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
 * Federation Footer and Next Questions links (never bare house.gov dead ends).
 */
export function buildDistrictSisterLinks(
  stateAbbr: string,
  districtCode: string,
  congress?: number,
): DistrictSisterLinks | null {
  const slug = formatDistrictSlug(stateAbbr, districtCode);
  if (!slug) return null;
  const encodedSlug = encodeURIComponent(slug);
  const spicyGovDistrictUrl = `${SPICYGOV_BASE_URL}/#/entity/place-district/${encodedSlug}`;
  const congressParams = new URLSearchParams({ district: slug });
  if (congress && Number.isInteger(congress) && congress >= 118) {
    congressParams.set('congress', String(congress));
  }
  const spicyGovCongressUrl = `${CONGRESS_BASE_URL}/?${congressParams.toString()}`;

  const federationFooterLinks: SisterLink[] = [
    {
      label: 'SpicyGov',
      href: spicyGovDistrictUrl,
      description: 'Federal laws, agencies, and district oversight records',
    },
    {
      label: 'SpicyGov Congress',
      href: spicyGovCongressUrl,
      description: 'Sitting Representative, committees, bills, and hearings',
    },
    {
      label: 'Data Design Kit Catalog',
      href: `${DDK_CATALOG_BASE_URL}/dataset?catalog=eavs-clc`,
      description: 'Inspect source contracts and Parquet tables',
    },
  ];

  const nextQuestions: SisterLink[] = [
    {
      label: `See ${slug} representative, committees & bills on SpicyGov Congress`,
      href: spicyGovCongressUrl,
      description: 'Federal legislative profile and voting-rights hearings',
    },
    {
      label: `Open ${slug} district record on SpicyGov`,
      href: spicyGovDistrictUrl,
      description: 'Cross-government district dossier and court records',
    },
  ];

  return {
    slug,
    spicyGovDistrictUrl,
    spicyGovCongressUrl,
    federationFooterLinks,
    nextQuestions,
  };
}

/**
 * Builds a `spicyentities-v2` (SE2) entity URL using `entities` ID or `scheme` + `identifier_value`.
 * Never targets retired v1 `organization-crosswalk` or `source_identifier` paths.
 */
export function buildSe2EntityUrl(ref: Se2EntityRef): string | null {
  const entityId = ref.entityId?.trim();
  if (entityId) {
    return `${SPICYGOV_BASE_URL}/#/entity/${encodeURIComponent(entityId)}`;
  }
  const scheme = ref.scheme?.trim().toLowerCase();
  const identifierValue = ref.identifierValue?.trim();
  if (scheme && identifierValue) {
    const params = new URLSearchParams({ scheme, identifier_value: identifierValue });
    return `${SPICYGOV_BASE_URL}/#/entities?${params.toString()}`;
  }
  return null;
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

/** Builds a verified SpicyGov court-case URL for Purcell / voting-rights opinions (fails closed on empty ID). */
export function buildCourtCaseUrl(opinionId: string | number): string | null {
  const trimmed = String(opinionId).trim();
  if (!trimmed) return null;
  return `${SPICYGOV_BASE_URL}/#/entity/court-opinion/${encodeURIComponent(trimmed)}`;
}

export interface PressKitMeasureInput {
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
  readonly year: string;
  readonly item: string;
  readonly issue: string;
  readonly source: string;
}

export interface CountyPressKitInput {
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
  const trimmedSha = input.datasetSha256?.trim() ?? '';
  const hasVerifiedSha256 = HEX_SHA256_RE.test(trimmedSha);
  const datasetSha256 = hasVerifiedSha256 ? trimmedSha : PRESS_KIT_FALLBACK_MANIFEST_NOTE;

  const measures: PressKitMeasureReceipt[] = input.measures.map((m) => {
    const num = finiteCount(m.numerator);
    const den = finiteCount(m.denominator);
    const computedCi =
      m.wilsonCI ??
      (PROPORTION_UNITS.has(m.unit) && num !== null && den !== null && den > 0
        ? wilsonInterval(num, den)
        : null);
    const formattedWilsonCI = computedCi ? formatWilsonCI(computedCi, m.unit) : null;
    const exactFraction =
      num !== null && den !== null
        ? `${num.toLocaleString('en-US')} / ${den.toLocaleString('en-US')}`
        : 'Not reported';

    return {
      key: m.key,
      label: m.label,
      formattedValue: m.formattedValue || formatMeasureValue(m.value, m.unit),
      exactFraction,
      numerator: num,
      denominator: den,
      wilsonCI: computedCi,
      formattedWilsonCI,
      formattedPeerMedian: m.formattedPeerMedian,
      statusLabel: m.statusLabel,
      source: m.source,
    };
  });

  const peerSummary =
    Number.isFinite(input.peerCount) && input.peerCount > 0 && input.peerGroupLabel
      ? `Compared against ${input.peerCount.toLocaleString('en-US')} ${input.peerGroupLabel}`
      : 'No peer comparison available';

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
    errata: input.errata,
    wordingLimitations: input.wordingLimitations,
    datasetAlias: input.datasetAlias.trim() || COUNTY_PRESS_KIT_SOURCE_ALIASES[0],
    datasetSha256,
    hasVerifiedSha256,
    activeReleaseId: normalizeReleaseId(input.activeReleaseId),
    sourceDatasets: input.sourceDatasets ?? [],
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
    `**Peer baseline:** ${mdInline(packet.peerSummary)}`,
    `**Dataset:** \`${mdCode(packet.datasetAlias)}\` · **SHA-256:** \`${mdCode(packet.datasetSha256)}\`${packet.activeReleaseId ? ` · **Release:** \`${mdCode(packet.activeReleaseId)}\`` : ''}`,
    ...(packet.sourceDatasets.length > 1
      ? [
          `**Source tables:** ${packet.sourceDatasets.map((d) => `\`${mdCode(d.alias)}\`${d.sha256 ? ` (\`${mdCode(d.sha256)}\`)` : ''}`).join(', ')}`,
        ]
      : []),
    '',
    '## Measures & 95% Wilson Confidence Intervals',
    '',
    '| Measure | Value | Exact Count (k / n) | 95% Wilson CI | Peer Median | Standing | Source |',
    '| --- | --- | --- | --- | --- | --- | --- |',
  ];

  for (const m of packet.measures) {
    lines.push(
      `| ${mdCell(m.label)} | ${mdCell(m.formattedValue)} | ${mdCell(m.exactFraction)} | ${mdCell(m.formattedWilsonCI ?? '—')} | ${mdCell(m.formattedPeerMedian)} | ${mdCell(m.statusLabel)} | ${mdCell(m.source)} |`,
    );
  }

  lines.push('', '## Known Filing Errata (`upstream_errata.csv`)', '');
  if (packet.errata.length === 0) {
    lines.push('No recorded upstream errata match this county and year.');
  } else {
    for (const e of packet.errata) {
      lines.push(`- **${mdInline(e.year)} (${mdInline(e.item)}):** ${mdInline(e.issue)} _(Source: ${mdInline(e.source)})_`);
    }
  }

  if (packet.wordingLimitations.length > 0) {
    lines.push('', '## Data Limitations (`wording.json`)', '');
    for (const note of packet.wordingLimitations) {
      lines.push(`- ${mdInline(note)}`);
    }
  }

  return lines.join('\n') + '\n';
}

/** Formats a County Press Kit packet as RFC-4180 formula-safe CSV including errata and limitations. */
export function formatPressKitCsv(packet: CountyPressKitPacket): string {
  const headers = [
    'county_fips',
    'county_name',
    'state_abbr',
    'year',
    'measure_key',
    'measure_label',
    'formatted_value',
    'numerator_k',
    'denominator_n',
    'wilson_ci_95',
    'peer_median',
    'standing',
    'source',
    'errata_count',
    'errata_summary',
    'wording_limitations',
    'dataset_alias',
    'dataset_sha256',
    'active_release_id',
  ];
  const errataSummary = packet.errata
    .map((e) => `${e.year} (${e.item}): ${e.issue} [${e.source}]`)
    .join(' | ');
  const limitationsSummary = packet.wordingLimitations.join(' | ');
  const rows = packet.measures.map((m) => [
    packet.countyFips,
    packet.countyName,
    packet.stateAbbr,
    packet.year,
    m.key,
    m.label,
    m.formattedValue,
    m.numerator,
    m.denominator,
    m.formattedWilsonCI ?? '',
    m.formattedPeerMedian,
    m.statusLabel,
    m.source,
    packet.errata.length,
    errataSummary,
    limitationsSummary,
    packet.datasetAlias,
    packet.datasetSha256,
    packet.activeReleaseId ?? '',
  ]);
  return toCsv(headers, rows);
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
 * Builds the 15-portal archival vendor ledger with strict structural separation between
 * actual cash disbursements and contract ceiling maximums (never summed).
 */
export function buildVendorLedger(
  rows: readonly VendorPaymentInputRow[],
  portalCount = VENDOR_LEDGER_PORTAL_COUNT,
): VendorLedgerModel {
  if (!Number.isInteger(portalCount) || portalCount < 1) {
    throw new RangeError(`portalCount must be a positive integer, got ${String(portalCount)}`);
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
    exceptionPill: `${portalCount} public spending websites`,
    scopeSentence:
      portalCount === VENDOR_LEDGER_PORTAL_COUNT
        ? VENDOR_LEDGER_SCOPE_SENTENCE
        : `Covers ${portalCount} state and local spending websites, not the whole country.`,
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

/**
 * Companion and district response sub-types carved cleanly out of `types.ts`
 * so `types.ts` stays strictly under the 1,000-line god-file threshold (`CODE_STYLE.md#7`).
 * Pure TypeScript definitions with zero runtime side effects.
 */
import type { MeasureUnit, PeerStatus, TableSummary } from './types.js';

export interface DistrictSummary {
  geoid: string;
  stateAbbr: string;
  stateName: string;
  name: string;
  /** The part of the address after /districts/. */
  code: string;
}

export interface DistrictMeasure {
  key: string;
  topicSlug: string;
  label: string;
  /** The estimate, or null when only a range can be given. */
  formattedValue: string | null;
  formattedRange: string | null;
  isExact: boolean;
  status: PeerStatus;
  statusLabel: string;
  formattedMedian: string;
  value: number | null;
  low: number | null;
  high: number | null;
  median: number | null;
  p25: number | null;
  p75: number | null;
  plainSentence: string;
}

/**
 * Structural ZCTA-to-congressional-district sharp Manski [LB, UB] bounds weighted by
 * 2020 Census block voting-age population (18+), from `cd-zcta-manski-bounds`.
 */
export interface DistrictManskiBounds {
  congress: number;
  congressLabel: string;
  zctasTotal: number;
  unsplitZctas: number;
  splitZctas: number;
  totalVap: number;
  exactUnsplitVapShare: number;
  splitVapShare: number;
  unassignedVapShare: number;
  manskiLbP50: number;
  manskiUbP50: number;
  manskiWidthP50: number;
  manskiMaxSharpWidth: number;
  requiresManskiBounds: boolean;
  hudContradictedZctaCount: number;
  hudTractDisagreeZctaCount: number;
}

export interface DistrictDetailResponse extends DistrictSummary {
  congress: number;
  year: number;
  availableYears: number[];
  /** True when the election was held under older district lines. */
  usesLaterLines: boolean;
  /** The offices whose reports make up the numbers. `whole` is a state with one district. */
  offices: { kind: 'county' | 'town' | 'whole'; count: number | null; splitCount: number | null };
  /** Counties with adults in the district, most adults first. Rates are for the whole county. */
  counties: Array<{
    fips: string;
    name: string;
    /** The share of the district's adults who live in this county. */
    shareOfDistrict: number;
    /** The share of the county's adults who live in this district. */
    shareOfCounty: number;
    mailRejectionRate: number | null;
    purgeRate: number | null;
    /** The numbers as a table writes them, with the reason where one is missing. */
    shown: Record<string, string>;
  }>;
  measures: DistrictMeasure[];
  neighbors: DistrictSummary[];
  /** Structural ZCTA-to-district Manski bounds when `cd-zcta-manski-bounds` is present in the catalog. */
  manskiBounds?: DistrictManskiBounds | null;
  /** Published congressional-district companion tables available in the active catalog. */
  companionTables?: TableSummary[];
}

/**
 * State-level Article III federal district court bench composition extracted from optional
 * `mart-7-equity-disability-tribal-litigation` FJC columns. Background context only; never causal.
 */
export interface StateBenchSnapshot {
  readonly year: number;
  readonly stateAbbr: string;
  readonly activeJudges: number | null;
  readonly seniorJudges: number | null;
  readonly demAppointedShare: number | null;
  readonly repAppointedShare: number | null;
  readonly vacancyEvents: number | null;
}

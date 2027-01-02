// The known errors of the survey that a place's page tells, each in a sentence or two with its source.
import { erratumAppliesTo, isListedByPlace, reasonsFor, type HeldBack } from './held-back.js';
import { evidenceInBrief } from './erratum-parts.js';
import { plainErratum, withBasis } from './errata-text.js';
import { sayYears } from './place-words.js';

export interface KnownError {
  basis: string | null;
  marks?: string;
  year: string;
  item: string;
  issue: string;
  source: string;
  /** The notice at the top of the page already tells it. */
  shownInNotice: boolean;
}

type Erratum = Readonly<Record<string, string>>;
const NO_WORDS = 'A known problem in the federal survey data';
const SUPERSEDED_BY = /\bSuperseded by\s+([A-Z0-9_]+)/i;

const normalizeTownId = (id: string): string => {
  const trimmed = id.trim();
  return /^\d{9}$/.test(trimmed) ? trimmed.padStart(10, '0') : trimmed;
};

const isInvalidTownId = (id: string): boolean => !id || id.toUpperCase() === 'NA' || /^\d{5}$/.test(id);

const placesInclude = (places: string | undefined, townId: string): boolean =>
  (places ?? '').split(';').some((raw) => {
    const token = normalizeTownId(raw);
    return token !== '' && token === townId;
  });

const supersededById = (e: Erratum): string | null => SUPERSEDED_BY.exec(e.pipeline_handling ?? '')?.[1] ?? null;

/**
 * Filters out superseded errata rows (such as `IL_2024_FAR_BELOW_USUAL` and `OH_2022_FAR_BELOW_USUAL`)
 * from active issue lists and counts when their superseding erratum is present.
 */
export function activeErrata<T extends Readonly<Record<string, string>>>(errata: readonly T[]): T[] {
  const ids = new Set(errata.map((e) => e.erratum_id ?? '').filter(Boolean));
  return errata.filter((e) => {
    const sup = supersededById(e);
    return !sup || !ids.has(sup);
  });
}

const tell = (e: Erratum, issue: string, heldBack: HeldBack | null = null): KnownError => ({
  basis: e.basis || null,
  ...(e.marks ? { marks: e.marks } : {}),
  year: sayYears(e.years),
  item: e.affected_columns || e.erratum_id || 'Survey item',
  issue,
  source: e.source_reference || 'Our list of known reporting errors',
  shownInNotice: heldBack?.erratumIds.includes(e.erratum_id ?? '') ?? false,
});

export const errorsOfState = (errata: readonly Erratum[]): KnownError[] =>
  activeErrata(errata).map((e) => tell(e, withBasis(plainErratum(evidenceInBrief(e.evidence_summary ?? '') || e.pipeline_handling || NO_WORDS), e)));

interface Place {
  stateAbbr: string;
  fips: string | null;
  year: number;
  heldBack: HeldBack | null;
}

const errorsAt = (errata: readonly Erratum[], place: Place & { canonicalGeoId: string }): KnownError[] =>
  errata
    .filter((e) => erratumAppliesTo(e, place))
    .map((e) =>
      tell(
        e,
        reasonsFor(place.year, place.stateAbbr, place.canonicalGeoId, { erratumIds: [e.erratum_id ?? ''] })[0] ?? plainErratum(e.pipeline_handling || NO_WORDS),
        place.heldBack,
      ),
    );

/** Errors in other counties of the state don't belong here. */
export const errorsOfCounty = (errata: readonly Erratum[], county: Place & { fips: string }): KnownError[] =>
  errorsAt(activeErrata(errata), { ...county, canonicalGeoId: county.fips });

/** Only the errors that name this town. Its state's page tells those of every office, its county's page the neighbors'. */
export const errorsOfTown = (errata: readonly Erratum[], town: Omit<Place, 'fips'> & { countyFips: string | null; canonicalGeoId: string }): KnownError[] => {
  const townId = normalizeTownId(town.canonicalGeoId);
  if (isInvalidTownId(townId)) return [];
  const townPlace = { ...town, canonicalGeoId: townId, fips: null };
  const candidates = errata.filter(
    (e) =>
      (e.scope ?? '').trim().toLowerCase() !== 'statewide' &&
      (isListedByPlace(e.erratum_id ?? '') || placesInclude(e.places, townId)) &&
      erratumAppliesTo(e, townPlace),
  );
  const coveredIds = new Set<string>([
    ...(town.heldBack?.erratumIds ?? []),
    ...candidates.map((e) => e.erratum_id ?? '').filter(Boolean),
  ]);
  return candidates
    .filter((e) => {
      const superseding = supersededById(e);
      return !superseding || !coveredIds.has(superseding);
    })
    .map((e) =>
      tell(
        e,
        reasonsFor(townPlace.year, townPlace.stateAbbr, townPlace.canonicalGeoId, { erratumIds: [e.erratum_id ?? ''] })[0] ??
          plainErratum(e.pipeline_handling || NO_WORDS),
        townPlace.heldBack,
      ),
    );
};

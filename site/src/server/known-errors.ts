// The known errors of the survey that a place's page tells, each in a sentence or two with its source.
import { erratumAppliesTo, reasonsFor, type HeldBack } from './held-back.js';
import { evidenceInBrief } from './erratum-parts.js';
import { plainErratum, withBasis } from './errata-text.js';
import { sayYears } from './place-words.js';

export interface KnownError {
  basis: string | null;
  year: string;
  item: string;
  issue: string;
  source: string;
  /** The notice at the top of the page already tells it. */
  shownInNotice: boolean;
}

type Erratum = Record<string, string>;
const NO_WORDS = 'A known problem in the federal survey data';

const tell = (e: Erratum, issue: string, heldBack: HeldBack | null = null): KnownError => ({
  basis: e.basis || null,
  year: sayYears(e.years),
  item: e.affected_columns || e.erratum_id || 'Survey item',
  issue,
  source: e.source_reference || 'Our list of known reporting errors',
  shownInNotice: heldBack?.erratumIds.includes(e.erratum_id ?? '') ?? false,
});

export const errorsOfState = (errata: Erratum[]): KnownError[] =>
  errata.map((e) => tell(e, withBasis(plainErratum(evidenceInBrief(e.evidence_summary ?? '') || e.pipeline_handling || NO_WORDS), e)));

interface Place {
  stateAbbr: string;
  fips: string | null;
  year: number;
  heldBack: HeldBack | null;
}

const errorsAt = (errata: Erratum[], place: Place & { canonicalGeoId: string }): KnownError[] =>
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
export const errorsOfCounty = (errata: Erratum[], county: Place & { fips: string }): KnownError[] =>
  errorsAt(errata, { ...county, canonicalGeoId: county.fips });

/** Only the errors that name this town. Its state's page tells those of every office, its county's page the neighbors'. */
export const errorsOfTown = (errata: Erratum[], town: Omit<Place, 'fips'> & { countyFips: string | null; canonicalGeoId: string }): KnownError[] =>
  errorsAt(
    errata.filter((e) => e.scope !== 'statewide' && e.places?.split(';').includes(town.canonicalGeoId)),
    { ...town, fips: town.countyFips },
  );

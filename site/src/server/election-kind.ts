/** Presidential years and midterms, which are never compared with each other. Pure, no network. */
export type ElectionKind = 'presidential' | 'midterm';

/** Presidents are elected in years that divide by four. */
export const kindOfElection = (year: number): ElectionKind => (year % 4 === 0 ? 'presidential' : 'midterm');

export const isSameKindOfElection = (a: number, b: number): boolean => kindOfElection(a) === kindOfElection(b);

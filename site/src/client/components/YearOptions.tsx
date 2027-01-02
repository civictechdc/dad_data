import React from 'react';

/** The elections to choose from, newest first. One that isn't out yet is named too, so nobody has to guess why it's missing. */
export function YearOptions({ years, toCome = null, bare = false }: { years: readonly number[]; toCome?: number | null; bare?: boolean }) {
  return (
    <>
      {Number.isInteger(toCome) && <option disabled>{toCome}: not out yet</option>}
      {years.map((year) => (
        <option key={year} value={year}>
          {bare ? year : `${year} election`}
        </option>
      ))}
    </>
  );
}

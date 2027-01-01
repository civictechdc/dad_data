/**
 * A share as a percentage. It says 0% only for none and 100% only for all: a few voters among many thousand
 * are "under 0.01%", and all but a few are "over 99%". So a page never shows a 0 next to a count that isn't 0.
 */
export function percent(share: number, digits = 0): string {
  const value = share * 100;
  const text = value.toFixed(digits);
  // Sums of shares can miss 0 or 1 by a hair in floating point. That is still none or all.
  if (Math.abs(value - Number(text)) > 1e-9) {
    const step = 10 ** -digits;
    if (value > 0 && Number(text) === 0) return `under ${step.toFixed(digits)}%`;
    if (value < 100 && Number(text) === 100) return `over ${(100 - step).toFixed(digits)}%`;
  }
  return `${text.replace(/^-(?=[0.]+$)/, '')}%`;
}

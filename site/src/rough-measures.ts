/** Measures whose state-level numbers come from a small survey sample and cannot be reliably ranked across states. */
export const ROUGH_MEASURE_KEYS: ReadonlySet<string> = new Set(['disability_turnout_gap']);

export const isRoughMeasure = (measureKey: string): boolean => ROUGH_MEASURE_KEYS.has(measureKey);

export const ROUGH_STATUS_LABEL = 'Too rough to compare';
export const FEW_WAIT_ANSWERS_LABEL = 'Too few answers to compare';

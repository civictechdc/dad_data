/**
 * Strict k >= 11 primary, 2D complementary residual-slack, and ALL_SUPPRESSED rollover
 * disclosure control matching `tools/nc_mail_arrival/suppression.py`.
 * Pure functional core; zero I/O; fails closed on invalid thresholds, bad counts, or contradictions.
 */

export const K_SUPPRESSION_THRESHOLD = 11;

export interface NcMailRaceInputRow {
  readonly year: number;
  readonly countyFips: string;
  readonly countyName: string;
  readonly mailChannel: string;
  readonly race: string;
  readonly ethnicity: string;
  readonly ballotsSent: number;
  readonly ballotsReturned: number;
  readonly ballotsAccepted: number;
  readonly ballotsFlagged: number;
  readonly ballotsCured: number;
  readonly ballotsRejected: number;
  readonly rejPostalLate: number;
  readonly rejSignatureWitness: number;
  readonly controlledCureRate?: number | null;
}

export interface NcMailRaceSuppressedRow {
  readonly year: number;
  readonly countyFips: string;
  readonly countyName: string;
  readonly mailChannel: string;
  readonly race: string;
  readonly ethnicity: string;
  readonly isSuppressed: boolean;
  readonly suppressionKind: 'k11_suppressed' | null;
  readonly ballotsSent: number | null;
  readonly ballotsReturned: number | null;
  readonly ballotsAccepted: number | null;
  readonly ballotsFlagged: number | null;
  readonly ballotsCured: number | null;
  readonly ballotsRejected: number | null;
  readonly rejPostalLate: number | null;
  readonly rejSignatureWitness: number | null;
  readonly cureRate: number | null;
  readonly controlledCureRate: number | null;
  readonly lateRejectionRate: number | null;
  readonly signatureDefectRate: number | null;
}

export interface K11CureSuppressionResult {
  readonly threshold: number;
  readonly rows: readonly NcMailRaceSuppressedRow[];
  readonly suppressedRowCount: number;
  readonly collapsedStratumCount: number;
}

/** Fails closed unless threshold is a finite real integer >= 11. */
export function validateKThreshold(threshold: number): number {
  if (typeof threshold !== 'number' || !Number.isInteger(threshold) || threshold < K_SUPPRESSION_THRESHOLD) {
    throw new RangeError(
      `Privacy suppression threshold must be an integer >= ${K_SUPPRESSION_THRESHOLD}, got ${String(threshold)}`,
    );
  }
  return threshold;
}

function assertNonNegativeInt(value: number, field: string, idx: number): number {
  if (typeof value !== 'number' || !Number.isFinite(value) || !Number.isInteger(value) || value < 0) {
    throw new RangeError(`Invalid non-negative integer count in ${field} at row ${idx}: ${String(value)}`);
  }
  return value;
}

function validateRowAccounting(row: NcMailRaceInputRow, idx: number): void {
  assertNonNegativeInt(row.ballotsSent, 'ballotsSent', idx);
  assertNonNegativeInt(row.ballotsReturned, 'ballotsReturned', idx);
  assertNonNegativeInt(row.ballotsAccepted, 'ballotsAccepted', idx);
  assertNonNegativeInt(row.ballotsFlagged, 'ballotsFlagged', idx);
  assertNonNegativeInt(row.ballotsCured, 'ballotsCured', idx);
  assertNonNegativeInt(row.ballotsRejected, 'ballotsRejected', idx);
  assertNonNegativeInt(row.rejPostalLate, 'rejPostalLate', idx);
  assertNonNegativeInt(row.rejSignatureWitness, 'rejSignatureWitness', idx);

  if (row.ballotsReturned > row.ballotsSent) {
    throw new RangeError(
      `Accounting contradiction at row ${idx}: ballotsReturned (${row.ballotsReturned}) > ballotsSent (${row.ballotsSent})`,
    );
  }
  if (row.ballotsAccepted + row.ballotsRejected > row.ballotsReturned) {
    throw new RangeError(
      `Accounting contradiction at row ${idx}: accepted + rejected (${row.ballotsAccepted + row.ballotsRejected}) > ballotsReturned (${row.ballotsReturned})`,
    );
  }
  if (row.ballotsCured > row.ballotsFlagged) {
    throw new RangeError(
      `Accounting contradiction at row ${idx}: ballotsCured (${row.ballotsCured}) > ballotsFlagged (${row.ballotsFlagged})`,
    );
  }
  if (row.ballotsCured > row.ballotsAccepted) {
    throw new RangeError(
      `Accounting contradiction at row ${idx}: ballotsCured (${row.ballotsCured}) > ballotsAccepted (${row.ballotsAccepted})`,
    );
  }
  if (row.rejPostalLate + row.rejSignatureWitness > row.ballotsRejected) {
    throw new RangeError(
      `Accounting contradiction at row ${idx}: rejPostalLate + rejSignatureWitness (${row.rejPostalLate + row.rejSignatureWitness}) > ballotsRejected (${row.ballotsRejected})`,
    );
  }
}

interface CountCheck {
  readonly getter: (r: NcMailRaceInputRow) => number;
  readonly requireAllRowsMinOne: boolean;
}

const RAW_AND_COMPLEMENT_CHECKS: readonly CountCheck[] = [
  { getter: (r) => r.ballotsSent, requireAllRowsMinOne: true },
  { getter: (r) => r.ballotsReturned, requireAllRowsMinOne: false },
  { getter: (r) => r.ballotsAccepted, requireAllRowsMinOne: false },
  { getter: (r) => r.ballotsFlagged, requireAllRowsMinOne: false },
  { getter: (r) => r.ballotsCured, requireAllRowsMinOne: false },
  { getter: (r) => r.ballotsRejected, requireAllRowsMinOne: false },
  { getter: (r) => r.rejPostalLate, requireAllRowsMinOne: false },
  { getter: (r) => r.rejSignatureWitness, requireAllRowsMinOne: false },
  // Derived within-row complements that could leak [1, k - 1] via subtraction:
  { getter: (r) => r.ballotsSent - r.ballotsReturned, requireAllRowsMinOne: false },
  { getter: (r) => r.ballotsReturned - r.ballotsRejected, requireAllRowsMinOne: false },
  { getter: (r) => r.ballotsFlagged - r.ballotsCured, requireAllRowsMinOne: false },
  { getter: (r) => r.ballotsAccepted - r.ballotsCured, requireAllRowsMinOne: false },
  {
    getter: (r) => r.ballotsRejected - (r.rejPostalLate + r.rejSignatureWitness),
    requireAllRowsMinOne: false,
  },
];

function isPrimaryRowSuppressed(row: NcMailRaceInputRow, threshold: number): boolean {
  return RAW_AND_COMPLEMENT_CHECKS.some(({ getter }) => {
    const val = getter(row);
    return val > 0 && val < threshold;
  });
}

/**
 * Residual-slack check matching `tools/nc_mail_arrival/suppression.py`:
 * ignores true-zero rows (never lets a 0-count sibling inflate hidden count `nEff`).
 */
function needsSlackSuppression(
  hiddenVals: readonly number[],
  threshold: number,
  requireAllRowsMinOne: boolean,
): boolean {
  const positiveHidden = hiddenVals.filter((v) => v > 0);
  if (positiveHidden.length === 0) return false;
  if (positiveHidden.length === 1) return true;
  const residual = positiveHidden.reduce((acc, v) => acc + v, 0);
  const lbCount = requireAllRowsMinOne ? positiveHidden.length : positiveHidden.length;
  return residual - Math.max(0, lbCount - 1) < threshold;
}

function makeOpaqueSuppressedRow(
  template: NcMailRaceInputRow,
  collapsed: boolean,
): NcMailRaceSuppressedRow {
  return {
    year: template.year,
    countyFips: template.countyFips,
    countyName: template.countyName,
    mailChannel: template.mailChannel,
    race: collapsed ? 'ALL_SUPPRESSED' : template.race,
    ethnicity: collapsed ? 'ALL_SUPPRESSED' : template.ethnicity,
    isSuppressed: true,
    suppressionKind: 'k11_suppressed',
    ballotsSent: null,
    ballotsReturned: null,
    ballotsAccepted: null,
    ballotsFlagged: null,
    ballotsCured: null,
    ballotsRejected: null,
    rejPostalLate: null,
    rejSignatureWitness: null,
    cureRate: null,
    controlledCureRate: null,
    lateRejectionRate: null,
    signatureDefectRate: null,
  };
}

/**
 * Enforces strict k >= 11 primary, 2D complementary residual-slack (across raw AND derived
 * within-row complements), and ALL_SUPPRESSED rollover collapse on leaky strata.
 */
export function applyK11CureSuppression(
  rows: readonly NcMailRaceInputRow[],
  threshold = K_SUPPRESSION_THRESHOLD,
): K11CureSuppressionResult {
  const k = validateKThreshold(threshold);
  rows.forEach((row, idx) => validateRowAccounting(row, idx));

  if (rows.length === 0) {
    return { threshold: k, rows: [], suppressedRowCount: 0, collapsedStratumCount: 0 };
  }

  const strata = new Map<string, NcMailRaceInputRow[]>();
  for (const row of rows) {
    const key = `${row.year}|${row.countyFips}|${row.mailChannel}`;
    const list = strata.get(key) ?? [];
    list.push(row);
    strata.set(key, list);
  }

  const output: NcMailRaceSuppressedRow[] = [];
  let collapsedStratumCount = 0;

  for (const stratumRows of strata.values()) {
    const suppressed = stratumRows.map((r) => isPrimaryRowSuppressed(r, k));

    let changed = true;
    while (changed) {
      changed = false;
      for (const check of RAW_AND_COMPLEMENT_CHECKS) {
        const hiddenVals = stratumRows
          .filter((_, i) => suppressed[i])
          .map((r) => check.getter(r));
        if (!needsSlackSuppression(hiddenVals, k, check.requireAllRowsMinOne)) continue;

        // Require val > 0 strictly so zero-count siblings can never satisfy complementary slack.
        const candidates = stratumRows
          .map((r, idx) => ({ r, idx, val: check.getter(r) }))
          .filter((item) => !suppressed[item.idx] && item.val > 0)
          .sort(
            (a, b) =>
              a.val - b.val ||
              a.r.ballotsSent - b.r.ballotsSent ||
              a.r.race.localeCompare(b.r.race) ||
              a.r.ethnicity.localeCompare(b.r.ethnicity),
          );
        const pick = candidates[0];
        if (pick) {
          suppressed[pick.idx] = true;
          changed = true;
          break;
        }
      }
    }

    const anyLeaky = RAW_AND_COMPLEMENT_CHECKS.some((check) => {
      const hiddenVals = stratumRows
        .filter((_, i) => suppressed[i])
        .map((r) => check.getter(r));
      return needsSlackSuppression(hiddenVals, k, check.requireAllRowsMinOne);
    });

    if (anyLeaky) {
      collapsedStratumCount += 1;
      output.push(makeOpaqueSuppressedRow(stratumRows[0]!, true));
      continue;
    }

    stratumRows.forEach((row, i) => {
      if (suppressed[i]) {
        output.push(makeOpaqueSuppressedRow(row, false));
        return;
      }
      const controlled =
        row.controlledCureRate !== undefined &&
        row.controlledCureRate !== null &&
        Number.isFinite(row.controlledCureRate)
          ? Math.max(0, Math.min(1, row.controlledCureRate))
          : null;
      output.push({
        year: row.year,
        countyFips: row.countyFips,
        countyName: row.countyName,
        mailChannel: row.mailChannel,
        race: row.race,
        ethnicity: row.ethnicity,
        isSuppressed: false,
        suppressionKind: null,
        ballotsSent: row.ballotsSent,
        ballotsReturned: row.ballotsReturned,
        ballotsAccepted: row.ballotsAccepted,
        ballotsFlagged: row.ballotsFlagged,
        ballotsCured: row.ballotsCured,
        ballotsRejected: row.ballotsRejected,
        rejPostalLate: row.rejPostalLate,
        rejSignatureWitness: row.rejSignatureWitness,
        cureRate: row.ballotsFlagged > 0 ? row.ballotsCured / row.ballotsFlagged : null,
        controlledCureRate: controlled,
        lateRejectionRate: row.ballotsReturned > 0 ? row.rejPostalLate / row.ballotsReturned : null,
        signatureDefectRate:
          row.ballotsReturned > 0 ? row.rejSignatureWitness / row.ballotsReturned : null,
      });
    });
  }

  return {
    threshold: k,
    rows: output,
    suppressedRowCount: output.filter((r) => r.isSuppressed).length,
    collapsedStratumCount,
  };
}

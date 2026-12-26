import { useEffect, useState } from 'react';

/** A round step (1, 2, 2.5 or 5 times a power of ten) that splits a range into about four parts. */
function niceStep(range: number): number {
  const rough = range / 4;
  const power = 10 ** Math.floor(Math.log10(rough));
  return ([1, 2, 2.5, 5].find((m) => m * power >= rough * 0.999) ?? 10) * power;
}

/** The end of an axis that starts at zero, and the round numbers to mark on it. */
export function zeroAxis(highest: number, unit: string): { max: number; ticks: number[] } {
  // A share of a whole can't pass 100%, so its axis doesn't either.
  const isShare = (unit === 'percent' || unit === 'score') && highest <= 1;
  const top = isShare ? Math.min(highest * 1.05, 1) : highest * 1.05;
  const step = niceStep(top);
  const count = Math.ceil(top / step - 1e-9);
  return { max: count * step, ticks: Array.from({ length: count + 1 }, (_, i) => i * step) };
}

/** Round numbers inside a range that need not start at zero. */
export function rangeTicks(min: number, max: number): number[] {
  if (max <= min) return [min];
  const step = niceStep(max - min);
  const first = Math.ceil(min / step - 1e-9);
  const last = Math.floor(max / step + 1e-9);
  return Array.from({ length: last - first + 1 }, (_, i) => (first + i) * step);
}

/** Positions of 1,000, 10,000 and so on, on an axis that holds base 10 logarithms. */
export function logTicks(min: number, max: number): number[] {
  const within = (steps: number[]) => {
    const found: number[] = [];
    for (let p = Math.floor(min); p <= Math.ceil(max); p++) {
      for (const s of steps) {
        const v = p + Math.log10(s);
        if (v >= min && v <= max) found.push(v);
      }
    }
    return found;
  };
  const tens = within([1]);
  return tens.length >= 3 ? tens : within([1, 2, 5]);
}

/** Which labels fit side by side. The last one always shows, because it is the newest. */
export function labelFits(index: number, count: number, plotWidth: number, labelWidth = 42): boolean {
  const every = Math.max(1, Math.ceil((count * labelWidth) / Math.max(plotWidth, 1)));
  return (count - 1 - index) % every === 0;
}

/**
 * The width a chart has on the page. A chart drawn at this width keeps its text the same size on a
 * phone, where a scaled-down drawing would shrink it until nobody could read it.
 */
export function useChartWidth(fallback: number): [(node: HTMLElement | null) => void, number] {
  const [node, setNode] = useState<HTMLElement | null>(null);
  const [width, setWidth] = useState(fallback);
  useEffect(() => {
    if (!node) return;
    const measure = () => {
      if (node.clientWidth > 0) setWidth(node.clientWidth);
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(node);
    return () => observer.disconnect();
  }, [node]);
  return [setNode, width];
}

/** A height that suits the width: never flat on a wide page, never tall and thin on a phone. */
export function chartHeight(width: number): number {
  return Math.round(Math.min(380, Math.max(230, width * 0.38)));
}

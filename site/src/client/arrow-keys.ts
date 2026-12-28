import { useRef, type KeyboardEvent } from 'react';

/**
 * Left, Right, Home and End for a row of buttons that picks one of several things. Returns the props of the button at
 * each place in the row. The button that a key moves to is picked at once.
 */
export function useArrowKeys(count: number, pick: (index: number) => void) {
  const buttons = useRef<Array<HTMLButtonElement | null>>([]);
  return (index: number) => ({
    ref: (button: HTMLButtonElement | null) => {
      buttons.current[index] = button;
    },
    onKeyDown: (e: KeyboardEvent) => {
      const targets: Record<string, number> = { ArrowLeft: (index - 1 + count) % count, ArrowRight: (index + 1) % count, Home: 0, End: count - 1 };
      const next = targets[e.key];
      if (next === undefined) return;
      e.preventDefault();
      pick(next);
      buttons.current[next]?.focus();
    },
  });
}

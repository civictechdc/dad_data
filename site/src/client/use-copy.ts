import { useEffect, useState, type RefObject } from 'react';

/** Copies text for the reader. If the browser blocks that, selects it in its box so they can copy it themselves. */
export function useCopy(box: RefObject<HTMLTextAreaElement | null>) {
  const [result, setResult] = useState<'copied' | 'failed' | null>(null);

  // The box may not be on the page yet when copying fails, so select its text after it is drawn.
  useEffect(() => {
    if (result === 'failed') box.current?.select();
  }, [result, box]);

  const copy = async (text: string) => {
    setResult(null);
    try {
      await navigator.clipboard.writeText(text);
      setResult('copied');
    } catch {
      setResult('failed');
    }
  };

  return { result, copy, clear: () => setResult(null) };
}

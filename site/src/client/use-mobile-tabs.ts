// Only expose tabpanel semantics when the corresponding mobile tablist is visible.
import { useEffect, useState } from 'react';

export function useMobileTabs(maxWidthPx: number): boolean {
  const [isMobileTabs, setIsMobileTabs] = useState(false);
  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return;
    const mq = window.matchMedia(`(max-width: ${maxWidthPx}px)`);
    const update = () => setIsMobileTabs(mq.matches);
    update();
    mq.addEventListener('change', update);
    return () => mq.removeEventListener('change', update);
  }, [maxWidthPx]);
  return isMobileTabs;
}

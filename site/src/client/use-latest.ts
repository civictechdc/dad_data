import { useCallback, useRef } from 'react';
import { trackClientError } from './telemetry';

function isAbortError(error: unknown): boolean {
  if (typeof DOMException !== 'undefined' && error instanceof DOMException && error.name === 'AbortError') return true;
  if (error instanceof Error && error.name === 'AbortError') return true;
  return typeof error === 'object' && error !== null && 'name' in error && (error as { name?: unknown }).name === 'AbortError';
}

/**
 * Follows one request at a time. When a newer one starts, the older answer is dropped, so a slow
 * reply can't replace the page the reader has since moved to.
 */
export function useLatest() {
  const newest = useRef(0);
  return useCallback(<T,>(request: Promise<T>, done: (value: T) => void, failed: (message: string) => void) => {
    const mine = ++newest.current;
    request.then(
      (value) => {
        if (mine === newest.current) done(value);
      },
      (e) => {
        if (mine === newest.current) {
          const message = e instanceof Error ? e.message : String(e);
          if (!isAbortError(e)) {
            const statusMatch = /\((\d{3})\)/.exec(message);
            const httpStatus = statusMatch ? Number(statusMatch[1]) : 0;
            const status = /not found/i.test(message) ? 'not_found' : httpStatus >= 400 ? 'http_error' : 'fetch_error';
            trackClientError({
              surface: 'data_fetch',
              action_name: 'use_latest',
              status,
              http_status: httpStatus,
            });
          }
          failed(message);
        }
      },
    );
  }, []);
}

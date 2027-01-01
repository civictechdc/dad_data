// Shared new-tab cue for links to public records and related sites.
import React from 'react';
import { trackOutboundClick } from '../telemetry';

export function RecordLink({ href, className, children }: {
  href: string;
  className?: string;
  children: React.ReactNode;
}) {
  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      onClick={() => trackOutboundClick(href, 'record_link')}
      className={className ?? 'inline-flex items-center min-h-[44px] min-w-[44px] gap-1 text-[var(--blue)] underline underline-offset-2'}
    >
      {children} <span aria-hidden="true">↗</span><span className="sr-only"> (opens in new tab)</span>
    </a>
  );
}

import React from 'react';
import { NotFound } from '../components/UiPrimitives';
import { usePageTitle } from '../site';

export function NotFoundPage() {
  usePageTitle('Page not found');
  return <NotFound />;
}

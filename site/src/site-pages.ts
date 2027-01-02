/**
 * The site's own pages, apart from those about a place, a topic, a finding or a table. Used for page titles in the saved site and
 * for search. `names` are what else people call the page or what is on it.
 */
export interface SitePage {
  path: string;
  title: string;
  description?: string;
  names: string[];
}

export const SITE_PAGES: SitePage[] = [
  { path: '/findings', title: 'Findings', names: ['what stands out', 'highlights', 'outliers'] },
  { path: '/topics', title: 'Topics', names: ['questions', 'subjects'] },
  { path: '/places', title: 'Places', names: ['every state and county', 'map'] },
  { path: '/places/zip', title: 'Find your ZIP code', names: ['postcode', 'address', 'city'] },
  { path: '/places/compare', title: 'Compare places', names: ['comparison', 'side by side', 'versus'] },
  { path: '/data', title: 'Data library', names: ['download data', 'datasets', 'tables', 'csv', 'parquet', 'spreadsheet', 'sources'] },
  { path: '/explore', title: 'Chart and compare', names: ['explore', 'chart every county', 'download csv'] },
  { path: '/wait-times', title: 'Live wait times', names: ['lines right now', 'Election Day busy hours'] },
  { path: '/how-we-know', title: 'How we know', names: ['methodology', 'methods', 'sources', 'checks', 'known errors', 'mistakes', 'corrections', 'cite', 'citation', 'api'] },
  {
    path: '/about',
    title: 'About this site and how to use it',
    description: 'Who this site is for, how to look up your county, and how to ask an AI assistant about it, step by step. No experience needed.',
    names: ['about', 'about us', 'contact', 'who made this', 'help', 'Civic Tech DC', 'AI assistant'],
  },
];

import test from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { DataPanels, PanelQuestions } from './components/DataPanels';

test('a topic page with many panels lists their questions first, in the order of the page', () => {
  const bars = [{ label: 'One', value: 1, formatted: '1' }];
  const table = { columns: ['State'], rows: [[{ text: 'Ohio' }]] };
  const panel = (id: string, wide: boolean) => ({ id, eyebrow: 'Survey', heading: `Question ${id}?`, text: 'Text.', ...(wide ? { table } : { bars }) });
  const groups = [[panel('a', false)], [panel('b', true), panel('c', false), panel('d', true), panel('e', false)]];
  const list = renderToStaticMarkup(<PanelQuestions groups={groups} />);
  const links = [...list.matchAll(/href="#([^"]+)"/g)].map((m) => m[1]);
  // Panels with bars come before the wide ones, so the list has them first too.
  const page = renderToStaticMarkup(<MemoryRouter>{groups.map((g, i) => <DataPanels key={i} panels={g} />)}</MemoryRouter>);
  assert.deepEqual(links, [...page.matchAll(/<h2 id="([^"]+)"/g)].map((m) => m[1]));
  assert.deepEqual(links, ['a', 'c', 'e', 'b', 'd'].map((id) => `panel-${id}-heading`));
  assert.equal(renderToStaticMarkup(<PanelQuestions groups={[groups[1]!]} />), '');
});

import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';

import { PRIMARY_NAV } from '../components/nav';
import {
  ActionRow,
  FollowUpPanel,
  STENNO_TABS,
  StennoHud,
  StennoPage,
  applyVocabularyPreview,
} from './StennoPage';
import type { StennoAction, StennoSummary } from '../lib/stenno-api';

const summary: StennoSummary = {
  total_meetings: 4,
  upcoming: 1,
  live: 1,
  completed: 2,
  open_action_items: { P0: 2, P1: 3, P2: 4 },
  vocabulary_terms: 5,
  synced_brain_notes: 2,
  supabase_configured: false,
};

const action: StennoAction = {
  id: 'act-1',
  meeting_id: 'mtg-1',
  meeting_title: 'Roadmap review',
  project_id: 'prj-1',
  title: 'Send the sample recap',
  owner: 'Jordan Lee',
  priority: 'P0',
  rank: 1,
  due_date: '2030-12-02',
  status: 'open',
  source_quote: 'send the recap',
  created_at: '2030-12-01T15:00:00Z',
  updated_at: '2030-12-01T15:00:00Z',
};

describe('Meetings workspace', () => {
  it('lists Stenno sections in the page and the shared navigation', () => {
    const html = renderToStaticMarkup(<StennoPage />).replace(/&amp;/g, '&');
    for (const tab of STENNO_TABS) {
      expect(html).toContain(tab.label);
    }
    expect(html).toContain('Stenno');
    const meetings = PRIMARY_NAV.find((item) => item.path === '/meetings');
    expect(meetings?.label).toBe('Meetings');
  });

  it('shows meeting counts and an unconfigured Supabase bridge', () => {
    const html = renderToStaticMarkup(<StennoHud summary={summary} />);
    expect(html).toContain('>4<');
    expect(html).toContain('Open P0');
    expect(html).toContain('>2<');
    expect(html).toContain('Brain notes');
    expect(html).toContain('Off');
  });

  it('renders a ranked action with its priority, owner, due date, and meeting', () => {
    const html = renderToStaticMarkup(<ActionRow action={action} />);
    expect(html).toContain('P0');
    expect(html).toContain('Send the sample recap');
    expect(html).toContain('Jordan Lee');
    expect(html).toContain('2030-12-02');
    expect(html).toContain('Roadmap review');
  });

  it('offers a copy control for the plain-text follow-up', () => {
    const html = renderToStaticMarkup(
      <FollowUpPanel subject="Follow-up: Roadmap review" body={'Hello,\n\nThanks for meeting.'} />,
    );
    expect(html).toContain('Copy');
    expect(html).toContain('Plain-text follow-up');
    expect(html).toContain('Hello,');
  });

  it('cleans interim speech with the personal vocabulary', () => {
    expect(applyVocabularyPreview('Jordon will send the recap', [
      { term: 'Jordon', replacement: 'Jordan Lee' },
    ])).toBe('Jordan Lee will send the recap');
  });
});

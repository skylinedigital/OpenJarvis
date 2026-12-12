import { apiFetch } from './api';

export interface StennoSummary {
  total_meetings: number;
  upcoming: number;
  live: number;
  completed: number;
  open_action_items: { P0: number; P1: number; P2: number };
  vocabulary_terms: number;
  synced_brain_notes: number;
  supabase_configured: boolean;
}

export interface StennoMeeting {
  id: string;
  title: string;
  project_id: string | null;
  scheduled_at: string | null;
  started_at: string | null;
  ended_at: string | null;
  status: string;
  attendees: string[];
  prep_brief: string;
  transcript: string;
  summary: string;
  decisions: string[];
  followup_subject: string;
  followup_body: string;
  brain_note_path: string;
  brain_note_slug: string;
  source: string;
  external_id: string | null;
  created_at: string;
  updated_at: string;
}

export interface StennoAction {
  id: string;
  meeting_id: string | null;
  meeting_title: string;
  project_id: string | null;
  title: string;
  owner: string;
  priority: string;
  rank: number;
  due_date: string | null;
  status: string;
  source_quote: string;
  created_at: string;
  updated_at: string;
}

export interface StennoVocabulary {
  id: string;
  term: string;
  replacement: string;
  category: string;
  notes: string;
  created_at: string;
}

export interface StennoCalendar {
  id: string;
  name: string;
  ics_url: string;
  last_synced_at: string | null;
  enabled: boolean;
}

export interface StennoCitation {
  meeting_id: string;
  title: string;
  excerpt: string;
}

export interface StennoAskResult {
  answer: string;
  citations: StennoCitation[];
  engine: string;
}

export interface StennoProcessResult {
  meeting: StennoMeeting;
  actions: StennoAction[];
  engine: string;
  brain_note_path: string;
  brain_error: string;
}

async function stennoRequest<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers: Record<string, string> = {
    ...((init.headers as Record<string, string> | undefined) ?? {}),
  };
  if (init.body && !headers['Content-Type']) {
    headers['Content-Type'] = 'application/json';
  }
  const response = await apiFetch(path, { ...init, headers });
  if (!response.ok) {
    let detail = `Meetings request failed (${response.status})`;
    try {
      const body = (await response.json()) as { detail?: string };
      if (body.detail) detail = body.detail;
    } catch {
      /* keep the status line */
    }
    throw new Error(detail);
  }
  return response.json() as Promise<T>;
}

export function fetchStennoSummary(): Promise<StennoSummary> {
  return stennoRequest<StennoSummary>('/v1/stenno/summary');
}

export function fetchStennoMeetings(): Promise<StennoMeeting[]> {
  return stennoRequest<{ meetings: StennoMeeting[] }>('/v1/stenno/meetings').then(
    (data) => data.meetings,
  );
}

export function createStennoMeeting(body: {
  title: string;
  project_id?: string | null;
  scheduled_at?: string | null;
  attendees?: string[];
  status?: string;
}): Promise<StennoMeeting> {
  return stennoRequest<StennoMeeting>('/v1/stenno/meetings', {
    method: 'POST',
    body: JSON.stringify(body),
  });
}

export function appendStennoTranscript(meetingId: string, text: string): Promise<StennoMeeting> {
  return stennoRequest<StennoMeeting>(`/v1/stenno/meetings/${meetingId}/transcript`, {
    method: 'POST',
    body: JSON.stringify({ text }),
  });
}

export function prepStennoMeeting(meetingId: string): Promise<{ meeting: StennoMeeting; engine: string }> {
  return stennoRequest(`/v1/stenno/meetings/${meetingId}/prep`, { method: 'POST' });
}

export function processStennoMeeting(meetingId: string): Promise<StennoProcessResult> {
  return stennoRequest(`/v1/stenno/meetings/${meetingId}/process`, { method: 'POST' });
}

export function deleteStennoMeeting(meetingId: string): Promise<{ deleted: boolean }> {
  return stennoRequest(`/v1/stenno/meetings/${meetingId}`, { method: 'DELETE' });
}

export function fetchStennoActions(query = ''): Promise<StennoAction[]> {
  const suffix = query ? `?${query}` : '';
  return stennoRequest<{ actions: StennoAction[] }>(`/v1/stenno/actions${suffix}`).then(
    (data) => data.actions,
  );
}

export function patchStennoAction(
  actionId: string,
  updates: Partial<Pick<StennoAction, 'status' | 'priority' | 'owner' | 'due_date' | 'title'>>,
): Promise<StennoAction> {
  return stennoRequest(`/v1/stenno/actions/${actionId}`, {
    method: 'PATCH',
    body: JSON.stringify(updates),
  });
}

export function askStennoMeetings(question: string): Promise<StennoAskResult> {
  return stennoRequest('/v1/stenno/ask', {
    method: 'POST',
    body: JSON.stringify({ question }),
  });
}

export function fetchStennoVocabulary(): Promise<StennoVocabulary[]> {
  return stennoRequest<{ vocabulary: StennoVocabulary[] }>('/v1/stenno/vocabulary').then(
    (data) => data.vocabulary,
  );
}

export function addStennoVocabulary(body: {
  term: string;
  replacement: string;
  category?: string;
  notes?: string;
}): Promise<StennoVocabulary> {
  return stennoRequest('/v1/stenno/vocabulary', {
    method: 'POST',
    body: JSON.stringify(body),
  });
}

export function deleteStennoVocabulary(vocabId: string): Promise<{ deleted: boolean }> {
  return stennoRequest(`/v1/stenno/vocabulary/${vocabId}`, { method: 'DELETE' });
}

export function fetchStennoCalendars(): Promise<StennoCalendar[]> {
  return stennoRequest<{ calendars: StennoCalendar[] }>('/v1/stenno/calendars').then(
    (data) => data.calendars,
  );
}

export function createStennoCalendar(name: string, icsUrl: string): Promise<StennoCalendar> {
  return stennoRequest('/v1/stenno/calendars', {
    method: 'POST',
    body: JSON.stringify({ name, ics_url: icsUrl, enabled: true }),
  });
}

export function deleteStennoCalendar(calendarId: string): Promise<{ deleted: boolean }> {
  return stennoRequest(`/v1/stenno/calendars/${calendarId}`, { method: 'DELETE' });
}

export function syncStennoCalendars(): Promise<{
  feeds: number;
  created: number;
  updated: number;
  errors: Array<{ id: string; message: string }>;
}> {
  return stennoRequest('/v1/stenno/calendars/sync', { method: 'POST' });
}

export function importStennoIcs(text: string): Promise<{ created: number; updated: number; events: number }> {
  return stennoRequest('/v1/stenno/calendars/import-ics', {
    method: 'POST',
    body: JSON.stringify({ text }),
  });
}

export function syncStennoSupabase(): Promise<{
  configured: boolean;
  message: string;
  synced_meetings?: number;
  synced_actions?: number;
  brain_notes?: number;
}> {
  return stennoRequest('/v1/stenno/sync-supabase', { method: 'POST' });
}

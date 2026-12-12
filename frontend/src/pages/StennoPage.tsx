import { useCallback, useEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { Link } from 'react-router';
import { CalendarClock, Copy, Loader2, Mic, Square } from 'lucide-react';
import { toast } from 'sonner';
import { fetchArgusProjects } from '../lib/api';
import type { ArgusProject } from '../lib/api';
import {
  addStennoVocabulary,
  appendStennoTranscript,
  askStennoMeetings,
  createStennoCalendar,
  createStennoMeeting,
  deleteStennoCalendar,
  deleteStennoMeeting,
  deleteStennoVocabulary,
  fetchStennoActions,
  fetchStennoCalendars,
  fetchStennoMeetings,
  fetchStennoSummary,
  fetchStennoVocabulary,
  importStennoIcs,
  patchStennoAction,
  prepStennoMeeting,
  processStennoMeeting,
  syncStennoCalendars,
  syncStennoSupabase,
} from '../lib/stenno-api';
import type {
  StennoAction,
  StennoAskResult,
  StennoCalendar,
  StennoMeeting,
  StennoSummary,
  StennoVocabulary,
} from '../lib/stenno-api';

export type StennoTab = 'today' | 'capture' | 'actions' | 'ask' | 'library';

export const STENNO_TABS: { id: StennoTab; label: string }[] = [
  { id: 'today', label: 'Today & Meetings' },
  { id: 'capture', label: 'Live Capture' },
  { id: 'actions', label: 'Action Items' },
  { id: 'ask', label: 'Ask Meetings' },
  { id: 'library', label: 'Calendar & Vocab' },
];

const EMPTY_SUMMARY: StennoSummary = {
  total_meetings: 0,
  upcoming: 0,
  live: 0,
  completed: 0,
  open_action_items: { P0: 0, P1: 0, P2: 0 },
  vocabulary_terms: 0,
  synced_brain_notes: 0,
  supabase_configured: false,
};

const cardStyle: CSSProperties = {
  background: 'var(--oj-surface-elevated)',
  border: '1px solid var(--oj-border)',
  borderRadius: 'var(--oj-radius-lg)',
  boxShadow: 'var(--oj-shadow)',
  color: 'var(--oj-text)',
};

const fieldStyle: CSSProperties = {
  background: 'var(--oj-bg)',
  color: 'var(--oj-text)',
  border: '1px solid var(--oj-border)',
  borderRadius: 'var(--oj-radius-sm)',
  fontFamily: 'var(--oj-font-sans)',
};

const primaryButton: CSSProperties = {
  background: 'var(--oj-accent)',
  color: 'var(--oj-accent-fg)',
  border: 'none',
  borderRadius: 'var(--oj-radius-sm)',
};

const quietButton: CSSProperties = {
  background: 'transparent',
  color: 'var(--oj-text)',
  border: '1px solid var(--oj-border)',
  borderRadius: 'var(--oj-radius-sm)',
};

interface CaptureResultEvent {
  resultIndex: number;
  results: {
    length: number;
    [index: number]: {
      isFinal: boolean;
      [index: number]: { transcript: string };
    };
  };
}

interface CaptureRecognition {
  continuous: boolean;
  interimResults: boolean;
  lang: string;
  onresult: ((event: CaptureResultEvent) => void) | null;
  onerror: ((event: { error?: string }) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
}

type RecognitionCtor = new () => CaptureRecognition;

function recognitionCtor(): RecognitionCtor | null {
  if (typeof window === 'undefined') return null;
  const host = window as unknown as {
    SpeechRecognition?: RecognitionCtor;
    webkitSpeechRecognition?: RecognitionCtor;
  };
  return host.SpeechRecognition ?? host.webkitSpeechRecognition ?? null;
}

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

export function applyVocabularyPreview(
  text: string,
  entries: Array<{ term: string; replacement: string }>,
): string {
  const ordered = [...entries].sort((left, right) => right.term.length - left.term.length);
  let updated = text;
  for (const entry of ordered) {
    if (!entry.term) continue;
    const pattern = new RegExp(`\\b${escapeRegExp(entry.term)}\\b`, 'gi');
    updated = updated.replace(pattern, entry.replacement);
  }
  return updated;
}

function toIso(value: string): string | null {
  if (!value) return null;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return null;
  return date.toISOString();
}

function priorityStyle(priority: string): CSSProperties {
  if (priority === 'P0') {
    return { background: 'var(--color-error)', color: 'var(--oj-bg)' };
  }
  if (priority === 'P1') {
    return { background: 'var(--color-warning)', color: 'var(--oj-bg)' };
  }
  return { background: 'var(--oj-accent)', color: 'var(--oj-accent-fg)' };
}

export function StennoHud({ summary }: { summary: StennoSummary }) {
  const open = summary.open_action_items;
  const items = [
    ['Meetings', String(summary.total_meetings)],
    ['Upcoming', String(summary.upcoming)],
    ['Live', String(summary.live)],
    ['Completed', String(summary.completed)],
    ['Open P0', String(open.P0)],
    ['Open P1', String(open.P1)],
    ['Open P2', String(open.P2)],
    ['Vocabulary', String(summary.vocabulary_terms)],
    ['Brain notes', String(summary.synced_brain_notes)],
    ['Supabase', summary.supabase_configured ? 'Configured' : 'Off'],
  ];
  return (
    <section className="grid gap-2 sm:grid-cols-2 lg:grid-cols-5" aria-label="Meetings status">
      {items.map(([label, value]) => (
        <div key={label} className="px-3 py-2" style={cardStyle}>
          <div className="text-[11px] uppercase tracking-wide" style={{ color: 'var(--oj-text-muted)' }}>
            {label}
          </div>
          <div className="mt-1 text-lg font-semibold">{value}</div>
        </div>
      ))}
    </section>
  );
}

export function ActionRow({
  action,
  onToggle,
}: {
  action: StennoAction;
  onToggle?: (action: StennoAction) => void;
}) {
  const done = action.status === 'done';
  return (
    <article className="flex flex-wrap items-center gap-3 px-3 py-2" style={cardStyle}>
      <button
        type="button"
        aria-label={`${done ? 'Reopen' : 'Complete'} ${action.title}`}
        onClick={() => onToggle?.(action)}
        className="px-2 py-1 text-xs cursor-pointer"
        style={quietButton}
      >
        {done ? 'Done' : 'Open'}
      </button>
      <span
        className="px-2 py-0.5 text-[11px] font-semibold"
        style={{ ...priorityStyle(action.priority), borderRadius: 'var(--oj-radius-sm)' }}
      >
        {action.priority}
      </span>
      <span className={`min-w-0 flex-1 text-sm ${done ? 'line-through' : ''}`}>{action.title}</span>
      {action.owner && (
        <span className="text-xs" style={{ color: 'var(--oj-text-muted)' }}>{action.owner}</span>
      )}
      {action.due_date && (
        <span className="text-xs" style={{ color: 'var(--oj-text-muted)' }}>{action.due_date}</span>
      )}
      {action.meeting_title && (
        <span className="text-xs" style={{ color: 'var(--oj-text-muted)' }}>{action.meeting_title}</span>
      )}
    </article>
  );
}

export function FollowUpPanel({ subject, body }: { subject: string; body: string }) {
  const text = [subject, body].filter(Boolean).join('\n\n');
  return (
    <section className="p-4 flex flex-col gap-2" style={cardStyle}>
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-sm font-medium">Plain-text follow-up</h3>
        <button
          type="button"
          className="inline-flex items-center gap-1 px-2 py-1 text-xs cursor-pointer"
          style={quietButton}
          onClick={() => {
            void navigator.clipboard?.writeText(text).then(
              () => toast.success('Follow-up copied'),
              () => toast.error('Could not copy the follow-up'),
            );
          }}
        >
          <Copy size={12} />
          Copy
        </button>
      </div>
      {subject && <p className="text-sm font-medium">{subject}</p>}
      <pre
        className="text-sm whitespace-pre-wrap"
        style={{ fontFamily: 'var(--oj-font-sans)', color: 'var(--oj-text)' }}
      >
        {body || 'Process the transcript to draft a follow-up.'}
      </pre>
    </section>
  );
}

function Panel({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="p-4 flex flex-col gap-2" style={cardStyle}>
      <h3 className="text-sm font-medium">{title}</h3>
      {children}
    </section>
  );
}

export function StennoPage() {
  const [tab, setTab] = useState<StennoTab>('today');
  const [summary, setSummary] = useState<StennoSummary>(EMPTY_SUMMARY);
  const [meetings, setMeetings] = useState<StennoMeeting[]>([]);
  const [actions, setActions] = useState<StennoAction[]>([]);
  const [vocabulary, setVocabulary] = useState<StennoVocabulary[]>([]);
  const [calendars, setCalendars] = useState<StennoCalendar[]>([]);
  const [projects, setProjects] = useState<ArgusProject[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [title, setTitle] = useState('');
  const [when, setWhen] = useState('');
  const [attendees, setAttendees] = useState('');
  const [projectId, setProjectId] = useState('');
  const [question, setQuestion] = useState('');
  const [answer, setAnswer] = useState<StennoAskResult | null>(null);
  const [actionFilter, setActionFilter] = useState('all');
  const [feedName, setFeedName] = useState('');
  const [feedUrl, setFeedUrl] = useState('');
  const [term, setTerm] = useState('');
  const [replacement, setReplacement] = useState('');
  const [listening, setListening] = useState(false);
  const [interim, setInterim] = useState('');
  const [micError, setMicError] = useState('');
  const [note, setNote] = useState('');
  const recognitionRef = useRef<CaptureRecognition | null>(null);
  const listeningRef = useRef(false);

  const refresh = useCallback(async () => {
    const [nextSummary, nextMeetings, nextActions, nextVocab, nextCalendars, nextProjects] =
      await Promise.all([
        fetchStennoSummary(),
        fetchStennoMeetings(),
        fetchStennoActions(),
        fetchStennoVocabulary(),
        fetchStennoCalendars(),
        fetchArgusProjects().catch(() => [] as ArgusProject[]),
      ]);
    setSummary(nextSummary);
    setMeetings(nextMeetings);
    setActions(nextActions);
    setVocabulary(nextVocab);
    setCalendars(nextCalendars);
    setProjects(nextProjects);
  }, []);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    refresh()
      .then(() => {
        if (!cancelled) setError('');
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err.message : 'Unable to load meetings');
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
      recognitionRef.current?.stop();
    };
  }, [refresh]);

  const run = async (label: string, action: () => Promise<unknown>) => {
    setBusy(true);
    try {
      await action();
      await refresh();
      setError('');
      if (label) toast.success(label);
    } catch (err: unknown) {
      const message = err instanceof Error ? err.message : 'Meetings request failed';
      setError(message);
      toast.error(message);
    } finally {
      setBusy(false);
    }
  };

  const selected = meetings.find((meeting) => meeting.id === selectedId) ?? null;
  const visibleActions = actions.filter((action) => (
    actionFilter === 'all' ? action.status !== 'dismissed' : action.priority === actionFilter
  ));

  const rememberMeeting = (meeting: StennoMeeting) => {
    setSelectedId(meeting.id);
    setMeetings((current) => {
      const rest = current.filter((item) => item.id !== meeting.id);
      return [meeting, ...rest];
    });
  };

  const createMeeting = () => {
    const people = attendees.split(',').map((item) => item.trim()).filter(Boolean);
    void run('Meeting created', async () => {
      const created = await createStennoMeeting({
        title: title.trim(),
        attendees: people,
        scheduled_at: toIso(when),
        project_id: projectId || null,
      });
      setSelectedId(created.id);
      setTitle('');
      setWhen('');
      setAttendees('');
    });
  };

  const stopMic = () => {
    listeningRef.current = false;
    recognitionRef.current?.stop();
    recognitionRef.current = null;
    setListening(false);
    setInterim('');
  };

  const startMic = async () => {
    setMicError('');
    let meeting = selected;
    if (!meeting) {
      meeting = await createStennoMeeting({
        title: title.trim() || 'Live capture',
        attendees: attendees.split(',').map((item) => item.trim()).filter(Boolean),
        project_id: projectId || null,
        status: 'live',
      });
      rememberMeeting(meeting);
    }
    const Ctor = recognitionCtor();
    if (!Ctor) {
      setMicError('This browser has no Web Speech API. Type a note below instead.');
      return;
    }
    const recognition = new Ctor();
    recognition.continuous = true;
    recognition.interimResults = true;
    recognition.lang = 'en-US';
    const meetingId = meeting.id;
    recognition.onresult = (event) => {
      let pending = '';
      const finals: string[] = [];
      for (let index = event.resultIndex; index < event.results.length; index += 1) {
        const piece = event.results[index][0]?.transcript ?? '';
        if (event.results[index].isFinal) finals.push(piece);
        else pending += piece;
      }
      setInterim(applyVocabularyPreview(pending, vocabulary));
      if (!finals.length) return;
      const text = applyVocabularyPreview(finals.join(' '), vocabulary);
      void appendStennoTranscript(meetingId, text)
        .then((updated) => rememberMeeting(updated))
        .catch((err: unknown) => {
          setMicError(err instanceof Error ? err.message : 'Could not save transcript');
        });
    };
    recognition.onerror = (event) => {
      setMicError(event.error || 'Microphone error');
    };
    recognition.onend = () => {
      if (listeningRef.current) {
        try {
          recognition.start();
        } catch {
          listeningRef.current = false;
          setListening(false);
        }
      }
    };
    recognitionRef.current = recognition;
    listeningRef.current = true;
    recognition.start();
    setListening(true);
  };

  const saveNote = () => {
    if (!selected || !note.trim()) return;
    void run('', async () => {
      const updated = await appendStennoTranscript(
        selected.id,
        applyVocabularyPreview(note, vocabulary),
      );
      rememberMeeting(updated);
      setNote('');
    });
  };

  const finishCapture = () => {
    if (!selected) return;
    stopMic();
    void run('Meeting processed into the Brain', async () => {
      const result = await processStennoMeeting(selected.id);
      rememberMeeting(result.meeting);
      setTab('today');
    });
  };

  return (
    <div
      className="flex-1 overflow-y-auto px-4 py-6 sm:px-6"
      style={{ fontFamily: 'var(--oj-font-sans)', color: 'var(--oj-text)' }}
    >
      <div className="max-w-6xl mx-auto w-full flex flex-col gap-5">
        <header className="flex items-start justify-between gap-4">
          <div>
            <div className="flex items-center gap-2">
              <CalendarClock size={18} style={{ color: 'var(--oj-accent)' }} />
              <h1 className="text-lg font-semibold">Meetings</h1>
              <span
                className="text-[11px] px-2 py-0.5"
                style={{
                  color: 'var(--oj-accent-fg)',
                  background: 'var(--oj-accent)',
                  borderRadius: 'var(--oj-radius-sm)',
                }}
              >
                Stenno
              </span>
            </div>
            <p className="text-sm mt-1 max-w-2xl" style={{ color: 'var(--oj-text-muted)' }}>
              Capture a meeting, rank the follow-ups, and file the notes in the Memory Brain.
            </p>
          </div>
          {loading && <Loader2 size={16} className="animate-spin" style={{ color: 'var(--oj-text-muted)' }} />}
        </header>

        {error && (
          <div
            className="px-3 py-2 text-sm"
            style={{
              ...cardStyle,
              color: 'var(--color-error)',
              borderColor: 'var(--color-error)',
            }}
          >
            {error}
          </div>
        )}

        <StennoHud summary={summary} />

        <div className="flex flex-wrap gap-2" role="tablist" aria-label="Meetings sections">
          {STENNO_TABS.map((item) => {
            const active = tab === item.id;
            return (
              <button
                key={item.id}
                type="button"
                role="tab"
                aria-selected={active}
                onClick={() => setTab(item.id)}
                className="px-3 py-1.5 text-sm cursor-pointer"
                style={{
                  background: active ? 'var(--oj-accent)' : 'transparent',
                  color: active ? 'var(--oj-accent-fg)' : 'var(--oj-text-muted)',
                  border: '1px solid var(--oj-border)',
                  borderRadius: 'var(--oj-radius-md)',
                }}
              >
                {item.label}
              </button>
            );
          })}
        </div>

        {loading ? (
          <p className="text-sm" style={{ color: 'var(--oj-text-muted)' }}>Loading meetings…</p>
        ) : (
          <>
            {tab === 'today' && (
              <div className="grid gap-4 lg:grid-cols-[280px_minmax(0,1fr)]">
                <div className="flex flex-col gap-3">
                  <form
                    className="p-3 flex flex-col gap-2"
                    style={cardStyle}
                    onSubmit={(event) => {
                      event.preventDefault();
                      createMeeting();
                    }}
                  >
                    <h2 className="text-sm font-medium">Create meeting</h2>
                    <input
                      aria-label="Meeting title"
                      value={title}
                      onChange={(event) => setTitle(event.target.value)}
                      placeholder="Title"
                      className="px-2 py-1.5 text-sm outline-none"
                      style={fieldStyle}
                      required
                    />
                    <input
                      aria-label="Scheduled time"
                      type="datetime-local"
                      value={when}
                      onChange={(event) => setWhen(event.target.value)}
                      className="px-2 py-1.5 text-sm outline-none"
                      style={fieldStyle}
                    />
                    <input
                      aria-label="Attendees"
                      value={attendees}
                      onChange={(event) => setAttendees(event.target.value)}
                      placeholder="Attendees, comma separated"
                      className="px-2 py-1.5 text-sm outline-none"
                      style={fieldStyle}
                    />
                    <select
                      aria-label="Argus project"
                      value={projectId}
                      onChange={(event) => setProjectId(event.target.value)}
                      className="px-2 py-1.5 text-sm outline-none"
                      style={fieldStyle}
                    >
                      <option value="">No Argus project</option>
                      {projects.map((project) => (
                        <option key={project.id} value={project.id}>{project.name}</option>
                      ))}
                    </select>
                    <button type="submit" disabled={busy} className="px-3 py-1.5 text-sm cursor-pointer" style={primaryButton}>
                      Create meeting
                    </button>
                  </form>
                  <div className="flex flex-col gap-2">
                    {meetings.length === 0 && (
                      <p className="text-sm" style={{ color: 'var(--oj-text-muted)' }}>No meetings yet.</p>
                    )}
                    {meetings.map((meeting) => (
                      <button
                        key={meeting.id}
                        type="button"
                        onClick={() => setSelectedId(meeting.id)}
                        className="px-3 py-2 text-left cursor-pointer"
                        style={{
                          ...cardStyle,
                          borderColor: meeting.id === selectedId ? 'var(--oj-accent)' : 'var(--oj-border)',
                        }}
                      >
                        <div className="text-sm font-medium">{meeting.title}</div>
                        <div className="text-xs mt-1" style={{ color: 'var(--oj-text-muted)' }}>
                          {meeting.status}
                          {meeting.scheduled_at ? ` · ${meeting.scheduled_at}` : ''}
                        </div>
                      </button>
                    ))}
                  </div>
                </div>
                {selected ? (
                  <div className="flex flex-col gap-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <h2 className="text-base font-semibold">{selected.title}</h2>
                      <div className="flex flex-wrap gap-2">
                        <button
                          type="button"
                          disabled={busy}
                          className="px-3 py-1.5 text-sm cursor-pointer"
                          style={primaryButton}
                          onClick={() => {
                            void run('Pre-meeting brief ready', async () => {
                              const result = await prepStennoMeeting(selected.id);
                              rememberMeeting(result.meeting);
                            });
                          }}
                        >
                          Generate pre-meeting brief
                        </button>
                        <button
                          type="button"
                          className="px-3 py-1.5 text-sm cursor-pointer"
                          style={quietButton}
                          onClick={() => {
                            void run('Meeting deleted', async () => {
                              await deleteStennoMeeting(selected.id);
                              setSelectedId(null);
                            });
                          }}
                        >
                          Delete
                        </button>
                      </div>
                    </div>
                    <Panel title="Prep brief">
                      <p className="text-sm whitespace-pre-wrap">{selected.prep_brief || 'No brief yet.'}</p>
                    </Panel>
                    <Panel title="Transcript">
                      <p className="text-sm whitespace-pre-wrap">{selected.transcript || 'No transcript yet.'}</p>
                    </Panel>
                    <Panel title="Structured notes">
                      <p className="text-sm whitespace-pre-wrap">{selected.summary || 'No summary yet.'}</p>
                    </Panel>
                    <Panel title="Decisions">
                      {selected.decisions.length === 0 && (
                        <p className="text-sm" style={{ color: 'var(--oj-text-muted)' }}>No decisions yet.</p>
                      )}
                      <ul className="text-sm list-disc pl-4">
                        {selected.decisions.map((item) => <li key={item}>{item}</li>)}
                      </ul>
                    </Panel>
                    <FollowUpPanel subject={selected.followup_subject} body={selected.followup_body} />
                    <Panel title="Brain note">
                      {selected.brain_note_path ? (
                        <div className="text-sm flex flex-col gap-1">
                          <Link to="/brain" style={{ color: 'var(--oj-accent)' }}>Open Memory Brain</Link>
                          <span style={{ color: 'var(--oj-text-muted)' }}>{selected.brain_note_slug || selected.brain_note_path}</span>
                        </div>
                      ) : (
                        <p className="text-sm" style={{ color: 'var(--oj-text-muted)' }}>
                          Process the meeting to sync a Markdown note.
                        </p>
                      )}
                    </Panel>
                  </div>
                ) : (
                  <p className="text-sm" style={{ color: 'var(--oj-text-muted)' }}>
                    Select a meeting to see the brief, transcript, notes, and follow-up.
                  </p>
                )}
              </div>
            )}

            {tab === 'capture' && (
              <div className="flex flex-col gap-3">
                <section className="p-4 flex flex-col gap-3" style={cardStyle}>
                  <div className="flex flex-wrap items-center gap-2">
                    <Mic size={16} style={{ color: 'var(--oj-accent)' }} />
                    <h2 className="text-sm font-medium">Live capture</h2>
                    <select
                      aria-label="Capture meeting"
                      value={selectedId ?? ''}
                      onChange={(event) => setSelectedId(event.target.value || null)}
                      className="px-2 py-1.5 text-sm outline-none"
                      style={fieldStyle}
                    >
                      <option value="">New live capture</option>
                      {meetings.map((meeting) => (
                        <option key={meeting.id} value={meeting.id}>{meeting.title}</option>
                      ))}
                    </select>
                  </div>
                  <div className="flex flex-wrap gap-2">
                    <button
                      type="button"
                      className="px-3 py-1.5 text-sm cursor-pointer"
                      style={primaryButton}
                      onClick={() => { void startMic().catch((err: unknown) => setMicError(err instanceof Error ? err.message : 'Microphone failed')); }}
                      disabled={listening}
                    >
                      Start mic
                    </button>
                    <button
                      type="button"
                      className="px-3 py-1.5 text-sm cursor-pointer"
                      style={quietButton}
                      onClick={stopMic}
                      disabled={!listening}
                    >
                      Pause
                    </button>
                    <button
                      type="button"
                      className="inline-flex items-center gap-1 px-3 py-1.5 text-sm cursor-pointer"
                      style={quietButton}
                      onClick={stopMic}
                    >
                      <Square size={12} />
                      Stop
                    </button>
                    <button
                      type="button"
                      className="px-3 py-1.5 text-sm cursor-pointer"
                      style={primaryButton}
                      disabled={!selected || busy}
                      onClick={finishCapture}
                    >
                      Finish & Process to Brain
                    </button>
                  </div>
                  {micError && <p className="text-sm" style={{ color: 'var(--color-error)' }}>{micError}</p>}
                  <p className="text-sm" style={{ color: 'var(--oj-text-muted)' }}>
                    {listening ? 'Listening…' : 'Microphone is idle.'} Personal vocabulary is applied to each saved phrase.
                  </p>
                  {interim && (
                    <p className="text-sm italic" style={{ color: 'var(--oj-text-muted)' }}>{interim}</p>
                  )}
                  <p className="text-sm whitespace-pre-wrap">{selected?.transcript || 'No transcript yet.'}</p>
                  <textarea
                    aria-label="Manual note"
                    value={note}
                    onChange={(event) => setNote(event.target.value)}
                    placeholder="Add a manual note"
                    className="px-2 py-1.5 text-sm outline-none min-h-20"
                    style={fieldStyle}
                  />
                  <button type="button" className="self-start px-3 py-1.5 text-sm cursor-pointer" style={quietButton} onClick={saveNote}>
                    Save note
                  </button>
                </section>
              </div>
            )}

            {tab === 'actions' && (
              <div className="flex flex-col gap-3">
                <div className="flex flex-wrap gap-2">
                  {['all', 'P0', 'P1', 'P2'].map((priority) => (
                    <button
                      key={priority}
                      type="button"
                      className="px-2 py-1 text-xs cursor-pointer"
                      style={actionFilter === priority ? primaryButton : quietButton}
                      onClick={() => setActionFilter(priority)}
                    >
                      {priority === 'all' ? 'All priorities' : priority}
                    </button>
                  ))}
                </div>
                {visibleActions.length === 0 && (
                  <p className="text-sm" style={{ color: 'var(--oj-text-muted)' }}>No action items in this list.</p>
                )}
                {visibleActions.map((action) => (
                  <ActionRow
                    key={action.id}
                    action={action}
                    onToggle={(item) => {
                      void run('', () => patchStennoAction(item.id, {
                        status: item.status === 'done' ? 'open' : 'done',
                      }));
                    }}
                  />
                ))}
              </div>
            )}

            {tab === 'ask' && (
              <form
                className="p-4 flex flex-col gap-3"
                style={cardStyle}
                onSubmit={(event) => {
                  event.preventDefault();
                  void run('', async () => {
                    setAnswer(await askStennoMeetings(question));
                  });
                }}
              >
                <h2 className="text-sm font-medium">Ask your meetings</h2>
                <textarea
                  aria-label="Question"
                  value={question}
                  onChange={(event) => setQuestion(event.target.value)}
                  placeholder="What did we decide?"
                  className="px-2 py-1.5 text-sm outline-none min-h-20"
                  style={fieldStyle}
                  required
                />
                <button type="submit" disabled={busy} className="self-start px-3 py-1.5 text-sm cursor-pointer" style={primaryButton}>
                  Ask
                </button>
                {answer && (
                  <div className="flex flex-col gap-2">
                    <p className="text-sm whitespace-pre-wrap">{answer.answer}</p>
                    {answer.citations.map((citation) => (
                      <button
                        key={`${citation.meeting_id}-${citation.excerpt.slice(0, 24)}`}
                        type="button"
                        className="text-left text-sm cursor-pointer"
                        style={{ color: 'var(--oj-accent)', background: 'transparent', border: 'none' }}
                        onClick={() => {
                          setSelectedId(citation.meeting_id);
                          setTab('today');
                        }}
                      >
                        {citation.title}
                      </button>
                    ))}
                  </div>
                )}
              </form>
            )}

            {tab === 'library' && (
              <div className="grid gap-4 lg:grid-cols-2">
                <form
                  className="p-4 flex flex-col gap-2"
                  style={cardStyle}
                  onSubmit={(event) => {
                    event.preventDefault();
                    void run('Calendar feed saved', async () => {
                      await createStennoCalendar(feedName.trim(), feedUrl.trim());
                      setFeedName('');
                      setFeedUrl('');
                    });
                  }}
                >
                  <h2 className="text-sm font-medium">ICS feed</h2>
                  <input
                    aria-label="Feed name"
                    value={feedName}
                    onChange={(event) => setFeedName(event.target.value)}
                    placeholder="Feed name"
                    className="px-2 py-1.5 text-sm outline-none"
                    style={fieldStyle}
                    required
                  />
                  <input
                    aria-label="ICS URL"
                    value={feedUrl}
                    onChange={(event) => setFeedUrl(event.target.value)}
                    placeholder="https://calendar.example.test/feed.ics"
                    className="px-2 py-1.5 text-sm outline-none"
                    style={fieldStyle}
                    required
                  />
                  <div className="flex flex-wrap gap-2">
                    <button type="submit" className="px-3 py-1.5 text-sm cursor-pointer" style={primaryButton}>Add feed</button>
                    <button
                      type="button"
                      className="px-3 py-1.5 text-sm cursor-pointer"
                      style={quietButton}
                      onClick={() => { void run('Calendars synced', () => syncStennoCalendars()); }}
                    >
                      Sync feeds
                    </button>
                  </div>
                  <label className="text-sm" style={{ color: 'var(--oj-text-muted)' }}>
                    Upload .ics
                    <input
                      aria-label="Upload ICS file"
                      type="file"
                      accept=".ics,text/calendar"
                      className="block mt-1 text-sm"
                      onChange={(event) => {
                        const file = event.target.files?.[0];
                        if (!file) return;
                        void run('Calendar imported', async () => {
                          await importStennoIcs(await file.text());
                        });
                      }}
                    />
                  </label>
                  {calendars.map((calendar) => (
                    <div key={calendar.id} className="flex items-center justify-between gap-2 text-sm">
                      <span className="truncate">{calendar.name}</span>
                      <button
                        type="button"
                        className="text-xs cursor-pointer"
                        style={quietButton}
                        onClick={() => { void run('Feed removed', () => deleteStennoCalendar(calendar.id)); }}
                      >
                        Remove
                      </button>
                    </div>
                  ))}
                </form>
                <div className="flex flex-col gap-3">
                  <form
                    className="p-4 flex flex-col gap-2"
                    style={cardStyle}
                    onSubmit={(event) => {
                      event.preventDefault();
                      void run('Vocabulary saved', async () => {
                        await addStennoVocabulary({ term: term.trim(), replacement: replacement.trim(), category: 'name' });
                        setTerm('');
                        setReplacement('');
                      });
                    }}
                  >
                    <h2 className="text-sm font-medium">Personal vocabulary</h2>
                    <input
                      aria-label="Vocabulary term"
                      value={term}
                      onChange={(event) => setTerm(event.target.value)}
                      placeholder="Heard as"
                      className="px-2 py-1.5 text-sm outline-none"
                      style={fieldStyle}
                      required
                    />
                    <input
                      aria-label="Vocabulary replacement"
                      value={replacement}
                      onChange={(event) => setReplacement(event.target.value)}
                      placeholder="Replace with"
                      className="px-2 py-1.5 text-sm outline-none"
                      style={fieldStyle}
                    />
                    <button type="submit" className="self-start px-3 py-1.5 text-sm cursor-pointer" style={primaryButton}>
                      Add term
                    </button>
                    {vocabulary.map((entry) => (
                      <div key={entry.id} className="flex items-center justify-between gap-2 text-sm">
                        <span>{entry.term} → {entry.replacement}</span>
                        <button
                          type="button"
                          className="text-xs cursor-pointer"
                          style={quietButton}
                          onClick={() => { void run('Term removed', () => deleteStennoVocabulary(entry.id)); }}
                        >
                          Remove
                        </button>
                      </div>
                    ))}
                  </form>
                  <section className="p-4 flex flex-col gap-2" style={cardStyle}>
                    <h2 className="text-sm font-medium">Stenno Supabase</h2>
                    <p className="text-sm" style={{ color: 'var(--oj-text-muted)' }}>
                      {summary.supabase_configured
                        ? 'The bridge is configured. Sync pulls meetings into OpenJarvis.'
                        : 'Optional. Set STENNO_SUPABASE_URL and STENNO_SUPABASE_SERVICE_KEY to enable sync.'}
                    </p>
                    <button
                      type="button"
                      className="self-start px-3 py-1.5 text-sm cursor-pointer"
                      style={primaryButton}
                      onClick={() => {
                        void run('Supabase sync finished', () => syncStennoSupabase());
                      }}
                    >
                      Sync Supabase
                    </button>
                  </section>
                </div>
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}

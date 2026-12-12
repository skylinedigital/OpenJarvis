/** Live Central Brain graph returned by GET /v1/neural/topology. */

export type AgentLiveStatus = 'running' | 'pending_approval' | 'recent' | 'idle';

export type EdgeKind =
  | 'brain_db'
  | 'agent_brain'
  | 'agent_project'
  | 'project_brain'
  | 'project_project';

export type StoreHealth = 'ok' | 'degraded' | 'offline';

export interface NeuralCore {
  id: 'central-brain';
  note_count: number;
  wikilink_count: number;
  tag_count: number;
  active_recall: boolean;
  autonomy_enabled: boolean;
  today_spend_usd: number;
  budget_usd: number;
}

export interface NeuralDatabase {
  id: string;
  label: string;
  kind: 'database';
  count: number;
  unit: string;
  health: StoreHealth;
  detail: string;
}

export interface NeuralAgent {
  id: string;
  codename: string;
  name: string;
  role: string;
  model: string;
  is_enabled: boolean;
  requires_approval: boolean;
  status: AgentLiveStatus;
  assigned_count: number;
  last_run_at: number | null;
  recent_task_status: string | null;
}

export interface NeuralProject {
  id: string;
  name: string;
  slug: string;
  category: string;
  tags: string[];
  is_active: boolean;
  url: string;
  health_score: number | null;
  assigned_agent_count: number;
  brain_note_path: string | null;
  recent_activity_score: number;
  description: string;
}

export interface NeuralEdge {
  id: string;
  source: string;
  target: string;
  kind: EdgeKind;
  energy: number;
  active: boolean;
}

export interface NeuralActivity {
  id: string;
  kind: string;
  title: string;
  detail: string;
  at: number;
  node_id: string;
}

export interface NeuralTopology {
  core: NeuralCore;
  databases: NeuralDatabase[];
  agents: NeuralAgent[];
  projects: NeuralProject[];
  edges: NeuralEdge[];
  activity_feed: NeuralActivity[];
}

export interface NeuralFilters {
  projects: boolean;
  agents: boolean;
  databases: boolean;
  projectEdges: boolean;
  agentEdges: boolean;
  activeOnly: boolean;
  category: string;
}

export const DEFAULT_FILTERS: NeuralFilters = {
  projects: true,
  agents: true,
  databases: true,
  projectEdges: true,
  agentEdges: true,
  activeOnly: false,
  category: '',
};

export interface VoiceOption {
  voiceURI: string;
  name: string;
  lang: string;
}

export type VoicePhase = 'idle' | 'listening' | 'thinking' | 'speaking';

/** Snapshot plus commands shared by the voice hook and the command bar. */
export interface VoiceControl {
  recognitionReady: boolean;
  synthesisReady: boolean;
  listening: boolean;
  talking: boolean;
  speaking: boolean;
  interim: string;
  autoSpeak: boolean;
  voices: VoiceOption[];
  voiceURI: string;
  rate: number;
  error: string | null;
  phase: VoicePhase;
  toggleTalk: () => void;
  stopTalk: () => void;
  toggleDictation: () => void;
  stopDictation: () => void;
  speak: (text: string) => void;
  cancelSpeech: () => void;
  toggleAutoSpeak: () => void;
  setVoiceURI: (voiceURI: string) => void;
  setRate: (rate: number) => void;
}

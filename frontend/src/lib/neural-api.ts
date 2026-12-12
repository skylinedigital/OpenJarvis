import { apiFetch } from './api';
import type { NeuralTopology } from './neural-types';

export function fetchNeuralTopology(): Promise<NeuralTopology> {
  return apiFetch('/v1/neural/topology').then(async (response) => {
    if (!response.ok) {
      throw new Error(`Topology request failed (${response.status})`);
    }
    return response.json() as Promise<NeuralTopology>;
  });
}

/** Ground a spoken prompt in the live map without pasting private prompts. */
export function neuralContext(topology: NeuralTopology): string {
  const { core } = topology;
  const agents = topology.agents
    .map((agent) => `${agent.codename} (${agent.status}, ${agent.role || 'agent'})`)
    .join('; ');
  const projects = topology.projects
    .map((project) => `${project.name} [${project.category || 'uncategorized'}]`)
    .join('; ');
  return [
    'You are OpenJarvis speaking as the Central Brain.',
    'Use only this live status. Do not invent ventures, clients, or credentials.',
    `Notes ${core.note_count}, wikilinks ${core.wikilink_count}, tags ${core.tag_count}.`,
    `Recall is ${core.active_recall ? 'on' : 'off'}. Autonomy is ${core.autonomy_enabled ? 'on' : 'off'}.`,
    `Spend $${core.today_spend_usd.toFixed(2)} of $${core.budget_usd.toFixed(2)} today.`,
    `Agents: ${agents || 'none'}.`,
    `Projects: ${projects || 'none'}.`,
  ].join('\n');
}

export async function askNeuralBrain(
  model: string,
  context: string,
  prompt: string,
): Promise<string> {
  const response = await apiFetch('/v1/chat/completions', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      model: model || 'default',
      stream: false,
      temperature: 0.4,
      max_tokens: 700,
      messages: [
        { role: 'system', content: context },
        { role: 'user', content: prompt },
      ],
    }),
  });
  if (!response.ok) {
    throw new Error(`Central Brain request failed (${response.status})`);
  }
  const data = await response.json() as {
    choices?: Array<{ message?: { content?: string } }>;
  };
  const content = data.choices?.[0]?.message?.content?.trim() ?? '';
  if (!content) throw new Error('Central Brain returned an empty reply');
  return content;
}

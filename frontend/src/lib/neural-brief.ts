import type { NeuralTopology } from './neural-types';

/** A short spoken status briefing from the live map. No model call required. */
export function composeBriefing(topology: NeuralTopology): string {
  const { core } = topology;
  const running = topology.agents
    .filter((agent) => agent.status === 'running')
    .map((agent) => agent.codename);
  const pending = topology.agents
    .filter((agent) => agent.status === 'pending_approval')
    .map((agent) => agent.codename);
  const activeProjects = topology.projects.filter((project) => project.is_active).length;
  const hot = [...topology.projects]
    .sort((a, b) => b.recent_activity_score - a.recent_activity_score)
    .slice(0, 3)
    .map((project) => project.name);
  const parts = [
    `Central Brain briefing. ${core.note_count} notes, ${core.wikilink_count} wikilinks, and ${core.tag_count} tags.`,
    `Recall is ${core.active_recall ? 'on' : 'off'}. Autonomy is ${core.autonomy_enabled ? 'on' : 'off'}.`,
    `Today's spend is ${core.today_spend_usd.toFixed(2)} dollars of a ${core.budget_usd.toFixed(2)} dollar budget.`,
    `${topology.agents.length} agents and ${activeProjects} active projects are on the map.`,
    running.length ? `Running now: ${running.join(', ')}.` : 'No agents are running.',
  ];
  if (pending.length) parts.push(`Waiting for approval: ${pending.join(', ')}.`);
  if (hot.length) parts.push(`Most recently active projects: ${hot.join(', ')}.`);
  return parts.join(' ');
}

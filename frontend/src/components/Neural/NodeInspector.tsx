import { Link } from 'react-router';
import type { NeuralTopology } from '../../lib/neural-types';

interface Props {
  topology: NeuralTopology;
  selectedId: string;
  onClose: () => void;
}

export function NodeInspector({ topology, selectedId, onClose }: Props) {
  const agent = topology.agents.find((item) => item.id === selectedId);
  const project = topology.projects.find((item) => item.id === selectedId);
  const database = topology.databases.find((item) => item.id === selectedId);
  const core = selectedId === topology.core.id ? topology.core : null;
  const assignedAgents = project
    ? topology.edges
      .filter((edge) => edge.kind === 'agent_project' && edge.target === project.id)
      .map((edge) => topology.agents.find((item) => item.id === edge.source))
      .filter((item) => item != null)
    : [];
  const assignedProjects = agent
    ? topology.edges
      .filter((edge) => edge.kind === 'agent_project' && edge.source === agent.id)
      .map((edge) => topology.projects.find((item) => item.id === edge.target))
      .filter((item) => item != null)
    : [];
  const recent = topology.activity_feed.filter((item) => item.node_id === selectedId).slice(0, 4);
  const title = core
    ? 'Central Brain'
    : agent?.codename || project?.name || database?.label || 'Node';

  return (
    <aside className="oj-inspector oj-glass" aria-label="Node inspector">
      <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8 }}>
        <h2>{title}</h2>
        <button type="button" onClick={onClose} aria-label="Close inspector">Close</button>
      </div>
      {core && (
        <dl>
          <dt>Notes</dt><dd>{core.note_count}</dd>
          <dt>Wikilinks</dt><dd>{core.wikilink_count}</dd>
          <dt>Tags</dt><dd>{core.tag_count}</dd>
          <dt>Recall</dt><dd>{core.active_recall ? 'On' : 'Off'}</dd>
          <dt>Autonomy</dt><dd>{core.autonomy_enabled ? 'On' : 'Off'}</dd>
          <dt>Spend</dt><dd>${core.today_spend_usd.toFixed(2)} / ${core.budget_usd.toFixed(2)}</dd>
        </dl>
      )}
      {database && (
        <dl>
          <dt>Count</dt><dd>{database.count} {database.unit}</dd>
          <dt>Health</dt><dd>{database.health}</dd>
          <dt>Detail</dt><dd>{database.detail}</dd>
        </dl>
      )}
      {agent && (
        <dl>
          <dt>Name</dt><dd>{agent.name}</dd>
          <dt>Role</dt><dd>{agent.role || '—'}</dd>
          <dt>Model</dt><dd>{agent.model || '—'}</dd>
          <dt>Status</dt><dd>{agent.status.replace(/_/g, ' ')}</dd>
          <dt>Enabled</dt><dd>{agent.is_enabled ? 'Yes' : 'No'}</dd>
          <dt>Approval</dt><dd>{agent.requires_approval ? 'Required' : 'Not required'}</dd>
          <dt>Assigned</dt><dd>{agent.assigned_count}</dd>
          <dt>Last run</dt><dd>{agent.last_run_at ? new Date(agent.last_run_at * 1000).toLocaleString() : '—'}</dd>
          <dt>Last task</dt><dd>{agent.recent_task_status || '—'}</dd>
          <dt>Projects</dt><dd>{assignedProjects.map((item) => item.name).join(', ') || '—'}</dd>
        </dl>
      )}
      {project && (
        <dl>
          <dt>Category</dt><dd>{project.category || '—'}</dd>
          <dt>Tags</dt><dd>{project.tags.join(', ') || '—'}</dd>
          <dt>Health</dt><dd>{project.health_score ?? '—'}</dd>
          <dt>Active</dt><dd>{project.is_active ? 'Yes' : 'No'}</dd>
          <dt>Agents</dt><dd>{assignedAgents.map((item) => item.codename).join(', ') || '—'}</dd>
          <dt>Activity</dt><dd>{project.recent_activity_score.toFixed(2)}</dd>
          <dt>URL</dt><dd>{project.url ? <a href={project.url}>{project.url}</a> : '—'}</dd>
          <dt>Brain note</dt>
          <dd>
            {project.brain_note_path ? (
              <Link to={`/brain?note=${encodeURIComponent(project.brain_note_path)}`}>{project.brain_note_path}</Link>
            ) : 'Not linked'}
          </dd>
        </dl>
      )}
      {project?.description && <p className="oj-muted">{project.description}</p>}
      {recent.length > 0 && (
        <ul>
          {recent.map((item) => (
            <li key={item.id}>{item.title}{item.detail ? ` · ${item.detail}` : ''}</li>
          ))}
        </ul>
      )}
    </aside>
  );
}

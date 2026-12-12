import { describe, expect, it } from 'vitest';

import { SAMPLE_TOPOLOGY } from '../components/Neural/sample-topology';
import { DEFAULT_FILTERS } from './neural-types';
import { composeBriefing } from './neural-brief';
import { layoutTopology } from './neural-layout';

describe('Central Brain layout', () => {
  it('gives every sample project its own point and keeps clusters apart from the core', () => {
    const layout = layoutTopology(SAMPLE_TOPOLOGY, DEFAULT_FILTERS, '');
    const projects = layout.nodes.filter((node) => node.kind === 'project');
    expect(projects).toHaveLength(SAMPLE_TOPOLOGY.projects.length);
    const spots = new Set(projects.map((node) => `${node.x.toFixed(3)},${node.y.toFixed(3)}`));
    expect(spots.size).toBe(projects.length);
    expect(layout.clusters).toHaveLength(4);
    expect(layout.edges.some((edge) => edge.kind === 'project_project')).toBe(true);
    expect(layout.edges.some((edge) => edge.kind === 'brain_db')).toBe(true);
    for (const project of projects) {
      expect(Math.hypot(project.x, project.y)).toBeGreaterThan(200);
    }
  });

  it('hides projects and highlights a search match', () => {
    const hidden = layoutTopology(SAMPLE_TOPOLOGY, { ...DEFAULT_FILTERS, projects: false }, '');
    expect(hidden.nodes.some((node) => node.kind === 'project')).toBe(false);
    const found = layoutTopology(SAMPLE_TOPOLOGY, DEFAULT_FILTERS, 'lumen');
    expect(found.nodes.find((node) => node.id === 'prj-lumen')?.matched).toBe(true);
    expect(found.nodes.find((node) => node.id === 'prj-alpha')?.dimmed).toBe(true);
  });

  it('briefs from live counts without private prompts', () => {
    const text = composeBriefing(SAMPLE_TOPOLOGY);
    expect(text).toContain('18 notes');
    expect(text).toContain('sentinel');
    expect(text).toContain('Sample Alpha');
    expect(text).not.toContain('system_prompt');
  });
});

import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import { CentralBrainView } from '../components/Neural/CentralBrainView';
import { SAMPLE_TOPOLOGY } from '../components/Neural/sample-topology';
import type { VoiceControl } from '../lib/neural-types';

function idleVoice(patch: Partial<VoiceControl> = {}): VoiceControl {
  return {
    recognitionReady: true,
    synthesisReady: true,
    listening: false,
    talking: false,
    speaking: false,
    interim: '',
    autoSpeak: true,
    voices: [{ voiceURI: 'fixture', name: 'Fixture', lang: 'en-US' }],
    voiceURI: 'fixture',
    rate: 1,
    error: null,
    phase: 'idle',
    toggleTalk: vi.fn(),
    stopTalk: vi.fn(),
    toggleDictation: vi.fn(),
    stopDictation: vi.fn(),
    speak: vi.fn(),
    cancelSpeech: vi.fn(),
    toggleAutoSpeak: vi.fn(),
    setVoiceURI: vi.fn(),
    setRate: vi.fn(),
    ...patch,
  };
}

describe('Central Brain view', () => {
  it('renders the energy map chrome, voice bar, and a selected project', () => {
    const html = renderToStaticMarkup(
      <MemoryRouter>
        <CentralBrainView
          topology={SAMPLE_TOPOLOGY}
          live
          onToggleLive={vi.fn()}
          onRefresh={vi.fn()}
          ask={vi.fn(async () => 'ok')}
          voice={idleVoice()}
          initialSelection="prj-alpha"
        />
      </MemoryRouter>,
    );

    expect(html).toContain('Central Brain');
    expect(html).toContain('Sample Alpha');
    expect(html).toContain('ventures/sample-alpha');
    expect(html).toContain('sentinel');
    expect(html).toContain('$1.25 / $15.00');
    expect(html).toContain('Projects');
    expect(html).toContain('Agents');
    expect(html).toContain('DB &amp; Vault');
    expect(html).toContain('Project↔Project Energy');
    expect(html).toContain('Agent↔Project Energy');
    expect(html).toContain('Active Only');
    expect(html).toContain('Search projects, agents, tags');
    expect(html).toContain('>Talk<');
    expect(html).toContain('STT');
    expect(html).toContain('TTS');
    expect(html).toContain('Brief Me');
    expect(html).toContain('Sample Sentinel is running');
    expect(html).toContain('Sample Lumen');
    expect(html).toContain('aria-label="Central Brain energy map"');
  });

  it('shows a speech fallback when the browser cannot listen', () => {
    const html = renderToStaticMarkup(
      <MemoryRouter>
        <CentralBrainView
          topology={SAMPLE_TOPOLOGY}
          live={false}
          onToggleLive={vi.fn()}
          onRefresh={vi.fn()}
          ask={vi.fn(async () => 'ok')}
          voice={idleVoice({
            recognitionReady: false,
            error: 'Speech recognition is not available in this browser. Chrome, Edge, or Safari on HTTPS can dictate.',
          })}
        />
      </MemoryRouter>,
    );
    expect(html).toContain('Speech recognition is not available');
    expect(html).toContain('Paused');
  });
});

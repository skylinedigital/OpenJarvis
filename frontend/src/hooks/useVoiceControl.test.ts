import { describe, expect, it } from 'vitest';

import { createVoiceController } from './useVoiceControl';

interface FakeRecognition {
  continuous: boolean;
  interimResults: boolean;
  lang: string;
  onresult: ((event: { results: Array<{ isFinal: boolean; 0?: { transcript?: string } }> }) => void) | null;
  onerror: ((event: { error?: string }) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
  abort: () => void;
  started: number;
  stopped: number;
}

interface FakeUtterance {
  text: string;
  rate: number;
  voice: SpeechSynthesisVoice | null;
  onend: (() => void) | null;
  onerror: (() => void) | null;
}

function recognition(): FakeRecognition {
  const handle: FakeRecognition = {
    continuous: false,
    interimResults: false,
    lang: '',
    onresult: null,
    onerror: null,
    onend: null,
    started: 0,
    stopped: 0,
    start() {
      handle.started += 1;
    },
    stop() {
      handle.stopped += 1;
    },
    abort() {
      handle.stopped += 1;
    },
  };
  return handle;
}

function synthesis() {
  const spoken: FakeUtterance[] = [];
  return {
    spoken,
    cancelled: 0,
    speaking: false,
    getVoices: () => [],
    speak(utterance: FakeUtterance) {
      spoken.push(utterance);
    },
    cancel() {
      this.cancelled += 1;
    },
  };
}

describe('useVoiceControl', () => {
  it('starts and stops speech-to-text dictation', () => {
    const rec = recognition();
    const heard: string[] = [];
    const ctl = createVoiceController({
      recognitionFactory: () => rec as never,
      synthesis: synthesis(),
      storage: null,
      onDictation: (text) => heard.push(text),
    });

    ctl.toggleDictation();
    expect(ctl.snapshot().listening).toBe(true);
    expect(rec.started).toBe(1);
    expect(rec.continuous).toBe(true);
    rec.onresult?.({ results: [{ isFinal: false, 0: { transcript: 'sam' } }] });
    expect(ctl.snapshot().interim).toBe('sam');
    rec.onresult?.({ results: [{ isFinal: true, 0: { transcript: 'sample alpha' } }] });
    expect(heard).toEqual(['sample alpha']);
    ctl.stopDictation();
    expect(ctl.snapshot().listening).toBe(false);
    expect(rec.stopped).toBeGreaterThan(0);
  });

  it('speaks and cancels text-to-speech', () => {
    const synth = synthesis();
    const ctl = createVoiceController({
      recognitionFactory: () => recognition() as never,
      synthesis: synth,
      storage: null,
    });
    ctl.setRate(2);
    expect(ctl.snapshot().rate).toBe(1.4);
    ctl.setRate(0.2);
    expect(ctl.snapshot().rate).toBe(0.85);
    ctl.speak('**hello** map');
    expect(synth.spoken.map((item) => item.text)).toEqual(['hello map']);
    expect(synth.spoken[0].rate).toBe(0.85);
    expect(ctl.snapshot().speaking).toBe(true);
    expect(ctl.snapshot().phase).toBe('speaking');
    ctl.cancelSpeech();
    expect(synth.cancelled).toBeGreaterThan(0);
    expect(ctl.snapshot().speaking).toBe(false);
  });

  it('runs a talk cycle and sends the finalized phrase', () => {
    const rec = recognition();
    const heard: string[] = [];
    const ctl = createVoiceController({
      recognitionFactory: () => rec as never,
      synthesis: synthesis(),
      storage: null,
      onTalkUtterance: (text) => heard.push(text),
    });
    ctl.toggleTalk();
    expect(ctl.snapshot().talking).toBe(true);
    expect(ctl.snapshot().phase).toBe('listening');
    expect(rec.continuous).toBe(false);
    rec.onresult?.({ results: [{ isFinal: true, 0: { transcript: 'brief the map' } }] });
    expect(heard).toEqual(['brief the map']);
    expect(ctl.snapshot().talking).toBe(false);
    ctl.toggleTalk();
    rec.onresult?.({ results: [{ isFinal: false, 0: { transcript: 'hold' } }] });
    ctl.stopTalk();
    expect(heard).toEqual(['brief the map', 'hold']);
  });

  it('fails gracefully when speech is unsupported or the mic is denied', () => {
    const unsupported = createVoiceController({
      recognitionFactory: () => null,
      synthesis: null,
      storage: null,
    });
    unsupported.toggleDictation();
    expect(unsupported.snapshot().error).toMatch(/not available/i);
    unsupported.toggleTalk();
    expect(unsupported.snapshot().error).toMatch(/not available/i);
    expect(unsupported.snapshot().talking).toBe(false);
    unsupported.speak('status');
    expect(unsupported.snapshot().error).toMatch(/not available/i);

    const rec = recognition();
    rec.start = () => {
      rec.started += 1;
      rec.onerror?.({ error: 'not-allowed' });
    };
    const denied = createVoiceController({
      recognitionFactory: () => rec as never,
      synthesis: synthesis(),
      storage: null,
    });
    denied.toggleDictation();
    expect(denied.snapshot().error).toMatch(/denied/i);
    expect(denied.snapshot().listening).toBe(false);
  });
});

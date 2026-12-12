import { useEffect, useRef, useState } from 'react';
import { toSpeakableText } from '../lib/message-text';
import type { VoiceControl, VoiceOption, VoicePhase } from '../lib/neural-types';

const RATE_MIN = 0.85;
const RATE_MAX = 1.4;
const PREFS_KEY = 'oj-neural-voice';

interface RecognitionHandle {
  continuous: boolean;
  interimResults: boolean;
  lang: string;
  onresult: ((event: RecognitionEvent) => void) | null;
  onerror: ((event: { error?: string }) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
  abort: () => void;
}

interface RecognitionEvent {
  results: ArrayLike<{ isFinal: boolean; 0?: { transcript?: string } }>;
}

interface UtteranceHandle {
  text: string;
  rate: number;
  voice: SpeechSynthesisVoice | null;
  onend: (() => void) | null;
  onerror: (() => void) | null;
}

interface SynthesisHandle {
  speaking: boolean;
  getVoices: () => SpeechSynthesisVoice[];
  speak: (utterance: UtteranceHandle) => void;
  cancel: () => void;
  addEventListener?: (name: string, listener: () => void) => void;
  removeEventListener?: (name: string, listener: () => void) => void;
}

export interface VoiceControllerOptions {
  recognitionFactory?: () => RecognitionHandle | null;
  synthesis?: SynthesisHandle | null;
  utteranceFactory?: (text: string) => UtteranceHandle;
  onDictation?: (text: string) => void;
  onTalkUtterance?: (text: string) => void;
  storage?: Storage | null;
}

interface VoiceSnapshot {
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
}

type Listener = (snapshot: VoiceSnapshot) => void;

function safeStorage(): Storage | null {
  try {
    if (typeof localStorage === 'undefined') return null;
    const probe = localStorage.getItem(PREFS_KEY);
    void probe;
    return localStorage;
  } catch {
    return null;
  }
}

function clampRate(rate: number): number {
  if (!Number.isFinite(rate)) return 1;
  return Math.min(RATE_MAX, Math.max(RATE_MIN, rate));
}

function browserRecognition(): RecognitionHandle | null {
  if (typeof window === 'undefined') return null;
  const host = window as Window & {
    SpeechRecognition?: new () => RecognitionHandle;
    webkitSpeechRecognition?: new () => RecognitionHandle;
  };
  const Ctor = host.SpeechRecognition ?? host.webkitSpeechRecognition;
  if (!Ctor) return null;
  try {
    return new Ctor();
  } catch {
    return null;
  }
}

function browserSynthesis(): SynthesisHandle | null {
  if (typeof window === 'undefined' || !window.speechSynthesis) return null;
  const synth = window.speechSynthesis;
  return {
    get speaking() {
      return synth.speaking;
    },
    getVoices: () => synth.getVoices(),
    speak: (utterance) => {
      const native = new SpeechSynthesisUtterance(utterance.text);
      native.rate = utterance.rate;
      if (utterance.voice) native.voice = utterance.voice;
      native.onend = () => utterance.onend?.();
      native.onerror = () => utterance.onerror?.();
      synth.speak(native);
    },
    cancel: () => synth.cancel(),
    addEventListener: (name, listener) => synth.addEventListener(name, listener),
    removeEventListener: (name, listener) => synth.removeEventListener(name, listener),
  };
}

function readPrefs(storage: Storage | null): { voiceURI: string; rate: number; autoSpeak: boolean } {
  const fallback = { voiceURI: '', rate: 1, autoSpeak: true };
  if (!storage) return fallback;
  try {
    const raw = storage.getItem(PREFS_KEY);
    if (!raw) return fallback;
    const parsed = JSON.parse(raw) as Partial<typeof fallback>;
    return {
      voiceURI: typeof parsed.voiceURI === 'string' ? parsed.voiceURI : '',
      rate: clampRate(Number(parsed.rate ?? 1)),
      autoSpeak: parsed.autoSpeak !== false,
    };
  } catch {
    return fallback;
  }
}

export function createVoiceController(options: VoiceControllerOptions = {}): {
  snapshot: () => VoiceSnapshot;
  subscribe: (listener: Listener) => () => void;
  toggleTalk: () => void;
  stopTalk: () => void;
  toggleDictation: () => void;
  stopDictation: () => void;
  speak: (text: string) => void;
  cancelSpeech: () => void;
  toggleAutoSpeak: () => void;
  setVoiceURI: (voiceURI: string) => void;
  setRate: (rate: number) => void;
  dispose: () => void;
} {
  const storage = options.storage === undefined ? safeStorage() : options.storage;
  const prefs = readPrefs(storage);
  const recognitionFactory = options.recognitionFactory ?? browserRecognition;
  const synthesis = options.synthesis === undefined ? browserSynthesis() : options.synthesis;
  let recognition = recognitionFactory();
  let mode: 'idle' | 'talk' | 'dictate' = 'idle';
  let emitted = false;
  let buffer = '';
  let session = 0;
  const listeners = new Set<Listener>();
  let snapshot: VoiceSnapshot = {
    recognitionReady: recognition != null,
    synthesisReady: synthesis != null,
    listening: false,
    talking: false,
    speaking: false,
    interim: '',
    autoSpeak: prefs.autoSpeak,
    voices: [],
    voiceURI: prefs.voiceURI,
    rate: prefs.rate,
    error: null,
    phase: 'idle',
  };

  const persist = () => {
    if (!storage) return;
    try {
      storage.setItem(PREFS_KEY, JSON.stringify({
        voiceURI: snapshot.voiceURI,
        rate: snapshot.rate,
        autoSpeak: snapshot.autoSpeak,
      }));
    } catch {
      // Private browsing can reject storage writes.
    }
  };

  const publish = (patch: Partial<VoiceSnapshot>) => {
    snapshot = { ...snapshot, ...patch };
    if (
      patch.voiceURI !== undefined
      || patch.rate !== undefined
      || patch.autoSpeak !== undefined
    ) {
      persist();
    }
    for (const listener of listeners) listener(snapshot);
  };

  const refreshVoices = () => {
    if (!synthesis) return;
    const voices = synthesis.getVoices().map((voice) => ({
      voiceURI: voice.voiceURI,
      name: voice.name,
      lang: voice.lang,
    }));
    const voiceURI = voices.some((voice) => voice.voiceURI === snapshot.voiceURI)
      ? snapshot.voiceURI
      : (voices[0]?.voiceURI ?? '');
    publish({ voices, voiceURI });
  };

  const onVoices = () => refreshVoices();
  synthesis?.addEventListener?.('voiceschanged', onVoices);
  refreshVoices();

  const unsupportedRecognition = () => {
    publish({
      recognitionReady: false,
      listening: false,
      talking: false,
      interim: '',
      error: 'Speech recognition is not available in this browser. Chrome, Edge, or Safari on HTTPS can dictate.',
      phase: snapshot.speaking ? 'speaking' : 'idle',
    });
  };

  const failMic = (code: string | undefined) => {
    const denied = code === 'not-allowed' || code === 'service-not-allowed';
    publish({
      listening: false,
      talking: false,
      interim: '',
      error: denied
        ? 'Microphone permission was denied.'
        : 'Speech recognition stopped before a transcript was ready.',
      phase: snapshot.speaking ? 'speaking' : 'idle',
    });
    mode = 'idle';
  };

  const bind = (handle: RecognitionHandle, token: number) => {
    const current = () => token === session;
    handle.onresult = (event) => {
      if (!current()) return;
      let finalText = '';
      let interim = '';
      for (let index = 0; index < event.results.length; index += 1) {
        const row = event.results[index];
        const text = row?.[0]?.transcript ?? '';
        if (row?.isFinal) finalText += text;
        else interim += text;
      }
      finalText = finalText.trim();
      interim = interim.trim();
      publish({ interim, phase: 'listening' });
      if (!finalText) return;
      buffer = finalText;
      if (mode === 'dictate') {
        options.onDictation?.(finalText);
        publish({ interim: '' });
        return;
      }
      if (mode === 'talk' && !emitted) {
        emitted = true;
        publish({ talking: false, listening: false, interim: '', phase: 'idle' });
        mode = 'idle';
        try {
          handle.stop();
        } catch {
          // Already stopped.
        }
        options.onTalkUtterance?.(finalText);
      }
    };
    handle.onerror = (event) => {
      if (!current()) return;
      failMic(event.error);
    };
    handle.onend = () => {
      if (!current()) return;
      if (mode === 'talk' && buffer && !emitted) {
        emitted = true;
        const text = buffer;
        publish({ talking: false, listening: false, interim: '', phase: 'idle' });
        mode = 'idle';
        options.onTalkUtterance?.(text);
        return;
      }
      if (mode !== 'idle') {
        publish({
          listening: false,
          talking: false,
          interim: '',
          phase: snapshot.speaking ? 'speaking' : 'idle',
        });
        mode = 'idle';
      }
    };
  };

  const ensureRecognition = () => {
    if (!recognition) recognition = recognitionFactory();
    snapshot = { ...snapshot, recognitionReady: recognition != null };
    return recognition;
  };

  const haltRecognition = () => {
    if (!recognition) return;
    try {
      recognition.abort();
    } catch {
      try {
        recognition.stop();
      } catch {
        // Ignore browsers that throw once recognition is idle.
      }
    }
  };

  const begin = (next: 'talk' | 'dictate') => {
    const handle = ensureRecognition();
    if (!handle) {
      unsupportedRecognition();
      return;
    }
    session += 1;
    const token = session;
    haltRecognition();
    mode = next;
    emitted = false;
    buffer = '';
    handle.continuous = next === 'dictate';
    handle.interimResults = true;
    handle.lang = 'en-US';
    bind(handle, token);
    publish({
      error: null,
      interim: '',
      listening: true,
      talking: next === 'talk',
      phase: 'listening',
    });
    try {
      handle.start();
    } catch {
      unsupportedRecognition();
    }
  };

  const stopTalk = () => {
    const pending = (buffer || snapshot.interim).trim();
    const shouldSend = mode === 'talk' && pending && !emitted;
    session += 1;
    if (shouldSend) emitted = true;
    haltRecognition();
    mode = 'idle';
    publish({ talking: false, listening: false, interim: '', phase: 'idle' });
    if (shouldSend) options.onTalkUtterance?.(pending);
  };

  const stopDictation = () => {
    session += 1;
    haltRecognition();
    mode = 'idle';
    publish({
      listening: false,
      interim: '',
      phase: snapshot.speaking ? 'speaking' : 'idle',
    });
  };

  const speak = (text: string) => {
    if (!synthesis) {
      publish({
        synthesisReady: false,
        error: 'Text to speech is not available in this browser.',
      });
      return;
    }
    const spoken = toSpeakableText(text);
    if (!spoken) return;
    try {
      synthesis.cancel();
    } catch {
      // Ignore cancel failures before the first utterance.
    }
    const voice = synthesis.getVoices().find((item) => item.voiceURI === snapshot.voiceURI) ?? null;
    const utterance: UtteranceHandle = {
      text: spoken,
      rate: snapshot.rate,
      voice,
      onend: () => publish({ speaking: false, phase: 'idle' }),
      onerror: () => publish({
        speaking: false,
        phase: 'idle',
        error: 'Speech playback failed.',
      }),
    };
    publish({ speaking: true, error: null, phase: 'speaking' });
    try {
      synthesis.speak(utterance);
    } catch {
      publish({
        speaking: false,
        phase: 'idle',
        error: 'Text to speech is not available in this browser.',
      });
    }
  };

  const cancelSpeech = () => {
    try {
      synthesis?.cancel();
    } catch {
      // Already quiet.
    }
    publish({ speaking: false, phase: snapshot.listening ? 'listening' : 'idle' });
  };

  return {
    snapshot: () => snapshot,
    subscribe: (listener) => {
      listeners.add(listener);
      listener(snapshot);
      return () => listeners.delete(listener);
    },
    toggleTalk: () => {
      if (snapshot.talking || (snapshot.listening && mode === 'talk')) stopTalk();
      else begin('talk');
    },
    stopTalk,
    toggleDictation: () => {
      if (snapshot.listening && mode === 'dictate') stopDictation();
      else begin('dictate');
    },
    stopDictation,
    speak,
    cancelSpeech,
    toggleAutoSpeak: () => publish({ autoSpeak: !snapshot.autoSpeak }),
    setVoiceURI: (voiceURI) => publish({ voiceURI }),
    setRate: (rate) => publish({ rate: clampRate(rate) }),
    dispose: () => {
      haltRecognition();
      try {
        synthesis?.cancel();
      } catch {
        // Ignore.
      }
      synthesis?.removeEventListener?.('voiceschanged', onVoices);
      listeners.clear();
    },
  };
}

export function useVoiceControl(options: {
  onDictation?: (text: string) => void;
  onTalkUtterance?: (text: string) => void;
} = {}): VoiceControl {
  const optionsRef = useRef(options);
  optionsRef.current = options;
  const controllerRef = useRef<ReturnType<typeof createVoiceController> | null>(null);
  if (!controllerRef.current) {
    controllerRef.current = createVoiceController({
      onDictation: (text) => optionsRef.current.onDictation?.(text),
      onTalkUtterance: (text) => optionsRef.current.onTalkUtterance?.(text),
    });
  }
  const controller = controllerRef.current;
  const [snap, setSnap] = useState<VoiceSnapshot>(() => controller.snapshot());

  useEffect(() => controller.subscribe(setSnap), [controller]);
  useEffect(() => () => controller.dispose(), [controller]);

  return {
    ...snap,
    toggleTalk: controller.toggleTalk,
    stopTalk: controller.stopTalk,
    toggleDictation: controller.toggleDictation,
    stopDictation: controller.stopDictation,
    speak: controller.speak,
    cancelSpeech: controller.cancelSpeech,
    toggleAutoSpeak: controller.toggleAutoSpeak,
    setVoiceURI: controller.setVoiceURI,
    setRate: controller.setRate,
  };
}

import { useState } from 'react';
import type { VoiceControl } from '../../lib/neural-types';

interface Props {
  voice: VoiceControl;
  draft: string;
  interimPreview: string;
  thinking: boolean;
  reply: string;
  replyOpen: boolean;
  onDraft: (value: string) => void;
  onSend: () => void;
  onBrief: () => void;
  onToggleReply: () => void;
}

export function VoiceCommandBar({
  voice,
  draft,
  interimPreview,
  thinking,
  reply,
  replyOpen,
  onDraft,
  onSend,
  onBrief,
  onToggleReply,
}: Props) {
  const [voiceOpen, setVoiceOpen] = useState(false);
  const live = voice.talking || voice.listening || voice.speaking;
  return (
    <section className="oj-voice oj-glass" aria-label="Voice command bar">
      {voice.error && <p className="oj-error" role="status">{voice.error}</p>}
      {replyOpen && (
        <div className="oj-reply" aria-live="polite">
          {thinking ? 'Central Brain is thinking…' : reply || 'No reply yet.'}
        </div>
      )}
      <div className="oj-interim" aria-live="polite">{interimPreview}</div>
      <div className="oj-voice-row">
        <button
          type="button"
          className={`oj-talk${voice.talking ? ' is-live' : ''}`}
          aria-pressed={voice.talking}
          onClick={voice.toggleTalk}
        >
          {voice.talking ? 'Stop' : 'Talk'}
        </button>
        <div className="oj-wave" aria-hidden="true">
          {live && [0, 1, 2, 3, 4].map((bar) => <span key={bar} />)}
        </div>
        <input
          className="oj-voice-input"
          value={draft}
          placeholder="Ask the Central Brain"
          aria-label="Command"
          onChange={(event) => onDraft(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter' && !event.shiftKey) {
              event.preventDefault();
              onSend();
            }
          }}
        />
        <button
          type="button"
          aria-pressed={voice.listening && !voice.talking}
          aria-label="Dictate"
          title="Speech to text"
          onClick={voice.toggleDictation}
        >
          {voice.listening && !voice.talking ? 'Listening' : 'STT'}
        </button>
        <button type="button" onClick={onSend} disabled={thinking || !draft.trim()}>
          Send
        </button>
        <button
          type="button"
          aria-pressed={voice.autoSpeak}
          aria-label="Speak"
          title="Text to speech"
          onClick={() => setVoiceOpen((open) => !open)}
        >
          TTS
        </button>
        <button type="button" onClick={voice.speaking ? voice.cancelSpeech : () => voice.speak(reply)} disabled={!reply && !voice.speaking}>
          {voice.speaking ? 'Stop speech' : 'Speak'}
        </button>
        <button type="button" onClick={onBrief}>Brief Me</button>
        <button type="button" onClick={onToggleReply} aria-expanded={replyOpen}>
          {replyOpen ? 'Hide' : 'Reply'}
        </button>
      </div>
      {voiceOpen && (
        <div className="oj-voice-pop oj-glass">
          <button type="button" aria-pressed={voice.autoSpeak} onClick={voice.toggleAutoSpeak}>
            Auto-speak {voice.autoSpeak ? 'on' : 'off'}
          </button>
          <label>
            Voice
            <select
              aria-label="Voice"
              value={voice.voiceURI}
              onChange={(event) => voice.setVoiceURI(event.target.value)}
            >
              {voice.voices.length === 0 && <option value="">Browser default</option>}
              {voice.voices.map((item) => (
                <option key={item.voiceURI} value={item.voiceURI}>
                  {item.name} ({item.lang})
                </option>
              ))}
            </select>
          </label>
          <label>
            Rate {voice.rate.toFixed(2).replace(/0$/, '').replace(/\.0x?$/, '')}x
            <input
              aria-label="Speech rate"
              type="range"
              min={0.85}
              max={1.4}
              step={0.05}
              value={voice.rate}
              onChange={(event) => voice.setRate(Number(event.target.value))}
            />
          </label>
          {!voice.synthesisReady && (
            <p className="oj-error">Text to speech is not available in this browser.</p>
          )}
          {!voice.recognitionReady && (
            <p className="oj-error">Speech recognition is not available in this browser.</p>
          )}
        </div>
      )}
    </section>
  );
}

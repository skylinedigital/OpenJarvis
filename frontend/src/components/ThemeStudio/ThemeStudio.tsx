import { Check, RotateCcw, X } from 'lucide-react';
import { useTheme } from './theme-context';
import {
  ACCENT_SWATCHES,
  PRESET_IDS,
  PRESETS,
  resolveAccent,
  type Density,
  type FontPairing,
  type NavStyle,
  type PresetId,
  type Radius,
} from '../../lib/theme';

const DENSITY_OPTIONS: { id: Density; label: string }[] = [
  { id: 'compact', label: 'Compact' },
  { id: 'comfortable', label: 'Comfortable' },
  { id: 'spacious', label: 'Spacious' },
];

const RADIUS_OPTIONS: { id: Radius; label: string }[] = [
  { id: 'sharp', label: 'Sharp' },
  { id: 'balanced', label: 'Balanced' },
  { id: 'rounded', label: 'Rounded' },
];

const NAV_OPTIONS: { id: NavStyle; label: string }[] = [
  { id: 'sidebar', label: 'Sidebar' },
  { id: 'floating-rail', label: 'Floating Rail' },
  { id: 'top-bar', label: 'Top Bar' },
];

const FONT_OPTIONS: { id: FontPairing; label: string }[] = [
  { id: 'system', label: 'System' },
  { id: 'geometric', label: 'Geometric' },
  { id: 'editorial', label: 'Editorial' },
  { id: 'mono-hud', label: 'Mono HUD' },
];

function Segmented<T extends string>({
  label,
  value,
  options,
  onChange,
}: {
  label: string;
  value: T;
  options: { id: T; label: string }[];
  onChange: (id: T) => void;
}) {
  return (
    <fieldset className="min-w-0">
      <legend className="text-[11px] mb-1.5" style={{ color: 'var(--color-text-tertiary)' }}>
        {label}
      </legend>
      <div
        role="radiogroup"
        aria-label={label}
        className="flex flex-wrap gap-1 p-0.5"
        style={{
          background: 'var(--color-bg-secondary)',
          borderRadius: 'var(--oj-radius-md)',
          border: '1px solid var(--color-border)',
        }}
      >
        {options.map((option) => {
          const active = value === option.id;
          return (
            <button
              key={option.id}
              type="button"
              role="radio"
              aria-checked={active}
              onClick={() => onChange(option.id)}
              className="px-2.5 py-1.5 text-xs cursor-pointer"
              style={{
                borderRadius: 'var(--oj-radius-sm)',
                border: 'none',
                background: active ? 'var(--color-surface)' : 'transparent',
                color: active ? 'var(--color-text)' : 'var(--color-text-secondary)',
                boxShadow: active ? 'var(--shadow-sm)' : 'none',
                fontWeight: active ? 600 : 450,
              }}
            >
              {option.label}
            </button>
          );
        })}
      </div>
    </fieldset>
  );
}

function PresetCard({ id }: { id: PresetId }) {
  const { config, dispatch } = useTheme();
  const preset = PRESETS[id];
  const active = config.preset === id;
  const display = preset.fontPairing === 'editorial'
    ? 'Georgia, "Liberation Serif", serif'
    : preset.fontPairing === 'mono-hud'
      ? 'ui-monospace, "DejaVu Sans Mono", monospace'
      : 'system-ui, sans-serif';
  return (
    <button
      type="button"
      aria-pressed={active}
      onClick={() => dispatch({ type: 'preset', preset: id })}
      className="text-left cursor-pointer p-1.5"
      style={{
        borderRadius: 'var(--oj-radius-md)',
        border: active ? '1px solid var(--oj-accent)' : '1px solid var(--color-border)',
        background: 'var(--color-bg)',
        boxShadow: active ? '0 0 0 1px var(--oj-accent)' : 'none',
      }}
    >
      <div
        className="flex gap-1.5 h-16 overflow-hidden mb-1.5"
        style={{
          background: preset.preview.bg,
          borderRadius: 'calc(var(--oj-radius-sm) + 2px)',
          border: `1px solid ${preset.preview.border}`,
        }}
      >
        <div className="w-5 shrink-0 flex flex-col gap-1 p-1" style={{ background: preset.preview.surface }}>
          <span className="block h-1 rounded-full" style={{ background: preset.preview.accent }} />
          <span className="block h-1 rounded-full opacity-60" style={{ background: preset.preview.muted }} />
          <span className="block h-1 rounded-full opacity-40" style={{ background: preset.preview.muted }} />
        </div>
        <div className="flex-1 flex flex-col justify-between py-1.5 pr-1.5 min-w-0">
          <span className="text-[11px] leading-none" style={{ color: preset.preview.text, fontFamily: display }}>
            Aa
          </span>
          <span
            className="block h-5"
            style={{
              background: preset.preview.elevated,
              border: `1px solid ${preset.preview.border}`,
              borderRadius: preset.radius === 'sharp' ? 2 : preset.radius === 'rounded' ? 10 : 6,
            }}
          />
        </div>
      </div>
      <div className="flex items-start justify-between gap-1 px-0.5">
        <div className="min-w-0">
          <div className="text-xs font-medium truncate" style={{ color: 'var(--color-text)' }}>
            {preset.label}
          </div>
          <div className="text-[10px] leading-snug mt-0.5" style={{ color: 'var(--color-text-tertiary)' }}>
            {preset.description}
          </div>
        </div>
        {active && <Check size={14} style={{ color: 'var(--color-accent)' }} />}
      </div>
    </button>
  );
}

export function ThemeStudioPanel() {
  const { config, dispatch } = useTheme();
  const accent = resolveAccent(config);
  return (
    <div className="flex flex-col gap-4">
      <div className="grid grid-cols-2 gap-2">
        {PRESET_IDS.map((id) => <PresetCard key={id} id={id} />)}
      </div>
      <Segmented
        label="Layout chrome"
        value={config.navStyle}
        options={NAV_OPTIONS}
        onChange={(navStyle) => dispatch({ type: 'nav', navStyle })}
      />
      <Segmented
        label="Density"
        value={config.density}
        options={DENSITY_OPTIONS}
        onChange={(density) => dispatch({ type: 'density', density })}
      />
      <Segmented
        label="Corner radius"
        value={config.radius}
        options={RADIUS_OPTIONS}
        onChange={(radius) => dispatch({ type: 'radius', radius })}
      />
      <Segmented
        label="Font pairing"
        value={config.fontPairing}
        options={FONT_OPTIONS}
        onChange={(fontPairing) => dispatch({ type: 'font', fontPairing })}
      />
      <fieldset>
        <legend className="text-[11px] mb-1.5" style={{ color: 'var(--color-text-tertiary)' }}>
          Accent
        </legend>
        <div className="flex flex-wrap items-center gap-1.5">
          {ACCENT_SWATCHES.map((swatch) => {
            const active = config.accent === swatch.id;
            const color = swatch.hex ?? PRESETS[config.preset].accent;
            return (
              <button
                key={swatch.id}
                type="button"
                aria-label={swatch.label}
                aria-pressed={active}
                title={swatch.label}
                onClick={() => dispatch({ type: 'accent', accent: swatch.id })}
                className="w-7 h-7 cursor-pointer"
                style={{
                  borderRadius: '999px',
                  background: swatch.id === 'preset'
                    ? `conic-gradient(${color}, var(--oj-text), ${color})`
                    : color,
                  border: active ? '2px solid var(--oj-text)' : '1px solid var(--color-border)',
                  boxShadow: active ? '0 0 0 2px var(--oj-accent)' : 'none',
                }}
              />
            );
          })}
          <label className="flex items-center gap-2 text-xs" style={{ color: 'var(--color-text-secondary)' }}>
            <input
              aria-label="Custom accent"
              type="color"
              value={accent.hex}
              onChange={(event) => dispatch({ type: 'accent', accent: event.target.value })}
              className="w-7 h-7 cursor-pointer bg-transparent"
              style={{ border: 'none', padding: 0 }}
            />
            Custom
          </label>
        </div>
      </fieldset>
      <div className="flex items-center justify-between gap-3">
        <button
          type="button"
          onClick={() => dispatch({ type: 'reset' })}
          className="inline-flex items-center gap-1.5 text-xs cursor-pointer px-2 py-1.5"
          style={{
            color: 'var(--color-text-secondary)',
            background: 'transparent',
            border: '1px solid var(--color-border)',
            borderRadius: 'var(--oj-radius-sm)',
          }}
        >
          <RotateCcw size={12} />
          Reset to Default
        </button>
        <span
          className="text-[10px] px-2 py-1"
          style={{
            background: accent.hex,
            color: accent.fg,
            borderRadius: 'var(--oj-radius-sm)',
          }}
        >
          Contrast
        </span>
      </div>
    </div>
  );
}

export function ThemeStudioDrawer({ onClose }: { onClose: () => void }) {
  return (
    <div className="fixed inset-0 z-[80] flex justify-end" role="presentation">
      <button
        type="button"
        aria-label="Close appearance"
        className="absolute inset-0 cursor-pointer"
        style={{ background: 'color-mix(in srgb, var(--oj-bg) 55%, transparent)', border: 'none' }}
        onClick={onClose}
      />
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="oj-theme-studio-title"
        className="oj-studio relative h-full w-full max-w-md overflow-y-auto p-4"
        style={{ borderRadius: 0, borderTop: 'none', borderBottom: 'none', borderRight: 'none' }}
        onKeyDown={(event) => {
          if (event.key === 'Escape') onClose();
        }}
      >
        <div className="flex items-start justify-between gap-3 mb-4">
          <div>
            <h2 id="oj-theme-studio-title" className="text-base font-semibold" style={{ color: 'var(--color-text)' }}>
              Appearance
            </h2>
            <p className="text-xs mt-1" style={{ color: 'var(--color-text-secondary)' }}>
              Presets change the whole product. Chrome, density, radius, type, and accent stack on top.
            </p>
          </div>
          <button
            type="button"
            aria-label="Close"
            onClick={onClose}
            className="p-2 cursor-pointer"
            style={{ color: 'var(--color-text-secondary)', background: 'transparent', border: 'none' }}
          >
            <X size={16} />
          </button>
        </div>
        <ThemeStudioPanel />
      </div>
    </div>
  );
}

export function ThemeQuickSwitch({ className = '' }: { className?: string }) {
  const { setStudioOpen } = useTheme();
  return (
    <button
      type="button"
      aria-label="Appearance"
      title="Appearance"
      onClick={() => setStudioOpen(true)}
      className={`p-2 cursor-pointer ${className}`}
      style={{
        color: 'var(--color-text-secondary)',
        background: 'transparent',
        border: 'none',
        borderRadius: 'var(--oj-radius-sm)',
      }}
    >
      <span aria-hidden="true" className="block w-4 h-4 rounded-full" style={{
        background: 'conic-gradient(var(--oj-accent), var(--oj-text), var(--color-accent-purple), var(--oj-accent))',
        boxShadow: 'inset 0 0 0 1px var(--color-border)',
      }} />
    </button>
  );
}

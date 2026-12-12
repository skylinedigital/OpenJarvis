export const THEME_STORAGE_KEY = 'openjarvis-ui-theme';

export const PRESET_IDS = [
  'classic',
  'executive-glass',
  'tactical-hud',
  'daylight-editorial',
  'nordic-minimal',
  'midnight-neon',
] as const;

export const DENSITIES = ['compact', 'comfortable', 'spacious'] as const;
export const RADII = ['sharp', 'balanced', 'rounded'] as const;
export const NAV_STYLES = ['sidebar', 'floating-rail', 'top-bar'] as const;
export const FONT_PAIRINGS = ['system', 'geometric', 'editorial', 'mono-hud'] as const;

export type PresetId = (typeof PRESET_IDS)[number];
export type Density = (typeof DENSITIES)[number];
export type Radius = (typeof RADII)[number];
export type NavStyle = (typeof NAV_STYLES)[number];
export type FontPairing = (typeof FONT_PAIRINGS)[number];
export type ColorScheme = 'dark' | 'light';

export interface ThemeConfig {
  preset: PresetId;
  accent: string;
  density: Density;
  radius: Radius;
  navStyle: NavStyle;
  fontPairing: FontPairing;
}

export interface PresetPreview {
  bg: string;
  surface: string;
  elevated: string;
  text: string;
  muted: string;
  border: string;
  accent: string;
}

export interface PresetDefinition {
  id: PresetId;
  label: string;
  description: string;
  scheme: ColorScheme;
  accent: string;
  accentFg: string;
  density: Density;
  radius: Radius;
  navStyle: NavStyle;
  fontPairing: FontPairing;
  preview: PresetPreview;
}

export const ACCENT_SWATCHES: { id: string; label: string; hex?: string }[] = [
  { id: 'preset', label: 'Preset' },
  { id: 'gold', label: 'Gold', hex: '#d4af6a' },
  { id: 'emerald', label: 'Emerald', hex: '#1f9d6a' },
  { id: 'cyan', label: 'Cyan', hex: '#22d3ee' },
  { id: 'violet', label: 'Violet', hex: '#8b5cf6' },
  { id: 'cobalt', label: 'Cobalt', hex: '#2f5fbe' },
  { id: 'amber', label: 'Amber', hex: '#e09a2b' },
];

const SWATCH_HEX: Record<string, string> = Object.fromEntries(
  ACCENT_SWATCHES.filter((swatch) => swatch.hex).map((swatch) => [swatch.id, swatch.hex!]),
);

export const PRESETS: Record<PresetId, PresetDefinition> = {
  classic: {
    id: 'classic',
    label: 'OpenJarvis Classic',
    description: 'Dark slate baseline with a cool cyan signal.',
    scheme: 'dark',
    accent: '#22d3ee',
    accentFg: '#062026',
    density: 'comfortable',
    radius: 'balanced',
    navStyle: 'sidebar',
    fontPairing: 'system',
    preview: {
      bg: '#0b0f14',
      surface: '#12181f',
      elevated: '#1a222c',
      text: '#e7eef6',
      muted: '#93a1b3',
      border: 'rgba(226, 232, 240, 0.16)',
      accent: '#22d3ee',
    },
  },
  'executive-glass': {
    id: 'executive-glass',
    label: 'Executive Glass',
    description: 'Obsidian canvas, frosted panels, gold hairlines.',
    scheme: 'dark',
    accent: '#d4af6a',
    accentFg: '#1a1408',
    density: 'comfortable',
    radius: 'balanced',
    navStyle: 'floating-rail',
    fontPairing: 'geometric',
    preview: {
      bg: '#07080c',
      surface: 'rgba(16, 17, 22, 0.72)',
      elevated: 'rgba(28, 30, 38, 0.88)',
      text: '#f6f1e6',
      muted: '#b3a894',
      border: 'rgba(214, 184, 120, 0.45)',
      accent: '#d4af6a',
    },
  },
  'tactical-hud': {
    id: 'tactical-hud',
    label: 'Tactical Command HUD',
    description: 'Jet black, tight corners, monospace telemetry.',
    scheme: 'dark',
    accent: '#3ee0a0',
    accentFg: '#04140c',
    density: 'compact',
    radius: 'sharp',
    navStyle: 'sidebar',
    fontPairing: 'mono-hud',
    preview: {
      bg: '#06080b',
      surface: '#0c1218',
      elevated: '#111a22',
      text: '#e7fff4',
      muted: '#7d9c8c',
      border: 'rgba(62, 255, 176, 0.35)',
      accent: '#3ee0a0',
    },
  },
  'daylight-editorial': {
    id: 'daylight-editorial',
    label: 'Daylight Editorial',
    description: 'Warm ivory paper, ink text, serif headlines.',
    scheme: 'light',
    accent: '#8f3d2b',
    accentFg: '#fff8f4',
    density: 'comfortable',
    radius: 'balanced',
    navStyle: 'top-bar',
    fontPairing: 'editorial',
    preview: {
      bg: '#f7f5f0',
      surface: '#fffdf8',
      elevated: '#ffffff',
      text: '#141413',
      muted: '#5e594f',
      border: 'rgba(20, 20, 19, 0.14)',
      accent: '#8f3d2b',
    },
  },
  'nordic-minimal': {
    id: 'nordic-minimal',
    label: 'Nordic Minimal',
    description: 'Cool mist, generous space, soft cobalt cards.',
    scheme: 'light',
    accent: '#2f5fbe',
    accentFg: '#f5f8ff',
    density: 'spacious',
    radius: 'rounded',
    navStyle: 'sidebar',
    fontPairing: 'geometric',
    preview: {
      bg: '#e7edf2',
      surface: '#f4f7fa',
      elevated: '#ffffff',
      text: '#1c2833',
      muted: '#5c6d7c',
      border: 'rgba(28, 48, 68, 0.14)',
      accent: '#2f5fbe',
    },
  },
  'midnight-neon': {
    id: 'midnight-neon',
    label: 'Midnight Neon',
    description: 'Indigo night with electric cyan cockpit glow.',
    scheme: 'dark',
    accent: '#3cefff',
    accentFg: '#041318',
    density: 'comfortable',
    radius: 'balanced',
    navStyle: 'floating-rail',
    fontPairing: 'geometric',
    preview: {
      bg: '#0c0618',
      surface: '#160a2e',
      elevated: '#24104a',
      text: '#f6efff',
      muted: '#b7a3d4',
      border: 'rgba(140, 92, 255, 0.5)',
      accent: '#3cefff',
    },
  },
};

export const DEFAULT_THEME: ThemeConfig = presetConfig('classic');

export function presetConfig(id: PresetId): ThemeConfig {
  const preset = PRESETS[id];
  return {
    preset: id,
    accent: 'preset',
    density: preset.density,
    radius: preset.radius,
    navStyle: preset.navStyle,
    fontPairing: preset.fontPairing,
  };
}

function pick<T extends string>(value: unknown, allowed: readonly T[], fallback: T): T {
  return typeof value === 'string' && (allowed as readonly string[]).includes(value)
    ? (value as T)
    : fallback;
}

export function normalizeHex(value: string): string | null {
  const match = /^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/.exec(value.trim());
  if (!match) return null;
  const digits = match[1].length === 3
    ? match[1].split('').map((ch) => ch + ch).join('')
    : match[1];
  return `#${digits.toLowerCase()}`;
}

export function sanitizeTheme(input: unknown): ThemeConfig {
  const source = input && typeof input === 'object' ? input as Record<string, unknown> : {};
  const preset = pick(source.preset, PRESET_IDS, DEFAULT_THEME.preset);
  const accentRaw = typeof source.accent === 'string' ? source.accent.trim() : '';
  const accent = accentRaw === 'preset' || accentRaw in SWATCH_HEX
    ? accentRaw
    : (normalizeHex(accentRaw) ?? 'preset');
  return {
    preset,
    accent,
    density: pick(source.density, DENSITIES, PRESETS[preset].density),
    radius: pick(source.radius, RADII, PRESETS[preset].radius),
    navStyle: pick(source.navStyle, NAV_STYLES, PRESETS[preset].navStyle),
    fontPairing: pick(source.fontPairing, FONT_PAIRINGS, PRESETS[preset].fontPairing),
  };
}

function channel(value: number): number {
  const scaled = value / 255;
  return scaled <= 0.04045
    ? scaled / 12.92
    : ((scaled + 0.055) / 1.055) ** 2.4;
}

export function readableForeground(hex: string): string {
  const normalized = normalizeHex(hex) ?? '#22d3ee';
  const r = parseInt(normalized.slice(1, 3), 16);
  const g = parseInt(normalized.slice(3, 5), 16);
  const b = parseInt(normalized.slice(5, 7), 16);
  const luminance = 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b);
  return luminance > 0.45 ? '#141413' : '#f7f7f5';
}

export function resolveAccent(config: ThemeConfig): { hex: string; fg: string } {
  const preset = PRESETS[config.preset];
  if (config.accent === 'preset') return { hex: preset.accent, fg: preset.accentFg };
  if (config.accent in SWATCH_HEX) {
    const hex = SWATCH_HEX[config.accent];
    return { hex, fg: readableForeground(hex) };
  }
  const hex = normalizeHex(config.accent);
  if (!hex) return { hex: preset.accent, fg: preset.accentFg };
  return { hex, fg: readableForeground(hex) };
}

export type ThemeAction =
  | { type: 'preset'; preset: PresetId }
  | { type: 'accent'; accent: string }
  | { type: 'density'; density: Density }
  | { type: 'radius'; radius: Radius }
  | { type: 'nav'; navStyle: NavStyle }
  | { type: 'font'; fontPairing: FontPairing }
  | { type: 'reset' }
  | { type: 'replace'; config: ThemeConfig };

export function reduceTheme(config: ThemeConfig, action: ThemeAction): ThemeConfig {
  switch (action.type) {
    case 'preset':
      return presetConfig(action.preset);
    case 'accent':
      return sanitizeTheme({ ...config, accent: action.accent });
    case 'density':
      return { ...config, density: action.density };
    case 'radius':
      return { ...config, radius: action.radius };
    case 'nav':
      return { ...config, navStyle: action.navStyle };
    case 'font':
      return { ...config, fontPairing: action.fontPairing };
    case 'reset':
      return presetConfig('classic');
    case 'replace':
      return sanitizeTheme(action.config);
    default:
      return config;
  }
}

export interface ThemeTarget {
  setAttribute(name: string, value: string): void;
  classList: { add(...tokens: string[]): void; remove(...tokens: string[]): void };
  style: {
    setProperty(name: string, value: string): void;
    removeProperty(name: string): void;
  };
}

export function applyTheme(config: ThemeConfig, root?: ThemeTarget | null): void {
  const safe = sanitizeTheme(config);
  const target = root ?? (typeof document !== 'undefined' ? document.documentElement : null);
  if (!target) return;
  const preset = PRESETS[safe.preset];
  target.setAttribute('data-oj-preset', safe.preset);
  target.setAttribute('data-oj-density', safe.density);
  target.setAttribute('data-oj-radius', safe.radius);
  target.setAttribute('data-oj-nav', safe.navStyle);
  target.setAttribute('data-oj-font', safe.fontPairing);
  target.setAttribute('data-oj-scheme', preset.scheme);
  target.classList.remove('dark', 'light');
  target.classList.add(preset.scheme);
  target.style.removeProperty('background-color');
  target.style.removeProperty('color');
  const accent = resolveAccent(safe);
  if (safe.accent === 'preset') {
    target.style.removeProperty('--oj-accent');
    target.style.removeProperty('--oj-accent-fg');
  } else {
    target.style.setProperty('--oj-accent', accent.hex);
    target.style.setProperty('--oj-accent-fg', accent.fg);
  }
  if (typeof document !== 'undefined') {
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute('content', preset.preview.bg);
  }
}

export function readCachedTheme(): ThemeConfig {
  try {
    if (typeof localStorage === 'undefined') return DEFAULT_THEME;
    const raw = localStorage.getItem(THEME_STORAGE_KEY);
    if (!raw) return DEFAULT_THEME;
    return sanitizeTheme(JSON.parse(raw));
  } catch {
    return DEFAULT_THEME;
  }
}

export function writeCachedTheme(config: ThemeConfig): void {
  try {
    if (typeof localStorage === 'undefined') return;
    localStorage.setItem(THEME_STORAGE_KEY, JSON.stringify(sanitizeTheme(config)));
  } catch {
    // Private mode and quota errors leave the in-memory theme intact.
  }
}

export function createThemeSaver(
  put: (config: ThemeConfig) => Promise<void> | void,
  delay = 450,
) {
  let timer: ReturnType<typeof setTimeout> | undefined;
  let latest: ThemeConfig | null = null;
  return {
    schedule(config: ThemeConfig) {
      latest = sanitizeTheme(config);
      if (timer) clearTimeout(timer);
      timer = setTimeout(() => {
        timer = undefined;
        const next = latest;
        latest = null;
        if (next) void put(next);
      }, delay);
    },
    flush() {
      if (timer) clearTimeout(timer);
      timer = undefined;
      const next = latest;
      latest = null;
      if (next) void put(next);
    },
    cancel() {
      if (timer) clearTimeout(timer);
      timer = undefined;
      latest = null;
    },
  };
}

export interface GraphPalette {
  background: string;
  node: string;
  label: string;
  muted: string;
  edge: string;
  onNode: string;
}

export function readGraphPalette(
  style: { getPropertyValue(name: string): string },
): GraphPalette {
  const pickColor = (name: string, fallback: string) => {
    const value = style.getPropertyValue(name).trim();
    return value || fallback;
  };
  return {
    background: pickColor('--oj-bg', '#0b0f14'),
    node: pickColor('--oj-accent', '#22d3ee'),
    label: pickColor('--oj-text', '#e7eef6'),
    muted: pickColor('--oj-text-muted', '#93a1b3'),
    edge: pickColor('--oj-border', 'rgba(226, 232, 240, 0.35)'),
    onNode: pickColor('--oj-accent-fg', '#062026'),
  };
}

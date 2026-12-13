import { afterEach, describe, expect, it, vi } from 'vitest';
import bootHtml from '../../index.html?raw';
import bootScript from '../../public/theme-boot.js?raw';
import {
  applyTheme,
  createThemeSaver,
  PRESET_IDS,
  presetConfig,
  readCachedTheme,
  readGraphPalette,
  readableForeground,
  reduceTheme,
  sanitizeTheme,
  THEME_STORAGE_KEY,
  writeCachedTheme,
  type ThemeTarget,
} from './theme';

function memoryStorage() {
  const values = new Map<string, string>();
  return {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => { values.set(key, value); },
    removeItem: (key: string) => { values.delete(key); },
  };
}

function fakeRoot(): ThemeTarget & { attrs: Record<string, string>; props: Record<string, string>; classes: Set<string> } {
  const attrs: Record<string, string> = {};
  const props: Record<string, string> = {};
  const classes = new Set<string>();
  return {
    attrs,
    props,
    classes,
    setAttribute(name, value) { attrs[name] = value; },
    classList: {
      add: (...tokens) => { for (const token of tokens) classes.add(token); },
      remove: (...tokens) => { for (const token of tokens) classes.delete(token); },
    },
    style: {
      setProperty(name, value) { props[name] = value; },
      removeProperty(name) { delete props[name]; },
    },
  };
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe('theme engine', () => {
  it('picks a readable accent foreground', () => {
    expect(readableForeground('#ffffff')).toBe('#141413');
    expect(readableForeground('#000000')).toBe('#f7f7f5');
    expect(readableForeground('#22d3ee')).toBe('#141413');
    expect(readableForeground('#2f5fbe')).toBe('#f7f7f5');
    expect(readableForeground('#abc')).toBe(readableForeground('#aabbcc'));
  });

  it('switches presets and keeps later nav chrome changes', () => {
    const tactical = reduceTheme(presetConfig('classic'), { type: 'preset', preset: 'tactical-hud' });
    expect(tactical.preset).toBe('tactical-hud');
    expect(tactical.fontPairing).toBe('mono-hud');
    expect(tactical.radius).toBe('sharp');
    const rail = reduceTheme(tactical, { type: 'nav', navStyle: 'floating-rail' });
    expect(rail.preset).toBe('tactical-hud');
    expect(rail.navStyle).toBe('floating-rail');
    const top = reduceTheme(presetConfig('daylight-editorial'), { type: 'nav', navStyle: 'top-bar' });
    expect(top.navStyle).toBe('top-bar');
    expect(top.preset).toBe('daylight-editorial');
    expect(reduceTheme(top, { type: 'reset' }).preset).toBe('classic');
  });

  it('applies nav style, scheme, and custom accent on the document root', () => {
    const root = fakeRoot();
    applyTheme({
      ...presetConfig('executive-glass'),
      navStyle: 'floating-rail',
      accent: '#112233',
    }, root);
    expect(root.attrs['data-oj-preset']).toBe('executive-glass');
    expect(root.attrs['data-oj-nav']).toBe('floating-rail');
    expect(root.attrs['data-oj-scheme']).toBe('dark');
    expect(root.classes.has('dark')).toBe(true);
    expect(root.props['--oj-accent']).toBe('#112233');
    expect(root.props['--oj-accent-fg']).toBe('#f7f7f5');

    applyTheme(presetConfig('daylight-editorial'), root);
    expect(root.attrs['data-oj-nav']).toBe('top-bar');
    expect(root.attrs['data-oj-scheme']).toBe('light');
    expect(root.classes.has('light')).toBe(true);
    expect(root.classes.has('dark')).toBe(false);
    expect(root.props['--oj-accent']).toBeUndefined();
  });

  it('persists a sanitized theme and ignores injected values', () => {
    vi.stubGlobal('localStorage', memoryStorage());
    writeCachedTheme({
      ...presetConfig('nordic-minimal'),
      navStyle: 'sidebar',
      accent: 'cobalt',
    });
    expect(readCachedTheme().preset).toBe('nordic-minimal');
    expect(readCachedTheme().accent).toBe('cobalt');
    localStorage.setItem(THEME_STORAGE_KEY, JSON.stringify({
      preset: 'not-real',
      accent: 'javascript:alert(1)',
      navStyle: 'top-bar',
    }));
    const sanitized = readCachedTheme();
    expect(sanitized.preset).toBe('classic');
    expect(sanitized.accent).toBe('preset');
    expect(sanitized.navStyle).toBe('top-bar');
    expect(sanitizeTheme({ accent: '#abc' }).accent).toBe('#aabbcc');
  });

  it('debounces remote saves and keeps the latest config', () => {
    vi.useFakeTimers();
    const saved: string[] = [];
    const saver = createThemeSaver((config) => { saved.push(config.preset); }, 400);
    saver.schedule(presetConfig('classic'));
    saver.schedule(presetConfig('midnight-neon'));
    vi.advanceTimersByTime(399);
    expect(saved).toEqual([]);
    vi.advanceTimersByTime(1);
    expect(saved).toEqual(['midnight-neon']);
  });

  it('reads graph colors from theme variables for light and dark canvases', () => {
    const light = readGraphPalette({
      getPropertyValue: (name) => ({
        '--oj-bg': '#f7f5f0',
        '--oj-text': '#141413',
        '--oj-text-muted': '#5e594f',
        '--oj-accent': '#8f3d2b',
        '--oj-accent-fg': '#fff8f4',
        '--oj-border': 'rgba(20, 20, 19, 0.35)',
      }[name] ?? ''),
    });
    const dark = readGraphPalette({
      getPropertyValue: (name) => ({
        '--oj-bg': '#06080b',
        '--oj-text': '#e7fff4',
        '--oj-accent': '#3ee0a0',
        '--oj-border': 'rgba(62, 255, 176, 0.35)',
      }[name] ?? ''),
    });
    expect(light.label).toBe('#141413');
    expect(light.background).toBe('#f7f5f0');
    expect(light.node).toBe('#8f3d2b');
    expect(dark.label).toBe('#e7fff4');
    expect(dark.node).toBe('#3ee0a0');
    expect(light.label).not.toBe(dark.label);
  });

  it('boot script names every preset', () => {
    expect(bootHtml).toContain('src="/theme-boot.js"');
    const scripts = bootHtml.match(/<script\b[^>]*>[\s\S]*?<\/script>/g) ?? [];
    expect(scripts.length).toBeGreaterThan(0);
    for (const tag of scripts) {
      expect(tag).toMatch(/\bsrc="/);
      expect(tag).toMatch(/<script\b[^>]*>\s*<\/script>/);
    }
    for (const id of PRESET_IDS) expect(bootScript).toContain(id);
    expect(bootScript).toContain('openjarvis-ui-theme');
  });
});

import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

vi.mock('../../lib/api', () => ({
  fetchAuthSession: vi.fn(async () => ({ authenticated: false, hosted: false })),
  fetchUiTheme: vi.fn(),
  saveUiTheme: vi.fn(async () => undefined),
  deleteUiTheme: vi.fn(async () => ({})),
  getApiKey: () => '',
}));

vi.stubGlobal('localStorage', {
  getItem: () => null,
  setItem: () => {},
  removeItem: () => {},
});

async function renderWith(config: Record<string, string> | null, panel: boolean) {
  const { MemoryRouter } = await import('react-router');
  const { presetConfig } = await import('../../lib/theme');
  const { ThemeProvider } = await import('./ThemeProvider');
  const { ThemeStudioPanel } = await import('./ThemeStudio');
  const { useTheme } = await import('./theme-context');

  function Probe() {
    const { config: current } = useTheme();
    return (
      <div
        data-preset={current.preset}
        data-nav={current.navStyle}
        data-font={current.fontPairing}
        data-radius={current.radius}
      />
    );
  }

  const initial = config
    ? { ...presetConfig(config.preset as 'classic'), ...config }
    : presetConfig('classic');

  return renderToStaticMarkup(
    <MemoryRouter>
      <ThemeProvider initialConfig={initial as never}>
        {panel ? <ThemeStudioPanel /> : <Probe />}
      </ThemeProvider>
    </MemoryRouter>,
  );
}

describe('ThemeProvider and studio', () => {
  it('renders every preset and the chrome, density, radius, and type controls', async () => {
    const html = await renderWith(null, true);
    expect(html).toContain('OpenJarvis Classic');
    expect(html).toContain('Executive Glass');
    expect(html).toContain('Tactical Command HUD');
    expect(html).toContain('Daylight Editorial');
    expect(html).toContain('Nordic Minimal');
    expect(html).toContain('Midnight Neon');
    expect(html).toContain('Sidebar');
    expect(html).toContain('Floating Rail');
    expect(html).toContain('Top Bar');
    expect(html).toContain('Compact');
    expect(html).toContain('Spacious');
    expect(html).toContain('Sharp');
    expect(html).toContain('Rounded');
    expect(html).toContain('Editorial');
    expect(html).toContain('Mono HUD');
    expect(html).toContain('Reset to Default');
    expect(html).toContain('aria-pressed="true"');
  });

  it('exposes the active preset and nav style from the provider', async () => {
    const html = await renderWith({
      preset: 'daylight-editorial',
      navStyle: 'top-bar',
    }, false);
    expect(html).toContain('data-preset="daylight-editorial"');
    expect(html).toContain('data-nav="top-bar"');
    expect(html).toContain('data-font="editorial"');
  });

  it('starts a floating rail from the executive preset', async () => {
    const html = await renderWith({ preset: 'executive-glass' }, false);
    expect(html).toContain('data-preset="executive-glass"');
    expect(html).toContain('data-nav="floating-rail"');
  });
});

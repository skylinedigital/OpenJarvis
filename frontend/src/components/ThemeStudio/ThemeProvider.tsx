import { useEffect, useMemo, useRef, useState } from 'react';
import { useLocation } from 'react-router';
import {
  deleteUiTheme,
  fetchAuthSession,
  fetchUiTheme,
  getApiKey,
  saveUiTheme,
} from '../../lib/api';
import { useAppStore } from '../../lib/store';
import {
  applyTheme,
  createThemeSaver,
  PRESETS,
  readCachedTheme,
  reduceTheme,
  sanitizeTheme,
  writeCachedTheme,
  type ThemeAction,
  type ThemeConfig,
} from '../../lib/theme';
import { ThemeContext } from './theme-context';
import { ThemeStudioDrawer } from './ThemeStudio';

export { useTheme } from './theme-context';

export function ThemeProvider({
  children,
  initialConfig,
}: {
  children: React.ReactNode;
  initialConfig?: ThemeConfig;
}) {
  const location = useLocation();
  const [config, setConfig] = useState<ThemeConfig>(() => initialConfig ?? readCachedTheme());
  const [studioOpen, setStudioOpen] = useState(false);
  const dirty = useRef(false);
  const synced = useRef(false);
  const skipSave = useRef(false);
  const saver = useMemo(
    () => createThemeSaver((next) => saveUiTheme(next).then(() => undefined)),
    [],
  );

  useEffect(() => {
    applyTheme(config);
    writeCachedTheme(config);
    const scheme = PRESETS[config.preset].scheme === 'light' ? 'light' : 'dark';
    const current = useAppStore.getState().settings.theme;
    if (current !== scheme) {
      useAppStore.getState().updateSettings({ theme: scheme });
    }
    if (skipSave.current) {
      skipSave.current = false;
      return;
    }
    if (!dirty.current) return;
    saver.schedule(config);
  }, [config, saver]);

  useEffect(() => {
    if (initialConfig || synced.current) return;
    let cancelled = false;
    (async () => {
      try {
        const session = await fetchAuthSession();
        if (!session.authenticated && !getApiKey()) return;
        const remote = sanitizeTheme(await fetchUiTheme());
        if (cancelled) return;
        synced.current = true;
        dirty.current = false;
        setConfig(remote);
      } catch {
        // Keep the cached theme and try again on the next navigation.
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [initialConfig, location.pathname]);

  useEffect(() => () => saver.cancel(), [saver]);

  const dispatch = (action: ThemeAction) => {
    dirty.current = true;
    if (action.type === 'reset') {
      saver.cancel();
      skipSave.current = true;
      setConfig(reduceTheme(config, action));
      void deleteUiTheme().catch(() => undefined);
      return;
    }
    setConfig((current) => reduceTheme(current, action));
  };

  const value = useMemo(
    () => ({ config, studioOpen, setStudioOpen, dispatch }),
    [config, studioOpen],
  );

  return (
    <ThemeContext.Provider value={value}>
      {children}
      {studioOpen && <ThemeStudioDrawer onClose={() => setStudioOpen(false)} />}
    </ThemeContext.Provider>
  );
}

import { useEffect, useState } from 'react';
import { Outlet, useNavigate } from 'react-router';
import { ApprovalBell } from './ApprovalBell';
import { CloudModelPicker } from './Chat/CloudModelPicker';
import { TopBar } from './Chrome/TopBar';
import { Sidebar } from './Sidebar/Sidebar';
import { SystemPulse } from './SystemPulse';
import { useTheme } from './ThemeStudio/theme-context';
import { checkHealth, logoutOwner } from '../lib/api';
import { useHostedMode } from '../lib/hosted';
import { useAppStore } from '../lib/store';

export function Layout() {
  const sidebarOpen = useAppStore((s) => s.sidebarOpen);
  const navStyle = useTheme().config.navStyle;
  const [apiReachable, setApiReachable] = useState<boolean | null>(null);

  useEffect(() => {
    const narrow = window.matchMedia('(max-width: 1023px)');
    const closeOverlays = () => {
      if (!narrow.matches) return;
      const state = useAppStore.getState();
      state.setSidebarOpen(false);
      state.setSystemPanelOpen(false);
    };
    closeOverlays();
    narrow.addEventListener('change', closeOverlays);
    return () => narrow.removeEventListener('change', closeOverlays);
  }, []);

  useEffect(() => {
    const check = () => checkHealth().then(setApiReachable);
    check();
    const interval = setInterval(check, 30000);
    const onFocus = () => check();
    window.addEventListener('focus', onFocus);
    return () => {
      clearInterval(interval);
      window.removeEventListener('focus', onFocus);
    };
  }, []);

  const navigate = useNavigate();
  const hosted = useHostedMode();
  const top = navStyle === 'top-bar';

  return (
    <div className="oj-app flex flex-col h-full w-full overflow-hidden relative" data-oj-chrome={navStyle} style={{ paddingTop: '3px' }}>
      <div className="hud-backdrop" aria-hidden="true" />
      <SystemPulse apiReachable={apiReachable} />
      <ApprovalBell />

      {apiReachable === false && (
        <div
          className="flex items-center gap-3 px-4 py-2 text-sm shrink-0"
          style={{
            background: 'color-mix(in srgb, var(--color-error) 8%, transparent)',
            borderBottom: '1px solid color-mix(in srgb, var(--color-error) 15%, transparent)',
            color: 'var(--color-text)',
          }}
        >
          <span
            className="w-1.5 h-1.5 rounded-full shrink-0"
            style={{ background: 'var(--color-error)' }}
          />
          <span>Cannot reach OpenJarvis backend</span>
          <button
            onClick={() => navigate('/settings')}
            className="text-sm underline cursor-pointer ml-auto shrink-0"
            style={{ color: 'var(--color-accent)', background: 'transparent', border: 'none' }}
          >
            Change URL
          </button>
        </div>
      )}

      {top ? (
        <>
          <TopBar />
          <main className="oj-main flex-1 flex flex-col min-w-0 min-h-0 relative z-10 overflow-hidden">
            <Outlet />
          </main>
        </>
      ) : (
        <div className={`oj-frame flex flex-1 min-h-0 relative z-10 ${navStyle === 'floating-rail' ? 'oj-frame-rail' : ''}`}>
          <Sidebar />
          {sidebarOpen && (
            <div
              className="fixed inset-0 z-20 bg-black/40 md:hidden"
              onClick={() => useAppStore.getState().setSidebarOpen(false)}
            />
          )}
          <main className="oj-main flex-1 flex flex-col min-w-0 h-full relative overflow-hidden">
            <div className={`flex flex-wrap items-center gap-2 py-1 pr-14 shrink-0 ${sidebarOpen ? 'pl-3' : 'pl-28'}`}>
              <CloudModelPicker />
              {hosted && (
                <button
                  type="button"
                  className="min-h-11 px-3 text-sm whitespace-nowrap cursor-pointer"
                  style={{ color: 'var(--color-text-secondary)', background: 'transparent', border: 'none' }}
                  onClick={() => {
                    void logoutOwner().finally(() => navigate('/login'));
                  }}
                >
                  Log out
                </button>
              )}
            </div>
            <div className="flex-1 flex flex-col min-w-0 min-h-0 relative z-[2]">
              <Outlet />
            </div>
          </main>
        </div>
      )}
    </div>
  );
}

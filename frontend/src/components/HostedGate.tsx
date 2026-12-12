import { useEffect, useState } from 'react';
import { Navigate, Outlet, useLocation } from 'react-router';
import { fetchAuthSession } from '../lib/api';
import { setHostedMode } from '../lib/hosted';

export function HostedGate() {
  const location = useLocation();
  const [state, setState] = useState<'loading' | 'in' | 'out'>('loading');

  useEffect(() => {
    let cancelled = false;
    fetchAuthSession()
      .then((session) => {
        if (cancelled) return;
        setHostedMode(session.hosted);
        setState(!session.hosted || session.authenticated ? 'in' : 'out');
      })
      .catch(() => {
        if (!cancelled) setState('in');
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    const onUnauthorized = () => setState('out');
    window.addEventListener('oj-unauthorized', onUnauthorized);
    return () => window.removeEventListener('oj-unauthorized', onUnauthorized);
  }, []);

  if (state === 'loading') {
    return <div className="h-dvh" style={{ background: 'var(--color-bg)' }} />;
  }
  if (state === 'out') {
    const next = `${location.pathname}${location.search}`;
    return <Navigate to={`/login?next=${encodeURIComponent(next)}`} replace />;
  }
  return <Outlet />;
}

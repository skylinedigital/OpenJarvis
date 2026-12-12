import { useState, type FormEvent } from 'react';
import { useNavigate, useSearchParams } from 'react-router';
import { ThemeQuickSwitch } from '../components/ThemeStudio/ThemeStudio';
import { loginOwner } from '../lib/api';
import { setHostedMode } from '../lib/hosted';

export function LoginPage() {
  const [passphrase, setPassphrase] = useState('');
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);
  const navigate = useNavigate();
  const [params] = useSearchParams();

  async function submit(event: FormEvent) {
    event.preventDefault();
    setPending(true);
    setError('');
    try {
      await loginOwner(passphrase);
      setHostedMode(true);
      const next = params.get('next') || '/';
      const safe = next.startsWith('/') && !next.startsWith('//') ? next : '/';
      navigate(safe, { replace: true });
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Sign-in failed');
    } finally {
      setPending(false);
    }
  }

  return (
    <div
      className="min-h-dvh flex items-center justify-center px-4 relative"
      style={{ background: 'var(--color-bg)' }}
    >
      <div className="absolute top-3 right-3">
        <ThemeQuickSwitch />
      </div>
      <form
        onSubmit={submit}
        className="w-full max-w-sm rounded-2xl p-6"
        style={{ background: 'var(--color-surface)', border: '1px solid var(--color-border)' }}
      >
        <h1 className="text-xl font-semibold mb-1" style={{ color: 'var(--color-text)' }}>
          OpenJarvis
        </h1>
        <p className="text-sm mb-5" style={{ color: 'var(--color-text-secondary)' }}>
          Sign in with the owner passphrase.
        </p>
        <label
          className="block text-xs mb-1"
          htmlFor="owner-passphrase"
          style={{ color: 'var(--color-text-secondary)' }}
        >
          Passphrase
        </label>
        <input
          id="owner-passphrase"
          type="password"
          autoComplete="current-password"
          value={passphrase}
          onChange={(event) => setPassphrase(event.target.value)}
          className="w-full min-h-11 px-3 rounded-lg text-sm outline-none"
          style={{
            background: 'var(--color-bg-secondary)',
            color: 'var(--color-text)',
            border: '1px solid var(--color-border)',
          }}
        />
        {error && (
          <p className="text-sm mt-3" style={{ color: 'var(--color-error)' }}>{error}</p>
        )}
        <button
          type="submit"
          disabled={pending || !passphrase}
          className="mt-4 w-full min-h-11 rounded-lg text-sm font-medium cursor-pointer disabled:opacity-50"
          style={{ background: 'var(--color-accent)', color: 'white', border: 'none' }}
        >
          {pending ? 'Signing in…' : 'Sign in'}
        </button>
      </form>
    </div>
  );
}

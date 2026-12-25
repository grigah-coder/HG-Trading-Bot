'use client';

import { useEffect, useState, type FormEvent, type ReactNode } from 'react';
import {
  getSupabaseSession,
  isSupabaseConfigured,
  signInWithPassword,
  signOutSupabase,
  type SupabaseSession,
} from '@/lib/supabase';

export default function AuthGate({ children }: { children: ReactNode }) {
  const [ready, setReady] = useState(false);
  const [session, setSession] = useState<SupabaseSession | null>(null);
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let active = true;
    if (!isSupabaseConfigured()) {
      setReady(true);
      return () => { active = false; };
    }
    void getSupabaseSession().then((value) => {
      if (!active) return;
      setSession(value);
      setReady(true);
    });
    return () => { active = false; };
  }, []);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError('');
    try {
      const value = await signInWithPassword(email.trim(), password);
      setSession(value);
      setPassword('');
      window.dispatchEvent(new Event('hg-auth-changed'));
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'تعذر تسجيل الدخول');
    } finally {
      setBusy(false);
    }
  }

  async function logout() {
    await signOutSupabase();
    setSession(null);
    window.dispatchEvent(new Event('hg-auth-changed'));
  }

  if (!isSupabaseConfigured()) return <>{children}</>;
  if (!ready) {
    return <main className="auth-screen" dir="rtl"><div className="auth-card">جارٍ التحقق من الجلسة…</div></main>;
  }
  if (!session) {
    return (
      <main className="auth-screen" dir="rtl">
        <form className="auth-card" onSubmit={submit}>
          <div className="auth-mark">HG</div>
          <h1>تسجيل الدخول</h1>
          <p>بيانات التداول محمية. سجّل الدخول بحساب Supabase المصرّح له.</p>
          <label htmlFor="auth-email">البريد الإلكتروني</label>
          <input
            id="auth-email"
            type="email"
            autoComplete="username"
            required
            value={email}
            onChange={(event) => setEmail(event.target.value)}
          />
          <label htmlFor="auth-password">كلمة المرور</label>
          <input
            id="auth-password"
            type="password"
            autoComplete="current-password"
            required
            value={password}
            onChange={(event) => setPassword(event.target.value)}
          />
          {error && <p className="auth-error" role="alert">{error}</p>}
          <button type="submit" disabled={busy}>
            {busy ? 'جارٍ تسجيل الدخول…' : 'دخول'}
          </button>
          <small>أنشئ المستخدم المصرّح له من Supabase Dashboard → Authentication → Users.</small>
        </form>
      </main>
    );
  }

  return (
    <>
      {children}
      <button type="button" className="auth-signout" onClick={() => void logout()}>
        خروج · {session.user.email ?? 'الحساب'}
      </button>
    </>
  );
}

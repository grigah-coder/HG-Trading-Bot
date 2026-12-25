'use client';

import { useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react';
import {
  clearAuthRedirect,
  getSupabaseSession,
  isPasswordRecoveryRequest,
  isRememberMeEnabled,
  isSupabaseConfigured,
  onPasswordRecovery,
  requestPasswordReset,
  signInWithPassword,
  signOutSupabase,
  signUpWithPassword,
  updatePassword,
  type SupabaseSession,
} from '@/lib/supabase';

type AuthMode = 'login' | 'signup' | 'forgot' | 'reset';

function errorText(cause: unknown, fallback: string): string {
  return cause instanceof Error && cause.message ? cause.message : fallback;
}

export default function AuthGate({ children }: { children: ReactNode }) {
  const [ready, setReady] = useState(false);
  const [session, setSession] = useState<SupabaseSession | null>(null);
  const [mode, setMode] = useState<AuthMode>('login');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [rememberMe, setRememberMe] = useState(true);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const recoveryRequested = useRef(false);

  useEffect(() => {
    let active = true;
    if (!isSupabaseConfigured()) {
      setReady(true);
      return () => { active = false; };
    }

    setRememberMe(isRememberMeEnabled());
    if (isPasswordRecoveryRequest()) {
      recoveryRequested.current = true;
      setMode('reset');
    }

    let unsubscribe: () => void = () => undefined;
    try {
      unsubscribe = onPasswordRecovery(() => {
        if (!active) return;
        recoveryRequested.current = true;
        setMode('reset');
        setSession(null);
        setError('');
        setMessage('');
      });
    } catch (cause) {
      setError(errorText(cause, 'تعذر تهيئة Supabase Auth'));
    }

    const initialize = async () => {
      try {
        const value = await getSupabaseSession();
        if (!active) return;
        if (recoveryRequested.current || isPasswordRecoveryRequest()) {
          recoveryRequested.current = true;
          setMode('reset');
          if (!value) setError('رابط استعادة كلمة المرور غير صالح أو منتهي الصلاحية.');
        } else {
          setSession(value);
          setMode('login');
        }
      } catch (cause) {
        if (active) setError(errorText(cause, 'تعذر التحقق من الجلسة'));
      } finally {
        if (active) setReady(true);
      }
    };
    void initialize();

    return () => {
      active = false;
      unsubscribe();
    };
  }, []);

  function notifyAuthChanged() {
    if (typeof window !== 'undefined') window.dispatchEvent(new Event('hg-auth-changed'));
  }

  function changeMode(next: AuthMode) {
    setMode(next);
    setError('');
    setMessage('');
    setPassword('');
    setConfirmPassword('');
  }

  async function cancelRecovery() {
    recoveryRequested.current = false;
    await signOutSupabase();
    clearAuthRedirect();
    changeMode('login');
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError('');
    setMessage('');

    if ((mode === 'signup' || mode === 'reset') && password.length < 6) {
      setError('كلمة المرور يجب أن تكون 6 أحرف على الأقل.');
      return;
    }
    if ((mode === 'signup' || mode === 'reset') && password !== confirmPassword) {
      setError('كلمة المرور وتأكيدها غير متطابقتين.');
      return;
    }

    setBusy(true);
    try {
      if (mode === 'login') {
        const value = await signInWithPassword(email.trim(), password, rememberMe);
        setSession(value);
        setPassword('');
        notifyAuthChanged();
      } else if (mode === 'signup') {
        const result = await signUpWithPassword(email.trim(), password);
        if (result.session) {
          setSession(result.session);
          setPassword('');
          setConfirmPassword('');
          notifyAuthChanged();
        } else {
          setMode('login');
          setMessage('تم إنشاء الحساب. تحقّق من بريدك الإلكتروني قبل تسجيل الدخول.');
        }
      } else if (mode === 'forgot') {
        await requestPasswordReset(email.trim());
        setMessage('إذا كان البريد مسجّلًا، فسيصلك رابط لاستعادة كلمة المرور.');
      } else {
        await updatePassword(password);
        recoveryRequested.current = false;
        setSession(null);
        setPassword('');
        setConfirmPassword('');
        setMode('login');
        setMessage('تم تغيير كلمة المرور. سجّل الدخول بكلمة المرور الجديدة.');
      }
    } catch (cause) {
      setError(errorText(cause, 'تعذر إكمال العملية. حاول مرة أخرى.'));
    } finally {
      setBusy(false);
    }
  }

  async function logout() {
    await signOutSupabase();
    setSession(null);
    setMode('login');
    notifyAuthChanged();
  }

  if (!isSupabaseConfigured()) return <>{children}</>;
  if (!ready) {
    return <main className="auth-screen" dir="rtl"><div className="auth-card">جارٍ التحقق من الجلسة…</div></main>;
  }
  if (!session && mode !== 'reset') {
    const title = mode === 'signup' ? 'إنشاء حساب' : mode === 'forgot' ? 'استعادة كلمة المرور' : 'تسجيل الدخول';
    const description = mode === 'signup'
      ? 'أنشئ حساب Supabase جديد. بيانات البوت تبقى مقيدة بصاحب البيانات المصرّح له.'
      : mode === 'forgot'
        ? 'أدخل بريدك الإلكتروني وسنرسل لك رابط استعادة كلمة المرور.'
        : 'بيانات التداول محمية. سجّل الدخول بحساب Supabase المصرّح له.';
    const submitLabel = mode === 'signup' ? 'إنشاء الحساب' : mode === 'forgot' ? 'إرسال رابط الاستعادة' : 'دخول';
    const busyLabel = mode === 'signup' ? 'جارٍ إنشاء الحساب…' : mode === 'forgot' ? 'جارٍ إرسال الرابط…' : 'جارٍ تسجيل الدخول…';

    return (
      <main className="auth-screen" dir="rtl">
        <form className="auth-card" onSubmit={submit}>
          <div className="auth-mark">HG</div>
          <h1>{title}</h1>
          <p>{description}</p>

          <div className="auth-field">
            <label htmlFor="auth-email">البريد الإلكتروني</label>
            <input
              id="auth-email"
              type="email"
              autoComplete="email"
              required
              value={email}
              onChange={(event) => setEmail(event.target.value)}
            />
          </div>

          {mode !== 'forgot' && (
            <div className="auth-field">
              <label htmlFor="auth-password">كلمة المرور</label>
              <input
                id="auth-password"
                type="password"
                autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
                minLength={mode === 'login' ? undefined : 6}
                required
                value={password}
                onChange={(event) => setPassword(event.target.value)}
              />
            </div>
          )}

          {mode === 'signup' && (
            <div className="auth-field">
              <label htmlFor="auth-confirm-password">تأكيد كلمة المرور</label>
              <input
                id="auth-confirm-password"
                type="password"
                autoComplete="new-password"
                minLength={6}
                required
                value={confirmPassword}
                onChange={(event) => setConfirmPassword(event.target.value)}
              />
            </div>
          )}

          {mode === 'login' && (
            <div className="auth-options">
              <label className="auth-checkbox">
                <input
                  type="checkbox"
                  checked={rememberMe}
                  onChange={(event) => setRememberMe(event.target.checked)}
                />
                <span>تذكرني على هذا الجهاز</span>
              </label>
              <button type="button" className="auth-link" onClick={() => changeMode('forgot')}>
                نسيت كلمة المرور؟
              </button>
            </div>
          )}

          {error && <p className="auth-error" role="alert">{error}</p>}
          {message && <p className="auth-success" role="status">{message}</p>}
          <button type="submit" disabled={busy}>{busy ? busyLabel : submitLabel}</button>

          {mode === 'login' && (
            <div className="auth-switch">
              <span>ليس لديك حساب؟</span>
              <button type="button" className="auth-link" onClick={() => changeMode('signup')}>إنشاء حساب</button>
            </div>
          )}
          {mode === 'signup' && (
            <button type="button" className="auth-link auth-back" onClick={() => changeMode('login')}>
              لديك حساب؟ تسجيل الدخول
            </button>
          )}
          {mode === 'forgot' && (
            <button type="button" className="auth-link auth-back" onClick={() => changeMode('login')}>
              العودة إلى تسجيل الدخول
            </button>
          )}
          {mode === 'login' && <small>تذكرني يحفظ جلسة الدخول فقط؛ لا نحفظ كلمة المرور.</small>}
          {mode === 'signup' && <small>إذا تطلبت Supabase تأكيد البريد، ستصلك رسالة قبل تسجيل الدخول.</small>}
        </form>
      </main>
    );
  }

  if (mode === 'reset') {
    return (
      <main className="auth-screen" dir="rtl">
        <form className="auth-card" onSubmit={submit}>
          <div className="auth-mark">HG</div>
          <h1>اختر كلمة مرور جديدة</h1>
          <p>أدخل كلمة مرور جديدة لحساب Supabase، ثم سجّل الدخول بها.</p>
          <div className="auth-field">
            <label htmlFor="auth-new-password">كلمة المرور الجديدة</label>
            <input
              id="auth-new-password"
              type="password"
              autoComplete="new-password"
              minLength={6}
              required
              value={password}
              onChange={(event) => setPassword(event.target.value)}
            />
          </div>
          <div className="auth-field">
            <label htmlFor="auth-confirm-new-password">تأكيد كلمة المرور الجديدة</label>
            <input
              id="auth-confirm-new-password"
              type="password"
              autoComplete="new-password"
              minLength={6}
              required
              value={confirmPassword}
              onChange={(event) => setConfirmPassword(event.target.value)}
            />
          </div>
          {error && <p className="auth-error" role="alert">{error}</p>}
          {message && <p className="auth-success" role="status">{message}</p>}
          <button type="submit" disabled={busy}>{busy ? 'جارٍ حفظ كلمة المرور…' : 'حفظ كلمة المرور'}</button>
          <button type="button" className="auth-link auth-back" onClick={() => void cancelRecovery()}>
            العودة إلى تسجيل الدخول
          </button>
        </form>
      </main>
    );
  }

  return (
    <>
      {children}
      <button type="button" className="auth-signout" onClick={() => void logout()}>
        خروج · {session?.user.email ?? 'الحساب'}
      </button>
    </>
  );
}

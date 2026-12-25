import {
  createClient,
  type Session as AuthSession,
  type SupabaseClient,
} from '@supabase/supabase-js';

/** Browser Supabase Auth session + owner-scoped read-only PostgREST access. */
export interface SupabaseSession {
  access_token: string;
  refresh_token: string;
  expires_at: number;
  user: { id: string; email?: string };
}

export interface SignUpResult {
  session: SupabaseSession | null;
  needsConfirmation: boolean;
}

const SESSION_KEY = 'hg-trading-supabase-session';
const REMEMBER_KEY = 'hg-trading-supabase-remember';
const memoryStorage = new Map<string, string>();

function getUrl(): string | null {
  return process.env.NEXT_PUBLIC_SUPABASE_URL ?? null;
}

function getAnonKey(): string | null {
  return process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY ?? null;
}

export function isSupabaseConfigured(): boolean {
  return Boolean(getUrl() && getAnonKey());
}

function getLocalStorage(): Storage | null {
  if (typeof window === 'undefined') return null;
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

function getSessionStorage(): Storage | null {
  if (typeof window === 'undefined') return null;
  try {
    return window.sessionStorage;
  } catch {
    return null;
  }
}

function rememberEnabled(): boolean {
  const storage = getLocalStorage();
  if (!storage) return true;
  try {
    return storage.getItem(REMEMBER_KEY) !== 'false';
  } catch {
    return true;
  }
}

export function isRememberMeEnabled(): boolean {
  return rememberEnabled();
}

function setRememberPreference(value: boolean): void {
  try {
    getLocalStorage()?.setItem(REMEMBER_KEY, String(value));
  } catch {
    // Storage can be unavailable in private browsing; the session still works.
  }
}

/**
 * Supabase Auth stores tokens, never the user's password. The adapter keeps
 * persistent sessions in localStorage and non-remembered sessions in
 * sessionStorage, while also reading either location during migration.
 */
const authStorage = {
  getItem(key: string): string | null {
    const local = getLocalStorage();
    const session = getSessionStorage();
    const primary = rememberEnabled() ? local : session;
    const secondary = rememberEnabled() ? session : local;
    try {
      return primary?.getItem(key) ?? secondary?.getItem(key) ?? memoryStorage.get(key) ?? null;
    } catch {
      return memoryStorage.get(key) ?? null;
    }
  },
  setItem(key: string, value: string): void {
    const local = getLocalStorage();
    const session = getSessionStorage();
    const target = rememberEnabled() ? local : session;
    const other = rememberEnabled() ? session : local;
    try {
      other?.removeItem(key);
      memoryStorage.delete(key);
      if (target) target.setItem(key, value);
      else memoryStorage.set(key, value);
    } catch {
      memoryStorage.set(key, value);
    }
  },
  removeItem(key: string): void {
    try {
      getLocalStorage()?.removeItem(key);
      getSessionStorage()?.removeItem(key);
    } catch {
      // Ignore storage restrictions and clear the in-memory fallback below.
    }
    memoryStorage.delete(key);
  },
};

function toSupabaseSession(session: AuthSession | null): SupabaseSession | null {
  if (!session?.access_token || !session.refresh_token || !session.user?.id) return null;
  return {
    access_token: session.access_token,
    refresh_token: session.refresh_token,
    expires_at: session.expires_at ?? Math.floor(Date.now() / 1000) + (session.expires_in || 3600),
    user: { id: session.user.id, email: session.user.email ?? undefined },
  };
}

/** Migrate sessions created by the previous lightweight auth implementation. */
function migrateLegacySessions(): void {
  for (const storage of [getLocalStorage(), getSessionStorage()]) {
    if (!storage) continue;
    let raw: string | null = null;
    try {
      raw = storage.getItem(SESSION_KEY);
    } catch {
      continue;
    }
    if (!raw) continue;
    try {
      const value = JSON.parse(raw) as Partial<AuthSession>;
      if (
        typeof value.access_token !== 'string'
        || typeof value.refresh_token !== 'string'
        || typeof value.user?.id !== 'string'
      ) {
        storage.removeItem(SESSION_KEY);
        continue;
      }
      const now = Math.floor(Date.now() / 1000);
      const expiresAt = typeof value.expires_at === 'number'
        ? value.expires_at
        : now + (typeof value.expires_in === 'number' ? value.expires_in : 3600);
      const needsMigration = value.token_type !== 'bearer'
        || typeof value.expires_in !== 'number'
        || typeof value.expires_at !== 'number';
      if (needsMigration) {
        storage.setItem(SESSION_KEY, JSON.stringify({
          ...value,
          expires_in: typeof value.expires_in === 'number'
            ? value.expires_in
            : Math.max(0, expiresAt - now),
          expires_at: expiresAt,
          token_type: 'bearer',
        }));
      }
    } catch {
      storage.removeItem(SESSION_KEY);
    }
  }
}

let client: SupabaseClient | null = null;
let clientUrl = '';
let clientKey = '';

function getClient(): SupabaseClient | null {
  const url = getUrl();
  const key = getAnonKey();
  if (!url || !key) return null;
  if (key.startsWith('sb_secret_')) {
    throw new Error('لا يمكن استخدام مفتاح Secret في المتصفح. استخدم المفتاح العام فقط.');
  }
  if (client && clientUrl === url && clientKey === key) return client;

  migrateLegacySessions();

  // supabase-js sends the API key as a Bearer token for some auth requests.
  // New publishable keys are not JWTs and must use the apikey header only.
  const authFetch: typeof fetch = async (input, init) => {
    const headers = new Headers(init?.headers);
    if (key.startsWith('sb_publishable_') && headers.get('Authorization') === `Bearer ${key}`) {
      headers.delete('Authorization');
    }
    return fetch(input, { ...init, headers });
  };

  client = createClient(url, key, {
    auth: {
      persistSession: true,
      autoRefreshToken: typeof window !== 'undefined' && typeof window.document !== 'undefined',
      detectSessionInUrl: typeof window !== 'undefined' && typeof window.location !== 'undefined',
      storage: authStorage,
      storageKey: SESSION_KEY,
      flowType: authFlowType(),
    },
    global: { fetch: authFetch },
  });
  clientUrl = url;
  clientKey = key;
  return client;
}

function clearStoredSession(): void {
  authStorage.removeItem(SESSION_KEY);
  authStorage.removeItem(`${SESSION_KEY}-code-verifier`);
}

function recoveryRedirectUrl(): string | undefined {
  if (typeof window === 'undefined' || !window.location) return undefined;
  return `${window.location.origin}/?recovery=1`;
}

function authFlowType(): 'implicit' | 'pkce' {
  if (typeof window === 'undefined' || !window.location) return 'implicit';
  const query = new URLSearchParams(window.location.search);
  const hash = new URLSearchParams(window.location.hash.replace(/^[#?]+/, ''));
  return query.has('code') || hash.has('code') ? 'pkce' : 'implicit';
}

export function isPasswordRecoveryRequest(): boolean {
  if (typeof window === 'undefined' || !window.location) return false;
  const query = new URLSearchParams(window.location.search);
  if (query.get('recovery') === '1' || query.get('type') === 'recovery') return true;
  const hash = new URLSearchParams(window.location.hash.replace(/^[#?]+/, ''));
  return hash.get('type') === 'recovery';
}

export function clearAuthRedirect(): void {
  if (typeof window === 'undefined' || !window.location || !window.history) return;
  const url = new URL(window.location.href);
  url.searchParams.delete('recovery');
  url.searchParams.delete('code');
  url.hash = '';
  window.history.replaceState({}, '', `${url.pathname}${url.search}`);
}

export function onPasswordRecovery(callback: () => void): () => void {
  const authClient = getClient();
  if (!authClient) return () => undefined;
  const { data } = authClient.auth.onAuthStateChange((event) => {
    if (event === 'PASSWORD_RECOVERY') callback();
  });
  return () => data.subscription.unsubscribe();
}

export async function signInWithPassword(
  email: string,
  password: string,
  remember = true,
): Promise<SupabaseSession> {
  setRememberPreference(remember);
  const authClient = getClient();
  if (!authClient) throw new Error('Supabase is not configured');
  const { data, error } = await authClient.auth.signInWithPassword({ email, password });
  if (error) throw error;
  const session = toSupabaseSession(data.session);
  if (!session) throw new Error('Supabase Auth returned an invalid session');
  return session;
}

export async function signUpWithPassword(email: string, password: string): Promise<SignUpResult> {
  const authClient = getClient();
  if (!authClient) throw new Error('Supabase is not configured');
  const redirectTo = typeof window !== 'undefined' && window.location
    ? `${window.location.origin}/?confirmed=1`
    : undefined;
  const { data, error } = await authClient.auth.signUp({
    email,
    password,
    options: { emailRedirectTo: redirectTo },
  });
  if (error) throw error;
  return { session: toSupabaseSession(data.session), needsConfirmation: !data.session };
}

export async function requestPasswordReset(email: string): Promise<void> {
  const authClient = getClient();
  if (!authClient) throw new Error('Supabase is not configured');
  const { error } = await authClient.auth.resetPasswordForEmail(email, {
    redirectTo: recoveryRedirectUrl(),
  });
  if (error) throw error;
}

export async function updatePassword(password: string): Promise<void> {
  const authClient = getClient();
  if (!authClient) throw new Error('Supabase is not configured');
  const { error } = await authClient.auth.updateUser({ password });
  if (error) throw error;
  try {
    await authClient.auth.signOut({ scope: 'local' });
  } catch {
    // The local session must still be cleared if the network is unavailable.
  }
  clearStoredSession();
  clearAuthRedirect();
}

export async function getSupabaseSession(): Promise<SupabaseSession | null> {
  try {
    const authClient = getClient();
    if (!authClient) return null;
    const { data, error } = await authClient.auth.getSession();
    if (error) throw error;
    return toSupabaseSession(data.session);
  } catch {
    clearStoredSession();
    return null;
  }
}

export async function signOutSupabase(): Promise<void> {
  try {
    const authClient = getClient();
    if (authClient) await authClient.auth.signOut({ scope: 'local' });
  } catch {
    // Local logout must still complete if the Auth endpoint is unavailable.
  }
  clearStoredSession();
}

/** null means unavailable; [] means a successful query with no rows. */
export async function supabaseSelect<T = unknown>(
  table: string,
  order = 'created_at',
  descending = true,
): Promise<T[] | null> {
  const url = getUrl();
  const key = getAnonKey();
  if (!url || !key) return null;
  const session = await getSupabaseSession();
  if (!session) return null;
  const orderParam = `${order}.${descending ? 'desc' : 'asc'}`;
  const endpoint = `${url.replace(/\/$/, '')}/rest/v1/${table}?select=*&order=${encodeURIComponent(orderParam)}&limit=100`;
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 8000);
  try {
    const res = await fetch(endpoint, {
      headers: {
        apikey: key,
        Authorization: `Bearer ${session.access_token}`,
        'Content-Type': 'application/json',
      },
      signal: controller.signal,
      cache: 'no-store',
    });
    if (!res.ok) return null;
    const data = (await res.json()) as unknown;
    return Array.isArray(data) ? (data as T[]) : null;
  } catch {
    return null;
  } finally {
    clearTimeout(timeout);
  }
}

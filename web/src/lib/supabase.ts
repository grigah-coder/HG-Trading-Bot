/** Browser Supabase Auth session + owner-scoped read-only PostgREST access. */
export interface SupabaseSession {
  access_token: string;
  refresh_token: string;
  expires_at: number;
  user: { id: string; email?: string };
}

const SESSION_KEY = 'hg-trading-supabase-session';

function getUrl(): string | null {
  return process.env.NEXT_PUBLIC_SUPABASE_URL ?? null;
}

function getAnonKey(): string | null {
  return process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY ?? null;
}

export function isSupabaseConfigured(): boolean {
  return Boolean(getUrl() && getAnonKey());
}

function readStoredSession(): SupabaseSession | null {
  if (typeof window === 'undefined') return null;
  try {
    const raw = window.localStorage.getItem(SESSION_KEY);
    if (!raw) return null;
    const value = JSON.parse(raw) as Partial<SupabaseSession>;
    if (
      typeof value.access_token !== 'string'
      || typeof value.refresh_token !== 'string'
      || typeof value.expires_at !== 'number'
      || typeof value.user?.id !== 'string'
    ) return null;
    return value as SupabaseSession;
  } catch {
    return null;
  }
}

function storeSession(value: SupabaseSession | null): void {
  if (typeof window === 'undefined') return;
  if (value) window.localStorage.setItem(SESSION_KEY, JSON.stringify(value));
  else window.localStorage.removeItem(SESSION_KEY);
}

function normalizeSession(payload: Record<string, unknown>): SupabaseSession | null {
  const user = payload.user as Record<string, unknown> | undefined;
  const expiresIn = Number(payload.expires_in ?? 3600);
  if (
    typeof payload.access_token !== 'string'
    || typeof payload.refresh_token !== 'string'
    || typeof user?.id !== 'string'
    || !Number.isFinite(expiresIn)
  ) return null;
  return {
    access_token: payload.access_token,
    refresh_token: payload.refresh_token,
    expires_at: Math.floor(Date.now() / 1000) + expiresIn,
    user: { id: user.id, email: typeof user.email === 'string' ? user.email : undefined },
  };
}

async function authRequest(
  path: string,
  body: Record<string, string>,
  accessToken?: string,
): Promise<Record<string, unknown>> {
  const url = getUrl();
  const key = getAnonKey();
  if (!url || !key) throw new Error('Supabase is not configured');
  const response = await fetch(`${url.replace(/\/$/, '')}/auth/v1/${path}`, {
    method: 'POST',
    headers: {
      apikey: key,
      Authorization: `Bearer ${accessToken ?? key}`,
      'Content-Type': 'application/json',
    },
    body: JSON.stringify(body),
    cache: 'no-store',
  });
  const payload = await response.json().catch(() => ({})) as Record<string, unknown>;
  if (!response.ok) {
    const message = payload.msg ?? payload.message ?? payload.error_description ?? payload.error;
    throw new Error(typeof message === 'string' ? message : `Supabase Auth failed (${response.status})`);
  }
  return payload;
}

export async function signInWithPassword(email: string, password: string): Promise<SupabaseSession> {
  const payload = await authRequest('token?grant_type=password', { email, password });
  const session = normalizeSession(payload);
  if (!session) throw new Error('Supabase Auth returned an invalid session');
  storeSession(session);
  return session;
}

export async function getSupabaseSession(): Promise<SupabaseSession | null> {
  let session = readStoredSession();
  if (!session) return null;
  if (session.expires_at * 1000 > Date.now() + 60_000) return session;
  try {
    const payload = await authRequest('token?grant_type=refresh_token', {
      refresh_token: session.refresh_token,
    });
    session = normalizeSession(payload);
    storeSession(session);
    return session;
  } catch {
    storeSession(null);
    return null;
  }
}

export async function signOutSupabase(): Promise<void> {
  const session = await getSupabaseSession();
  if (session) {
    try {
      const url = getUrl();
      const key = getAnonKey();
      if (url && key) {
        await fetch(`${url.replace(/\/$/, '')}/auth/v1/logout`, {
          method: 'POST',
          headers: {
            apikey: key,
            Authorization: `Bearer ${session.access_token}`,
          },
          cache: 'no-store',
        });
      }
    } catch {
      // Local logout must still complete if the Auth endpoint is unavailable.
    }
  }
  storeSession(null);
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

/**
 * Minimal Supabase REST client for the web app.
 *
 * Uses Supabase's PostgREST endpoint directly (no @supabase/supabase-js
 * dependency) so the app stays lean. Reads `NEXT_PUBLIC_SUPABASE_URL` and
 * `NEXT_PUBLIC_SUPABASE_ANON_KEY` — both already set on the Vercel project.
 *
 * RLS allows anonymous SELECT, so the anon key is enough for reads. Writes
 * (training triggers) go through the bot's control API, not Supabase.
 */

export interface SupabaseClient {
  select: <T = unknown>(table: string) => Promise<T[]>;
}

function getUrl(): string | null {
  if (typeof process === 'undefined') return null;
  return process.env.NEXT_PUBLIC_SUPABASE_URL ?? null;
}

function getAnonKey(): string | null {
  if (typeof process === 'undefined') return null;
  return process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY ?? null;
}

/** Whether Supabase is configured (env vars present). */
export function isSupabaseConfigured(): boolean {
  return Boolean(getUrl() && getAnonKey());
}

/**
 * Query a Supabase table via PostgREST. Returns an empty array on any
 * error (network, missing config, RLS) so callers can fall back to mock
 * data gracefully.
 */
export async function supabaseSelect<T = unknown>(
  table: string,
  order = 'created_at',
  descending = true,
): Promise<T[]> {
  const url = getUrl();
  const key = getAnonKey();
  if (!url || !key) return [];

  const orderParam = `${order}.${descending ? 'desc' : 'asc'}`;
  const endpoint = `${url.replace(/\/$/, '')}/rest/v1/${table}?select=*&order=${encodeURIComponent(orderParam)}&limit=100`;

  try {
    const res = await fetch(endpoint, {
      headers: {
        apikey: key,
        Authorization: `Bearer ${key}`,
        'Content-Type': 'application/json',
      },
    });
    if (!res.ok) return [];
    const data = (await res.json()) as unknown;
    return Array.isArray(data) ? (data as T[]) : [];
  } catch {
    return [];
  }
}

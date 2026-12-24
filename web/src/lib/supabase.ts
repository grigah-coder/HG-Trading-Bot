/** Minimal read-only PostgREST client. The public key must be protected by RLS. */
function getUrl(): string | null {
  return process.env.NEXT_PUBLIC_SUPABASE_URL ?? null;
}

function getAnonKey(): string | null {
  return process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY ?? null;
}

export function isSupabaseConfigured(): boolean {
  return Boolean(getUrl() && getAnonKey());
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
  const orderParam = `${order}.${descending ? 'desc' : 'asc'}`;
  const endpoint = `${url.replace(/\/$/, '')}/rest/v1/${table}?select=*&order=${encodeURIComponent(orderParam)}&limit=100`;
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 8000);
  try {
    const res = await fetch(endpoint, {
      headers: { apikey: key, Authorization: `Bearer ${key}`, 'Content-Type': 'application/json' },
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

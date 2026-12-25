import assert from 'node:assert/strict';
import test from 'node:test';

import {
  getSupabaseSession,
  signInWithPassword,
  signOutSupabase,
  supabaseSelect,
} from '../src/lib/supabase';

const SESSION_KEY = 'hg-trading-supabase-session';

function installBrowserStorage() {
  const values = new Map<string, string>();
  const storage = {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => { values.set(key, value); },
    removeItem: (key: string) => { values.delete(key); },
    clear: () => values.clear(),
    key: (index: number) => Array.from(values.keys())[index] ?? null,
    get length() { return values.size; },
  };
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: { localStorage: storage },
  });
  return storage;
}

test('Supabase reads require a user session and send the user JWT', async () => {
  const oldUrl = process.env.NEXT_PUBLIC_SUPABASE_URL;
  const oldKey = process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY;
  const oldFetch = globalThis.fetch;
  const storage = installBrowserStorage();
  process.env.NEXT_PUBLIC_SUPABASE_URL = 'https://project.supabase.co';
  process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY = 'public-anon-key';
  const calls: Array<{ url: string; authorization: string }> = [];

  globalThis.fetch = (async (input, init) => {
    const url = String(input);
    const headers = (init?.headers ?? {}) as Record<string, string>;
    calls.push({ url, authorization: headers.Authorization ?? '' });
    if (url.includes('/auth/v1/token?grant_type=password')) {
      return new Response(JSON.stringify({
        access_token: 'user-access-token',
        refresh_token: 'refresh-token',
        expires_in: 3600,
        user: { id: '11111111-1111-4111-8111-111111111111', email: 'user@example.com' },
      }), { status: 200 });
    }
    if (url.includes('/auth/v1/logout')) return new Response(null, { status: 204 });
    return new Response(JSON.stringify([{ id: 1 }]), { status: 200 });
  }) as typeof fetch;

  try {
    assert.equal(await supabaseSelect('bot_state'), null);
    assert.equal(calls.length, 0);

    const session = await signInWithPassword('user@example.com', 'not-a-real-password');
    assert.equal(session.user.id, '11111111-1111-4111-8111-111111111111');
    assert.ok(storage.getItem(SESSION_KEY));

    const rows = await supabaseSelect<{ id: number }>('bot_state');
    assert.deepEqual(rows, [{ id: 1 }]);
    assert.equal(calls.at(-1)?.authorization, 'Bearer user-access-token');

    assert.equal((await getSupabaseSession())?.access_token, 'user-access-token');
    await signOutSupabase();
    assert.equal(storage.getItem(SESSION_KEY), null);
  } finally {
    globalThis.fetch = oldFetch;
    if (oldUrl === undefined) delete process.env.NEXT_PUBLIC_SUPABASE_URL;
    else process.env.NEXT_PUBLIC_SUPABASE_URL = oldUrl;
    if (oldKey === undefined) delete process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY;
    else process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY = oldKey;
    delete (globalThis as { window?: unknown }).window;
  }
});

import assert from 'node:assert/strict';
import test from 'node:test';

import {
  getSupabaseSession,
  isPasswordRecoveryRequest,
  onPasswordRecovery,
  requestPasswordReset,
  signInWithPassword,
  signUpWithPassword,
  updatePassword,
} from '../src/lib/supabase';

const SESSION_KEY = 'hg-trading-supabase-session';

function makeStorage() {
  const values = new Map<string, string>();
  return {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => { values.set(key, value); },
    removeItem: (key: string) => { values.delete(key); },
    clear: () => values.clear(),
    key: (index: number) => Array.from(values.keys())[index] ?? null,
    get length() { return values.size; },
  };
}

function installBrowser() {
  const local = makeStorage();
  const session = makeStorage();
  const location = {
    origin: 'https://app.example',
    href: 'https://app.example/',
    pathname: '/',
    search: '',
    hash: '',
  };
  const history = {
    replaceState: (_state: unknown, _title: string, url: string) => {
      const next = new URL(url, location.href);
      location.href = next.href;
      location.pathname = next.pathname;
      location.search = next.search;
      location.hash = next.hash;
    },
  };
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: { localStorage: local, sessionStorage: session, location, history },
  });
  return { local, session };
}

function jsonResponse(value: unknown, status = 200) {
  return new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } });
}

function disableBroadcastChannel() {
  const original = globalThis.BroadcastChannel;
  Object.defineProperty(globalThis, 'BroadcastChannel', { configurable: true, value: undefined });
  return () => {
    if (original === undefined) delete (globalThis as { BroadcastChannel?: unknown }).BroadcastChannel;
    else Object.defineProperty(globalThis, 'BroadcastChannel', { configurable: true, value: original });
  };
}

function sessionPayload() {
  return {
    access_token: 'user-access-token',
    refresh_token: 'refresh-token',
    expires_in: 3600,
    expires_at: Math.floor(Date.now() / 1000) + 3600,
    token_type: 'bearer',
    user: { id: '11111111-1111-4111-8111-111111111111', email: 'user@example.com' },
  };
}

test('supports sign-up, recovery, remembered sessions, and password updates', async () => {
  const oldUrl = process.env.NEXT_PUBLIC_SUPABASE_URL;
  const oldKey = process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY;
  const oldFetch = globalThis.fetch;
  const restoreBroadcastChannel = disableBroadcastChannel();
  const { local, session } = installBrowser();
  process.env.NEXT_PUBLIC_SUPABASE_URL = 'https://flows.supabase.co';
  process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY = 'public-flow-key';
  const calls: Array<{ url: string; method: string; headers: Record<string, string>; body: unknown }> = [];

  globalThis.fetch = (async (input, init) => {
    const url = String(input);
    const headers = Object.fromEntries(new Headers(init?.headers).entries());
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) as unknown : null;
    calls.push({ url, method: init?.method ?? 'GET', headers, body });
    if (url.includes('/auth/v1/signup')) {
      return jsonResponse({ user: { id: '11111111-1111-4111-8111-111111111111', email: 'user@example.com' }, session: null });
    }
    if (url.includes('/auth/v1/recover')) return jsonResponse({});
    if (url.includes('/auth/v1/token?grant_type=password')) return jsonResponse(sessionPayload());
    if (url.includes('/auth/v1/user')) return jsonResponse(sessionPayload().user);
    if (url.includes('/auth/v1/logout')) return new Response(null, { status: 204 });
    return jsonResponse({});
  }) as typeof fetch;

  try {
    const signUp = await signUpWithPassword('user@example.com', 'secret1');
    assert.equal(signUp.needsConfirmation, true);
    assert.equal(signUp.session, null);

    await requestPasswordReset('user@example.com');
    const recoveryCall = calls.find((call) => call.url.includes('/auth/v1/recover'));
    assert.ok(recoveryCall);
    assert.ok(decodeURIComponent(recoveryCall.url).includes('https://app.example/?recovery=1'));

    await signInWithPassword('user@example.com', 'secret1', false);
    assert.ok(session.getItem(SESSION_KEY));
    assert.equal(local.getItem(SESSION_KEY), null);

    await updatePassword('new-secret');
    const updateCall = calls.find((call) => call.url.includes('/auth/v1/user') && call.method === 'PUT');
    assert.ok(updateCall);
    assert.equal((updateCall.body as { password?: string }).password, 'new-secret');
    assert.equal(local.getItem(SESSION_KEY), null);
    assert.equal(session.getItem(SESSION_KEY), null);

    // A publishable key must be sent only through apikey on auth requests.
    process.env.NEXT_PUBLIC_SUPABASE_URL = 'https://publishable.supabase.co';
    process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY = 'sb_publishable_test';
    await requestPasswordReset('user@example.com');
    const publishableCall = calls.filter((call) => call.url.includes('/auth/v1/recover')).at(-1);
    assert.ok(publishableCall);
    assert.equal(publishableCall.headers.authorization, undefined);
    assert.equal(publishableCall.headers.apikey, 'sb_publishable_test');
  } finally {
    restoreBroadcastChannel();
    globalThis.fetch = oldFetch;
    if (oldUrl === undefined) delete process.env.NEXT_PUBLIC_SUPABASE_URL;
    else process.env.NEXT_PUBLIC_SUPABASE_URL = oldUrl;
    if (oldKey === undefined) delete process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY;
    else process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY = oldKey;
    delete (globalThis as { window?: unknown }).window;
  }
});

test('handles a recovery redirect and clears it after password update', async () => {
  const oldUrl = process.env.NEXT_PUBLIC_SUPABASE_URL;
  const oldKey = process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY;
  const oldFetch = globalThis.fetch;
  const restoreBroadcastChannel = disableBroadcastChannel();
  const { local, session } = installBrowser();
  const recoveryHash = '#access_token=recovery-access-token&refresh_token=recovery-refresh-token&expires_in=3600&token_type=bearer&type=recovery';
  Object.assign(window.location, {
    href: `https://app.example/?recovery=1${recoveryHash}`,
    search: '?recovery=1',
    hash: recoveryHash,
  });
  process.env.NEXT_PUBLIC_SUPABASE_URL = 'https://recovery.supabase.co';
  process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY = 'public-recovery-key';
  Object.defineProperty(globalThis, 'document', { configurable: true, value: {} });
  globalThis.fetch = (async (input, init) => {
    const url = String(input);
    if (url.includes('/auth/v1/user')) return jsonResponse(sessionPayload().user);
    if (url.includes('/auth/v1/logout')) return new Response(null, { status: 204 });
    return jsonResponse({});
  }) as typeof fetch;
  let unsubscribe: () => void = () => undefined;

  try {
    let recoveryEvents = 0;
    unsubscribe = onPasswordRecovery(() => { recoveryEvents += 1; });
    assert.equal(isPasswordRecoveryRequest(), true);
    const value = await getSupabaseSession();
    assert.equal(value?.access_token, 'recovery-access-token');
    await new Promise((resolve) => setTimeout(resolve, 20));
    assert.ok(recoveryEvents > 0);

    await updatePassword('recovery-new-password');
    assert.equal(isPasswordRecoveryRequest(), false);
    assert.equal(local.getItem(SESSION_KEY), null);
    assert.equal(session.getItem(SESSION_KEY), null);
  } finally {
    unsubscribe();
    restoreBroadcastChannel();
    globalThis.fetch = oldFetch;
    if (oldUrl === undefined) delete process.env.NEXT_PUBLIC_SUPABASE_URL;
    else process.env.NEXT_PUBLIC_SUPABASE_URL = oldUrl;
    if (oldKey === undefined) delete process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY;
    else process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY = oldKey;
    delete (globalThis as { window?: unknown }).window;
    delete (globalThis as { document?: unknown }).document;
  }
});

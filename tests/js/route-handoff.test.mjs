// Run with: node --test tests/js/
//
// The kiosk map's phone handoff (resources/js/route-handoff.mjs). The defect
// it fixes: a token read once at boot went stale, the CSRF refusal came back
// as a redirect to HTML, and every failure said "Phone link unavailable".
import test from 'node:test';
import assert from 'node:assert/strict';

import {
    requestRouteSession,
    describe as describeResult,
    messageFor,
    usableQrUrl,
} from '../../resources/js/route-handoff.mjs';

const ORIGIN = 'https://presspoint-gears.me';
const GOOD_URL = `${ORIGIN}/m/route/deadbeefcafe0123`;

function jsonResponse(status, body) {
    return {
        status,
        ok: status >= 200 && status < 300,
        type: 'basic',
        json: async () => body,
    };
}

function htmlResponse(status = 200) {
    return {
        status,
        ok: status >= 200 && status < 300,
        type: 'basic',
        json: async () => { throw new SyntaxError('Unexpected token <'); },
    };
}

function harness(responses, { refresh } = {}) {
    let token = 'stale';
    const calls = [];
    const refreshes = [];
    const deps = {
        origin: ORIGIN,
        destinationId: 17,
        getToken: () => token,
        refreshToken: refresh || (async () => { refreshes.push(token); token = `fresh-${refreshes.length}`; }),
        fetchImpl: async (url, init) => {
            calls.push({ url, init });
            const next = responses.shift();
            if (next instanceof Error) throw next;
            return next;
        },
        refreshTimeoutMs: 20,
    };
    return { deps, calls, refreshes };
}

test('the token is refreshed before the POST, and the POST carries it', async () => {
    const { deps, calls } = harness([jsonResponse(200, { qr_url: GOOD_URL })]);
    const result = await requestRouteSession(deps);
    assert.equal(result.ok, true);
    assert.equal(result.qrUrl, GOOD_URL);
    assert.equal(calls.length, 1);
    const { init } = calls[0];
    assert.equal(init.method, 'POST');
    assert.equal(init.credentials, 'same-origin');
    assert.equal(init.redirect, 'manual');
    assert.equal(init.headers['X-CSRF-TOKEN'], 'fresh-1', 'posted the refreshed token, not the boot one');
    assert.equal(init.headers.Accept, 'application/json');
    assert.deepEqual(JSON.parse(init.body), { destination_id: 17 });
});

test('a hung refresh falls back to the held token instead of blocking the kiosk', async () => {
    const { deps, calls } = harness([jsonResponse(200, { qr_url: GOOD_URL })], {
        refresh: () => new Promise(() => {}),
    });
    const result = await requestRouteSession(deps);
    assert.equal(result.ok, true);
    assert.equal(calls[0].init.headers['X-CSRF-TOKEN'], 'stale');
});

test('a 419 CSRF refusal refreshes and retries exactly once, then succeeds', async () => {
    const { deps, calls } = harness([
        jsonResponse(419, { ok: false, error: 'csrf' }),
        jsonResponse(200, { qr_url: GOOD_URL }),
    ]);
    const result = await requestRouteSession(deps);
    assert.equal(result.ok, true);
    assert.equal(result.retried, true);
    assert.equal(calls.length, 2);
    assert.equal(calls[1].init.headers['X-CSRF-TOKEN'], 'fresh-2');
});

test('the old redirect-to-HTML refusal is recognised as CSRF too', async () => {
    const redirect = { status: 0, ok: false, type: 'opaqueredirect', json: async () => { throw new Error(); } };
    const { deps, calls } = harness([redirect, redirect]);
    const result = await requestRouteSession(deps);
    assert.equal(result.ok, false);
    assert.equal(result.kind, 'csrf');
    assert.equal(result.retried, true);
    assert.equal(calls.length, 2, 'one retry, never a loop');
});

test('each failure has its own kind', async () => {
    const cases = [
        [[jsonResponse(429, {})], 'throttled', 429],
        [[jsonResponse(400, { error: 'Unknown destination.' })], 'http', 400],
        [[jsonResponse(500, {})], 'http', 500],
        [[htmlResponse(200)], 'bad-response', 200],
        [[jsonResponse(200, {})], 'no-url', 200],
        [[jsonResponse(200, { qr_url: 'javascript:alert(1)' })], 'no-url', 200],
        [[new TypeError('Failed to fetch')], 'network', undefined],
    ];
    for (const [responses, kind, status] of cases) {
        const { deps } = harness(responses);
        const result = await requestRouteSession(deps);
        assert.equal(result.ok, false, kind);
        assert.equal(result.kind, kind);
        assert.equal(result.status, status, kind);
    }
});

test('a throwing refresh never rejects the handoff', async () => {
    const { deps } = harness([jsonResponse(200, { qr_url: GOOD_URL })], {
        refresh: () => { throw new Error('offline'); },
    });
    const result = await requestRouteSession(deps);
    assert.equal(result.ok, true);
});

test('diagnostics never carry the route URL or token', () => {
    const line = describeResult({ ok: false, kind: 'csrf', status: 419, retried: true, qrUrl: GOOD_URL });
    assert.equal(line, 'csrf (HTTP 419), after one token refresh');
    assert.ok(!line.includes('deadbeef'));
});

test('QR drawing failures are not reported as "phone link unavailable"', () => {
    assert.match(messageFor('qr-error'), /QR code couldn't be drawn/);
    assert.match(messageFor('qr-missing'), /QR code couldn't be drawn/);
    assert.match(messageFor('network'), /Phone link unavailable/);
    assert.match(messageFor('throttled'), /try Show Route again/);
    assert.match(messageFor('something-new'), /Phone link unavailable/);
});

test('only https, or http on this same origin, is drawn as a QR', () => {
    assert.equal(usableQrUrl(GOOD_URL, ORIGIN), true);
    assert.equal(usableQrUrl('http://192.168.1.5:8000/m/route/x', 'http://192.168.1.5:8000'), true);
    assert.equal(usableQrUrl('http://evil.example/m/route/x', ORIGIN), false);
    assert.equal(usableQrUrl('/m/route/x', ORIGIN), false);
    assert.equal(usableQrUrl('', ORIGIN), false);
    assert.equal(usableQrUrl(null, ORIGIN), false);
});

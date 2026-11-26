/*
 * The kiosk map's phone handoff: mint a route session and say exactly why
 * it failed when it does.
 *
 * DOM-free so node can test it (tests/js/route-handoff.test.mjs); kiosk-map.js
 * passes in fetch and the token accessors.
 *
 * Why it exists: onShowRoute() used to be one fetch().then(json).catch(), so
 * every failure -- a stale CSRF token, a throttle page, a 400, a missing
 * qr_url, a QR library error -- surfaced as the same "Phone link
 * unavailable". The common one was the token. kiosk-map.js read /kiosk/csrf
 * once at boot and held it on the belief that it "does not rotate", but
 * InvalidCSRFTokenHandler clears SESSID on any CSRF failure on the origin,
 * and a long-lived kiosk page went on posting the dead token. Each refusal
 * cleared the cookies again, so it failed on every tap until a reload.
 *
 * So:
 *   - refresh the token right before the POST (with a short cap, falling
 *     back to the held one), and after a CSRF refusal, retry exactly once;
 *   - read response.ok before trusting the body;
 *   - keep the qr_url (it carries the route token) out of every log line.
 */

export const REFRESH_TIMEOUT_MS = 1500;

export const MESSAGES = {
    csrf: 'Phone link unavailable — follow the route on screen',
    throttled: 'Busy right now — try Show Route again in a minute',
    http: 'Phone link unavailable — follow the route on screen',
    'bad-response': 'Phone link unavailable — follow the route on screen',
    'no-url': 'Phone link unavailable — follow the route on screen',
    network: 'Phone link unavailable — follow the route on screen',
    // The server did hand back a link; only drawing it failed.
    'qr-missing': "QR code couldn't be drawn — follow the route on screen",
    'qr-error': "QR code couldn't be drawn — follow the route on screen",
};

export function messageFor(kind) {
    return MESSAGES[kind] || MESSAGES.network;
}

/** A console-safe line: the failure kind and HTTP status, never a URL or token. */
export function describe(result) {
    if (!result || result.ok) return 'ok';
    const status = typeof result.status === 'number' ? ` (HTTP ${result.status})` : '';
    const retried = result.retried ? ', after one token refresh' : '';
    return `${result.kind}${status}${retried}`;
}

/** Only an absolute https URL, or http on this same origin (a LAN test box). */
export function usableQrUrl(value, origin) {
    if (typeof value !== 'string' || !value) return false;
    let url;
    try {
        url = new URL(value);
    } catch (_) {
        return false;
    }
    if (url.protocol === 'https:') return true;
    return url.protocol === 'http:' && Boolean(origin) && url.origin === origin;
}

function withTimeout(promise, ms, setTimer) {
    return new Promise((resolve) => {
        let settled = false;
        const done = () => {
            if (!settled) {
                settled = true;
                resolve();
            }
        };
        setTimer(done, ms);
        Promise.resolve(promise).then(done, done);
    });
}

async function postOnce(fetchImpl, token, destinationId) {
    let response;
    try {
        response = await fetchImpl('/api/route-sessions', {
            method: 'POST',
            credentials: 'same-origin',
            // An older server answers a CSRF refusal with a 302 to an HTML page.
            // 'manual' makes that an opaqueredirect we can name, instead of a
            // 200 HTML body that only fails later, at the JSON parse.
            redirect: 'manual',
            cache: 'no-store',
            headers: {
                'Content-Type': 'application/json',
                Accept: 'application/json',
                'X-CSRF-TOKEN': token || '',
            },
            body: JSON.stringify({ destination_id: destinationId }),
        });
    } catch (_) {
        return { ok: false, kind: 'network' };
    }

    if (response.type === 'opaqueredirect' || response.status === 419) {
        return { ok: false, kind: 'csrf', status: response.status || undefined };
    }
    if (response.status === 429) {
        return { ok: false, kind: 'throttled', status: 429 };
    }
    if (!response.ok) {
        return { ok: false, kind: 'http', status: response.status };
    }

    let body;
    try {
        body = await response.json();
    } catch (_) {
        return { ok: false, kind: 'bad-response', status: response.status };
    }
    return { ok: true, body, status: response.status };
}

/**
 * Resolve {ok: true, qrUrl} or {ok: false, kind, status?, retried?}. Never rejects.
 *
 * deps: fetchImpl, getToken() -> string, refreshToken() -> Promise,
 *       destinationId, origin, setTimeout (optional), refreshTimeoutMs (optional).
 */
export async function requestRouteSession(deps) {
    const setTimer = deps.setTimeout || setTimeout;
    const cap = deps.refreshTimeoutMs || REFRESH_TIMEOUT_MS;
    const refresh = () => withTimeout(
        Promise.resolve().then(() => deps.refreshToken()).catch(() => {}),
        cap,
        setTimer,
    );

    await refresh();
    let result = await postOnce(deps.fetchImpl, deps.getToken(), deps.destinationId);
    let retried = false;

    if (!result.ok && result.kind === 'csrf') {
        // The refusal cleared both cookies; the next GET /kiosk/csrf mints a
        // fresh matching pair. One retry, never a loop.
        retried = true;
        await refresh();
        result = await postOnce(deps.fetchImpl, deps.getToken(), deps.destinationId);
    }

    if (!result.ok) return { ...result, retried };

    const qrUrl = result.body && result.body.qr_url;
    if (!usableQrUrl(qrUrl, deps.origin)) {
        return { ok: false, kind: 'no-url', status: result.status, retried };
    }
    return { ok: true, qrUrl, retried };
}

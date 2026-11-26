// Run with: node --test tests/js/
//
// The bundled QR renderer (resources/js/kiosk-qr.mjs) that replaced the
// cdnjs qrcodejs script on the campus map and the archives page.
import test from 'node:test';
import assert from 'node:assert/strict';

import { renderQr } from '../../resources/js/kiosk-qr.mjs';

function fakeDoc() {
    return {
        createElement: (tag) => ({ tag, attrs: {}, setAttribute(k, v) { this.attrs[k] = v; } }),
    };
}

function fakeMount() {
    return {
        innerHTML: '<img old>',
        children: [],
        appendChild(child) { this.children.push(child); this.innerHTML = '<canvas>'; },
    };
}

test('draws into a fresh canvas with the kiosk settings', async () => {
    const mount = fakeMount();
    const seen = [];
    const lib = { toCanvas: async (canvas, text, opts) => { seen.push({ canvas, text, opts }); } };
    const result = await renderQr(mount, 'https://presspoint-gears.me/m/route/x', { size: 200, lib, doc: fakeDoc() });
    assert.deepEqual(result, { ok: true });
    assert.equal(mount.children.length, 1, 'old code cleared, one canvas added');
    assert.equal(seen[0].canvas.tag, 'canvas');
    assert.equal(seen[0].opts.width, 200);
    assert.equal(seen[0].opts.errorCorrectionLevel, 'M');
});

test('a library that throws is a qr-error and leaves nothing half-drawn', async () => {
    const mount = fakeMount();
    const lib = { toCanvas: async () => { throw new Error('code length overflow'); } };
    const result = await renderQr(mount, 'x', { lib, doc: fakeDoc() });
    assert.deepEqual(result, { ok: false, kind: 'qr-error' });
    assert.equal(mount.innerHTML, '');
});

test('a missing library is qr-missing, not a thrown ReferenceError', async () => {
    const result = await renderQr(fakeMount(), 'x', { lib: null, doc: fakeDoc() });
    assert.deepEqual(result, { ok: false, kind: 'qr-missing' });
});

test('the real bundled library renders a canvas', async () => {
    // qrcode's toCanvas only needs getContext/width/height/style on the canvas.
    const calls = [];
    const canvas = {
        style: {},
        setAttribute() {},
        getContext: () => ({
            createImageData: (w, h) => ({ data: new Uint8ClampedArray(w * h * 4) }),
            putImageData: (img) => calls.push(img),
            clearRect() {},
        }),
    };
    const doc = { createElement: () => canvas };
    const mount = { innerHTML: '', appendChild() {} };
    const result = await renderQr(mount, 'https://presspoint-gears.me/m/route/abc', { size: 120, doc });
    assert.deepEqual(result, { ok: true });
    assert.equal(calls.length, 1, 'pixels were drawn');
    assert.equal(canvas.width, 120);
});

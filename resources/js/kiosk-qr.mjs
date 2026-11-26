/*
 * Draw a QR code on the kiosk from the bundled `qrcode` package.
 *
 * This replaces the qrcodejs build both kiosk pages loaded from cdnjs. That
 * was a third-party request on a terminal that is meant to keep working
 * offline from its service-worker cache, and its failure looked identical to
 * a server failure ("Phone link unavailable"). Bundled, the library ships
 * inside kiosk-map.js / kiosk-archives.js and is cached with them.
 *
 * DOM access is limited to creating one <canvas>, and the library is
 * injectable, so tests/js/kiosk-qr.test.mjs runs it in node.
 */
import QRCodeLib from 'qrcode';

/**
 * Clear `mount` and draw `text` into a fresh canvas inside it.
 * Resolves {ok: true} or {ok: false, kind: 'qr-missing' | 'qr-error'}; never rejects.
 */
export async function renderQr(mount, text, { size = 220, lib = QRCodeLib, doc } = {}) {
    if (!mount) return { ok: false, kind: 'qr-error' };
    if (!lib || typeof lib.toCanvas !== 'function') return { ok: false, kind: 'qr-missing' };

    const documentRef = doc || mount.ownerDocument || globalThis.document;
    try {
        mount.innerHTML = ''; // never stack two codes
        const canvas = documentRef.createElement('canvas');
        canvas.setAttribute('role', 'img');
        canvas.setAttribute('aria-label', 'QR code to open this on your phone');
        mount.appendChild(canvas);
        await lib.toCanvas(canvas, text, {
            width: size,
            margin: 1,
            // M tolerates the kiosk's glass glare and a phone held at an angle
            // without inflating the module count the way H would. Same level
            // the qrcodejs build used.
            errorCorrectionLevel: 'M',
        });
        return { ok: true };
    } catch (_) {
        mount.innerHTML = '';
        return { ok: false, kind: 'qr-error' };
    }
}

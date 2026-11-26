// Run with: node --test tests/js/
//
// The socket half of the CMS live updates (resources/js/dashboard-realtime.js).
//
// Rules this pins down, each one easy to get backwards:
//
//   * An event FORCES a refresh of the sections it names. The stamp is
//     count:max(updated_at) at one-second resolution, and an event arrives
//     within that second, so "compare stamps" would miss the second of two
//     quick edits forever.
//   * A busy panel (typing, an open dialog) is DEFERRED, never dropped and
//     never swapped. It refreshes once it goes idle.
//   * The first 'connected' is boot. Only a reconnect after a drop runs the
//     catch-up poll: broadcasts sent while the socket was down are lost.
//   * Notice sections show a banner and are never re-rendered.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const SOURCE = readFileSync(join(here, '../../resources/js/dashboard-realtime.js'), 'utf8');

function boot({ sections = ['events', 'review'], notices = ['about-lspu'] } = {}) {
  const window = {};
  new Function('window', SOURCE)(window);

  const timers = new Map();
  let nextId = 1;
  const busy = new Set();
  const calls = { refresh: [], notice: [], poll: 0, interval: [] };

  const rt = window.__dashboardRealtimeCreate({
    hasSection: (s) => sections.includes(s),
    hasNotice: (s) => notices.includes(s),
    isBusy: (s) => busy.has(s),
    refresh: (s, opts) => { calls.refresh.push([s, opts && opts.force]); return Promise.resolve(true); },
    showNotice: (s) => calls.notice.push(s),
    poll: () => { calls.poll += 1; return Promise.resolve(); },
    setPollInterval: (ms) => calls.interval.push(ms),
    setTimeout: (fn, ms) => { const id = nextId++; timers.set(id, { fn, ms }); return id; },
    clearTimeout: (id) => { timers.delete(id); },
  });

  function flush() {
    // Run every due timer, including ones scheduled while running.
    for (let guard = 0; guard < 20 && timers.size; guard += 1) {
      const due = [...timers.entries()];
      timers.clear();
      due.forEach(([, t]) => t.fn());
    }
  }

  return { rt, calls, busy, flush, timers, constants: window.__dashboardRealtimeConstants };
}

test('an event force-refreshes each named section on the page, once, after the debounce', () => {
  const { rt, calls, flush } = boot();
  rt.onEvent({ sections: ['events', 'review'] });
  rt.onEvent({ sections: ['events'] });
  assert.deepEqual(calls.refresh, [], 'nothing before the debounce');
  flush();
  assert.deepEqual(calls.refresh.sort(), [['events', true], ['review', true]]);
});

test('sections this page does not show are ignored', () => {
  const { rt, calls, flush } = boot({ sections: ['events'] });
  rt.onEvent({ sections: ['sa-accounts', 'videos'] });
  flush();
  assert.deepEqual(calls.refresh, []);
});

test('malformed payloads do nothing', () => {
  const { rt, calls, flush } = boot();
  [null, 'events', {}, { sections: 'events' }, { sections: [1, null, {}] }].forEach((p) => rt.onEvent(p));
  flush();
  assert.deepEqual(calls.refresh, []);
  assert.equal(calls.poll, 0);
});

test('a busy panel is deferred, not dropped, and refreshes when idle', () => {
  const { rt, calls, busy, flush } = boot();
  busy.add('events');
  rt.onEvent({ sections: ['events'] });
  flush.call(null); // debounce fires; recheck timer keeps finding it busy...
  assert.deepEqual(calls.refresh, []);
  assert.deepEqual(rt.pending(), ['events']);

  busy.delete('events');
  rt.idle();
  assert.deepEqual(calls.refresh, [['events', true]]);
  assert.deepEqual(rt.pending(), []);
});

test('a deferred refresh is retried on the recheck timer without any user signal', () => {
  const { rt, calls, busy, timers, constants } = boot();
  busy.add('review');
  rt.onEvent({ sections: ['review'] });
  // debounce
  [...timers.values()].forEach((t) => t.fn());
  const recheck = [...timers.values()].find((t) => t.ms === constants.RECHECK_MS);
  assert.ok(recheck, 'a recheck is scheduled');
  busy.delete('review');
  recheck.fn();
  assert.deepEqual(calls.refresh, [['review', true]]);
});

test('the poll can hand over a stale-but-busy section to the same deferral', () => {
  const { rt, calls, busy } = boot();
  busy.add('events');
  rt.defer('events');
  assert.deepEqual(rt.pending(), ['events']);
  busy.delete('events');
  rt.idle();
  assert.deepEqual(calls.refresh, [['events', true]]);
});

test('a notice section shows its banner and is never refreshed', () => {
  const { rt, calls, flush } = boot();
  rt.onEvent({ sections: ['about-lspu'] });
  flush();
  assert.deepEqual(calls.notice, ['about-lspu']);
  assert.deepEqual(calls.refresh, []);
});

test('a notifications event re-polls for the bell count', () => {
  const { rt, calls, flush } = boot();
  rt.onEvent({ sections: ['notifications'] });
  rt.onEvent({ sections: ['notifications'] });
  flush();
  assert.equal(calls.poll, 1, 'debounced into one poll');
});

test('first connect is boot: slower poll, no catch-up', () => {
  const { rt, calls, constants } = boot();
  rt.onConnectionState('connecting');
  rt.onConnectionState('connected');
  assert.equal(calls.poll, 0);
  assert.equal(calls.interval.at(-1), constants.CONNECTED_POLL_MS);
  assert.equal(rt.status(), 'connected');
});

test('a reconnect after a drop catches up at once and the poll speeds up while down', () => {
  const { rt, calls, constants } = boot();
  rt.onConnectionState('connected');
  rt.onConnectionState('unavailable');
  assert.equal(calls.interval.at(-1), constants.FALLBACK_POLL_MS);
  assert.equal(rt.status(), 'polling');
  rt.onConnectionState('connecting');
  rt.onConnectionState('connected');
  assert.equal(calls.poll, 1, 'one catch-up poll');
  assert.equal(calls.interval.at(-1), constants.CONNECTED_POLL_MS);
});

test('the fallback poll is no slower than the old 20s one', () => {
  const { constants } = boot();
  assert.ok(constants.FALLBACK_POLL_MS <= 20000);
  assert.ok(constants.CONNECTED_POLL_MS > constants.FALLBACK_POLL_MS);
});

test('a throwing dependency never escapes into Pusher\'s event loop', () => {
  const window = {};
  new Function('window', SOURCE)(window);
  const timers = [];
  const rt = window.__dashboardRealtimeCreate({
    hasSection: () => true,
    hasNotice: () => false,
    isBusy: () => { throw new Error('boom'); },
    refresh: () => { throw new Error('boom'); },
    showNotice: () => {},
    poll: () => { throw new Error('boom'); },
    setPollInterval: () => { throw new Error('boom'); },
    setTimeout: (fn) => { timers.push(fn); return timers.length; },
    clearTimeout: () => {},
  });
  assert.doesNotThrow(() => {
    rt.onEvent({ sections: ['events', 'notifications'] });
    timers.splice(0).forEach((fn) => fn());
    rt.onConnectionState('connected');
    rt.onConnectionState('failed');
    rt.onConnectionState('connected');
    rt.idle();
  });
});

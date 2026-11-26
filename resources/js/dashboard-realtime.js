/*
 * Live CMS updates: what to do with a socket event or a connection change.
 *
 * dashboard-live.js owns the DOM (the panels, the poll, the fragment fetch)
 * and the Pusher connection. This file decides what each event means and
 * touches neither, which is why it is a factory taking its effects as
 * arguments and why it has a node test (tests/js/dashboard-realtime.test.mjs).
 * Same split as kiosk-live.js and welcome-screen.js.
 *
 * The event is a signal, never content: {sections: [...]} from
 * app/services/DashboardBroadcast.py. The rows always come from the same
 * authenticated fragment route the poll uses.
 *
 * Four rules:
 *
 *   1. An event FORCES a refresh of the sections it names; it does not
 *      compare stamps. A stamp is count:max(updated_at) at one-second
 *      resolution, and the event arrives within that second. Comparing would
 *      miss the second of two quick edits, and would go on missing it until
 *      something else moved the stamp.
 *   2. A busy panel (someone typing, an open dialog) is deferred, never
 *      swapped and never dropped. It refreshes when the panel goes idle:
 *      on focusout, on a dialog closing, or on a cheap local recheck that makes
 *      no network call.
 *   3. Notice sections (interactive editors) show an "updated elsewhere"
 *      banner and are never re-rendered.
 *   4. The socket is the fast path, not the only one. The stamp poll keeps
 *      running: slowly while the socket is up, at the old 20s while it is
 *      down. A reconnect after a drop polls at once, because Pusher does not
 *      replay what was sent while a socket was away.
 */
(function () {
  'use strict';

  var DEBOUNCE_MS = 300;
  var RECHECK_MS = 3000;
  var CONNECTED_POLL_MS = 60000;
  var FALLBACK_POLL_MS = 20000;

  function create(deps) {
    var setTimer = deps.setTimeout || window.setTimeout.bind(window);
    var clearTimer = deps.clearTimeout || window.clearTimeout.bind(window);

    var queued = {};     // section -> true, awaiting the debounce
    var pending = {};    // section -> true, waiting for its panel to go idle
    var wantPoll = false;
    var debounce;
    var recheck;
    var everConnected = false;
    var dropped = false;
    var connected = false;

    function safe(fn) {
      // Called from Pusher's event loop and from timers. A throw here would
      // surface as an uncaught error and could stop later events binding.
      try { return fn(); } catch (_) { return undefined; }
    }

    function tryRefresh(section) {
      if (safe(function () { return deps.isBusy(section); }) !== false) {
        pending[section] = true;
        scheduleRecheck();
        return;
      }
      delete pending[section];
      safe(function () { return deps.refresh(section, { force: true }); });
    }

    function scheduleRecheck() {
      if (recheck !== undefined) return;
      recheck = setTimer(function () {
        recheck = undefined;
        idle();
      }, RECHECK_MS);
    }

    function apply() {
      debounce = undefined;
      var sections = Object.keys(queued);
      queued = {};
      if (wantPoll) {
        wantPoll = false;
        safe(function () { return deps.poll(); });
      }
      sections.forEach(tryRefresh);
    }

    function onEvent(payload) {
      if (!payload || typeof payload !== 'object' || !Array.isArray(payload.sections)) return;
      var any = false;
      payload.sections.forEach(function (section) {
        if (typeof section !== 'string' || !section) return;
        if (section === 'notifications') {
          // The bell's count rides on the stamps poll; one poll answers it.
          wantPoll = true;
          any = true;
          return;
        }
        if (safe(function () { return deps.hasNotice(section); })) {
          safe(function () { deps.showNotice(section); });
          return;
        }
        if (safe(function () { return deps.hasSection(section); })) {
          queued[section] = true;
          any = true;
        }
      });
      if (!any) return;
      if (debounce !== undefined) clearTimer(debounce);
      debounce = setTimer(apply, DEBOUNCE_MS);
    }

    /** A section the poll found stale but busy: hand it to the same deferral. */
    function defer(section) {
      pending[section] = true;
      scheduleRecheck();
    }

    /** Retry every deferred section whose panel is now idle. */
    function idle() {
      Object.keys(pending).forEach(tryRefresh);
    }

    function onConnectionState(state) {
      if (state === 'connected') {
        connected = true;
        safe(function () { deps.setPollInterval(CONNECTED_POLL_MS); });
        if (!everConnected) {
          everConnected = true;
          return;
        }
        if (dropped) {
          dropped = false;
          safe(function () { return deps.poll(); });
        }
        return;
      }
      if (connected || everConnected) dropped = true;
      connected = false;
      safe(function () { deps.setPollInterval(FALLBACK_POLL_MS); });
    }

    return {
      onEvent: onEvent,
      onConnectionState: onConnectionState,
      defer: defer,
      idle: idle,
      pending: function () { return Object.keys(pending); },
      status: function () { return connected ? 'connected' : 'polling'; },
    };
  }

  window.__dashboardRealtimeCreate = create;
  window.__dashboardRealtimeConstants = {
    DEBOUNCE_MS: DEBOUNCE_MS,
    RECHECK_MS: RECHECK_MS,
    CONNECTED_POLL_MS: CONNECTED_POLL_MS,
    FALLBACK_POLL_MS: FALLBACK_POLL_MS,
  };
})();

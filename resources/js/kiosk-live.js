/*
 * Live editor -> kiosk updates: the idle gate.
 *
 * welcome-screen.js receives {section, stamp} events on the public
 * "kiosk-content" Pusher channel (app/services/KioskBroadcast.py) and hands
 * them here. This file decides what to do with one; it touches no DOM, which
 * is why it is a factory taking its effects as arguments and why it has a
 * node test (tests/js/kiosk-live.test.mjs) and welcome-screen.js does the
 * wiring.
 *
 * The event is a signal, never content. Two rules follow:
 *
 *   1. Evict immediately, always. sw-kiosk.js serves the section documents and
 *      their media stale-while-revalidate, so a frame reload on its own would
 *      re-serve the stale entry and look like nothing happened. Eviction is
 *      invisible, so nothing is gained by deferring it, and it guarantees the
 *      visitor's next tap on that section is fresh even if no reload follows.
 *
 *   2. Reload conditionally. Unattended (attract screen showing): reload now.
 *      A visitor mid-read: remember the section as dirty and flush when the
 *      attract screen next appears, which is at most KIOSK_IDLE_TIMEOUT after
 *      their last touch. Latest News and the Org Board (LIVE_IN_USE) do not wait
 *      that long: they reload once QUIET_MS pass without a touch. The others
 *      hold a place worth keeping (a page, the hymn, a panorama), so they wait.
 *
 * Two frames exist and the attract one is the visible one. ATTRACT_SRC is the
 * news embed, so a latest-news event while the NEWSLETTER attract is showing
 * must also re-src that iframe -- that is what a passer-by is looking at. An
 * idle VIDEO is interrupted only by an event carrying `reveal` (a post was
 * published); draft saves and submissions refresh the content frame behind it.
 *
 * The stamp is a server millisecond timestamp. An event not newer than the
 * last applied for its section is ignored. Bursts (a multi-step save emits
 * several events in a row, each with a distinct stamp) are collapsed by a
 * short per-section debounce on the reload -- not on the eviction.
 */
(function () {
  'use strict';

  var SECTIONS = ['latest-news', 'about-lspu', 'gears-archive', 'org-chart', 'virtual-tour'];
  var LIVE_IN_USE = ['latest-news', 'org-chart'];
  var QUIET_MS = 5000;
  var DEBOUNCE_MS = 750;
  var CATCHUP_COOLDOWN_MS = 60000;

  function create(deps) {
    var setTimer = deps.setTimeout || window.setTimeout.bind(window);
    var clearTimer = deps.clearTimeout || window.clearTimeout.bind(window);
    var now = deps.now || Date.now;

    var lastStamp = {};   // section -> last stamp applied
    var pending = {};     // section -> debounce timer id
    var dirty = {};       // section -> true, awaiting the next attract
    var reveal = {};      // section -> true, a publish inside the debounce
    var quiet = {};       // section -> timer id, awaiting QUIET_MS untouched

    function safe(fn) {
      // A public terminal never shows plumbing failures. Every effect is
      // somebody else's code (the SW, the frame) and any of it can be absent.
      try { return fn(); } catch (_) { return undefined; }
    }

    function apply(section) {
      delete pending[section];
      var published = reveal[section];
      delete reveal[section];
      if (!safe(deps.isAttract)) {
        dirty[section] = true;
        if (LIVE_IN_USE.indexOf(section) !== -1) whenQuiet(section);
        return;
      }
      if (section === 'latest-news') {
        var mode = safe(deps.attractMode);
        if (mode === 'newsletter') safe(function () { deps.reloadAttract(); });
        else if (mode === 'video' && published && deps.previewNews) {
          safe(function () { deps.previewNews(); });
        }
      }
      safe(function () { deps.reloadContent(section); });
    }

    function whenQuiet(section) {
      if (!deps.quietMs) return;
      if (quiet[section] !== undefined) clearTimer(quiet[section]);
      delete quiet[section];
      // onAttract may have flushed it, or the attract screen owns it now.
      if (!dirty[section] || safe(deps.isAttract)) return;
      var still = safe(deps.quietMs);
      if (!(still >= QUIET_MS)) {
        quiet[section] = setTimer(function () { whenQuiet(section); }, QUIET_MS - (still || 0));
        return;
      }
      // False means it is not on screen: its next visit is fresh, so stop here
      // and leave it dirty for attract.
      if (safe(function () { return deps.reloadContent(section); })) delete dirty[section];
    }

    function onEvent(payload) {
      if (!payload || typeof payload !== 'object') return;
      var section = payload.section;
      var stamp = payload.stamp;
      if (SECTIONS.indexOf(section) === -1) return;
      if (typeof stamp !== 'number' || !isFinite(stamp)) return;
      if (lastStamp[section] !== undefined && stamp <= lastStamp[section]) return;
      lastStamp[section] = stamp;
      if (payload.reveal === true) reveal[section] = true;

      safe(function () { deps.evict(section); });

      if (pending[section] !== undefined) clearTimer(pending[section]);
      pending[section] = setTimer(function () { apply(section); }, DEBOUNCE_MS);
    }

    function onAttract(opts) {
      var contentJustNavigated = !!(opts && opts.contentJustNavigated);
      var sections = Object.keys(dirty);
      dirty = {};
      // showNewsletterAttract() re-srcs the attract iframe on every attract,
      // and a reset of the content frame is itself a fresh fetch; after the
      // eviction both come from the network. So only a content frame that
      // was NOT just reset needs an explicit reload here.
      if (contentJustNavigated) return;
      sections.forEach(function (section) {
        safe(function () { deps.reloadContent(section); });
      });
    }

    /*
     * Reconnect catch-up. A Pusher broadcast is fire-and-forget: one sent
     * while this socket was down is simply lost, and before this the terminal
     * kept the old issue on screen until a visitor happened to open that
     * section. So a socket that comes back assumes it missed everything and
     * treats every section as changed, through the same evict-now /
     * reload-when-idle path a real event takes.
     *
     * The very first 'connected' is the boot, not a recovery: the page has
     * just loaded fresh, so there is nothing to catch up on.
     *
     * Rate-limited because campus Wi-Fi can flap for seconds at a time and
     * each catch-up throws away every section's cached media. A drop
     * inside the cooldown may still have lost a broadcast, though, so it is
     * owed one trailing catch-up when the cooldown ends rather than dropped.
     */
    var everConnected = false;
    var dropped = false;
    var lastCatchUp = -Infinity;
    var trailing;

    function catchUp() {
      trailing = undefined;
      lastCatchUp = now();
      SECTIONS.forEach(function (section) {
        safe(function () { deps.evict(section); });
        if (pending[section] !== undefined) clearTimer(pending[section]);
        pending[section] = setTimer(function () { apply(section); }, DEBOUNCE_MS);
      });
      // The flash ticker rides the same socket and lost the same broadcasts.
      if (deps.onCatchUp) safe(function () { deps.onCatchUp(); });
    }

    function onConnectionState(state) {
      if (state !== 'connected') {
        if (everConnected) dropped = true;
        return false;
      }
      if (!everConnected) {
        everConnected = true;
        return false;
      }
      if (!dropped) return false;
      dropped = false;

      var wait = lastCatchUp + CATCHUP_COOLDOWN_MS - now();
      if (wait > 0) {
        if (trailing === undefined) trailing = setTimer(catchUp, CATCHUP_COOLDOWN_MS);
        return false;
      }
      catchUp();
      return true;
    }

    return {
      onEvent: onEvent,
      onAttract: onAttract,
      onConnectionState: onConnectionState,
      dirty: function () { return Object.keys(dirty); },
    };
  }

  window.__kioskLiveCreate = create;
})();

/**
 * Keeps dashboard lists current without reloading the page.
 *
 * A section refreshes by fetching server-rendered HTML from the same Jinja
 * partial the full page uses, so an injected row can never differ from one that
 * arrived with the initial render. Two triggers:
 *
 *   1. The editor's own create/update/delete calls refresh(section) directly.
 *   2. A poll compares per-section change stamps and refreshes only the
 *      sections that actually moved — so another editor's work shows up too,
 *      without refetching anything unchanged.
 *
 * Panels opt in with data-live-section="<name>"; the container replaced on
 * refresh is marked data-live-target.
 *
 * A third trigger rides on top: a private Pusher channel
 * (app/services/DashboardBroadcast.py) names the sections another user just
 * changed, and dashboard-realtime.js turns that into a refresh within about a
 * second. The poll stays as the catch-up for whatever a socket misses: 60s
 * while connected, 20s while not, and at once after a reconnect.
 *
 * Interactive editors (the org-board tree, About LSPU, tour mapping) are
 * marked data-live-notice="<name>" instead. They are never swapped, because a
 * swap would throw away a drag or a half-typed paragraph. They get an "updated
 * elsewhere" banner with a Reload button.
 */
(function () {
  'use strict';

  var root = document.querySelector('[data-dashboard-shell]');
  if (!root) {
    return;
  }

  var FRAGMENT_URL = '/gears/dashboard/fragment/';
  var STAMPS_URL = '/gears/dashboard/stamps';
  var POLL_INTERVAL_MS = 20000;
  var pollInterval = POLL_INTERVAL_MS;

  var stamps = {};
  var pollTimer = null;
  var inFlight = {};
  // section -> true: a refresh was asked for while one was already running. The
  // running fetch may predate the change that asked, so it runs once more after.
  var again = {};
  var realtime = null;

  function panelFor(section) {
    return root.querySelector('[data-live-section="' + section + '"]');
  }

  function noticeFor(section) {
    return root.querySelector('[data-live-notice="' + section + '"]');
  }

  function noticeSections() {
    return Array.prototype.map.call(
      root.querySelectorAll('[data-live-notice]'),
      function (panel) {
        return panel.getAttribute('data-live-notice');
      }
    );
  }

  function sections() {
    return Array.prototype.map.call(
      root.querySelectorAll('[data-live-section]'),
      function (panel) {
        return panel.getAttribute('data-live-section');
      }
    );
  }

  function getJson(url) {
    return fetch(url, {
      headers: { 'X-Requested-With': 'XMLHttpRequest', Accept: 'application/json' },
      credentials: 'same-origin'
    }).then(function (response) {
      return response.json().catch(function () {
        return null;
      }).then(function (payload) {
        if (!response.ok || !payload || !payload.ok) {
          throw new Error('Request failed');
        }
        return payload;
      });
    });
  }

  /**
   * True when the editor is mid-edit somewhere in this panel. A polled refresh
   * backs off rather than throwing away typing; the editor's own actions
   * refresh regardless.
   */
  function isBusy(panel) {
    var active = document.activeElement;
    if (active && panel.contains(active) && /^(INPUT|TEXTAREA|SELECT)$/.test(active.tagName)) {
      return true;
    }

    // Any open modal, not only one inside this panel. The review preview, the
    // event modals and confirm-modal.js's dialog all live outside the panel
    // whose rows they act on, and a swap underneath an open preview would
    // leave it acting on rows that are no longer on the page. Deferred, the
    // refresh lands when the dialog closes.
    if (document.querySelector('dialog[open]')) {
      return true;
    }

    var fields = panel.querySelectorAll('input, textarea, select');
    for (var i = 0; i < fields.length; i += 1) {
      var field = fields[i];
      if (field.type === 'file') {
        if (field.files && field.files.length) {
          return true;
        }
        continue;
      }
      if (field.type === 'checkbox' || field.type === 'radio') {
        if (field.checked !== field.defaultChecked) {
          return true;
        }
        continue;
      }
      if (field.tagName === 'SELECT') {
        // A <select> has no defaultValue, so compare against the option the
        // markup marked selected. Using field.defaultValue here would be
        // undefined and read as "changed" for every panel holding a select.
        var options = field.options || [];
        for (var j = 0; j < options.length; j += 1) {
          if (options[j].selected !== options[j].defaultSelected) {
            return true;
          }
        }
        continue;
      }
      if (field.value !== field.defaultValue) {
        return true;
      }
    }

    return false;
  }

  /** Re-run the wiring that only ran on page load, for freshly injected nodes. */
  function rewire(panel) {
    if (window.UploadMeter) {
      if (window.UploadMeter.wireDropzones) {
        window.UploadMeter.wireDropzones(panel);
      }
      if (window.UploadMeter.wireForms) {
        window.UploadMeter.wireForms(panel);
      }
    }

    if (window.GearsDashboard && window.GearsDashboard.syncEmptyStates) {
      window.GearsDashboard.syncEmptyStates();
    }

    panel.dispatchEvent(new CustomEvent('live:refreshed', {
      detail: { section: panel.getAttribute('data-live-section') },
      bubbles: true
    }));
  }

  function refresh(section) {
    var panel = panelFor(section);
    if (!panel) {
      return Promise.resolve(false);
    }
    if (inFlight[section]) {
      again[section] = true;
      return Promise.resolve(false);
    }

    inFlight[section] = true;
    panel.classList.add('is-live-refreshing');

    return getJson(FRAGMENT_URL + encodeURIComponent(section))
      .then(function (payload) {
        var target = panel.querySelector('[data-live-target]');
        if (target) {
          target.innerHTML = payload.html;
        }

        // Several cards in a panel can report the same count (the video panel
        // has one on the preview and one on the library), so update them all.
        Array.prototype.forEach.call(
          panel.querySelectorAll('[data-section-count]'),
          function (holder) {
            holder.setAttribute('data-section-count', String(payload.count));
          }
        );

        stamps[section] = payload.stamp;
        rewire(panel);
        return true;
      })
      .catch(function () {
        return false;
      })
      .finally(function () {
        inFlight[section] = false;
        panel.classList.remove('is-live-refreshing');
        if (again[section]) {
          delete again[section];
          if (isBusy(panel) && realtime) {
            realtime.defer(section);
          } else {
            refresh(section);
          }
        }
      });
  }

  // ===== "updated elsewhere" notices for the interactive editors =====

  function showNotice(section) {
    var host = noticeFor(section);
    if (!host || host.querySelector('[data-live-notice-banner]')) {
      return;
    }

    var banner = document.createElement('div');
    banner.className = 'live-notice';
    banner.setAttribute('role', 'status');
    banner.setAttribute('data-live-notice-banner', '');

    var text = document.createElement('span');
    text.className = 'live-notice__text';
    text.textContent = 'Someone else changed this since you opened it.';

    var button = document.createElement('button');
    button.type = 'button';
    button.className = 'ghost-button live-notice__reload';
    button.textContent = 'Reload';
    button.addEventListener('click', function () {
      if (isBusy(host) && !window.confirm('Reload and lose the changes you have not saved?')) {
        return;
      }
      // Back to this same tab on reload. ?page= is the dashboard's own deep
      // link (DashboardController.show), and the URL already carries the
      // tab-slot `u=`, so the reload keeps this tab's account.
      var page = host.closest('[data-page-panel]');
      var url = new URL(window.location.href);
      if (page) {
        url.searchParams.set('page', page.getAttribute('data-page-panel'));
      }
      window.location.assign(url.toString());
    });

    banner.appendChild(text);
    banner.appendChild(button);
    host.insertBefore(banner, host.firstChild);
  }

  function poll() {
    if (document.visibilityState !== 'visible') {
      return Promise.resolve();
    }

    return getJson(STAMPS_URL)
      .then(function (payload) {
        // The bell's unread count rides along on this poll rather than running
        // a timer of its own for one integer. The endpoint computes it as a
        // COUNT against the (user_id, read_at) index, so it is about as cheap
        // as one more stamp.
        if (window.GearsBell && typeof payload.unread_notifications !== 'undefined') {
          window.GearsBell.setCount(payload.unread_notifications);
        }

        var next = payload.stamps || {};

        noticeSections().forEach(function (section) {
          if (!(section in next)) {
            return;
          }
          if (section in stamps && stamps[section] !== next[section]) {
            showNotice(section);
          }
          stamps[section] = next[section];
        });

        sections().forEach(function (section) {
          if (!(section in next)) {
            return;
          }

          // First look just records where things stand.
          if (!(section in stamps)) {
            stamps[section] = next[section];
            return;
          }

          if (stamps[section] === next[section]) {
            return;
          }

          var panel = panelFor(section);
          if (!panel) {
            return;
          }
          if (isBusy(panel)) {
            // Deferred, not dropped: applied when the panel goes idle. Without
            // the socket there is no deferral, so it waits for the next tick.
            if (realtime) {
              realtime.defer(section);
            }
            return;
          }

          refresh(section);
        });
      })
      .catch(function () {
        // A failed poll is not worth surfacing; the next tick retries.
      });
  }

  // A shell page with no live section and no bell has nothing for the poll to
  // discover -- the super admin console is the case in point. Without this it
  // would still ask /gears/dashboard/stamps every 20s for an answer nobody
  // reads. Checked on each call rather than once at load: the bell and the
  // panels are server-rendered, but a future page could add one later.
  function hasLiveWork() {
    return sections().length > 0 ||
      noticeSections().length > 0 ||
      Boolean(document.querySelector('[data-bell]'));
  }

  function startPolling() {
    if (pollTimer || !hasLiveWork()) {
      return;
    }
    pollTimer = window.setInterval(poll, pollInterval);
  }

  function setPollInterval(ms) {
    if (ms === pollInterval) {
      return;
    }
    pollInterval = ms;
    if (pollTimer) {
      stopPolling();
      startPolling();
    }
  }

  function stopPolling() {
    if (!pollTimer) {
      return;
    }
    window.clearInterval(pollTimer);
    pollTimer = null;
  }

  // ===== triggers from the editor's own actions =====

  // Upload forms opt in with data-upload-reload="false" so upload-meter.js hands
  // us the JSON instead of reloading the page.
  root.addEventListener('upload:success', function (event) {
    var form = event.target.closest('[data-live-form]');
    if (!form) {
      return;
    }
    refresh(form.getAttribute('data-live-form'));
  });

  // Delete forms keep their real action and their data-confirm modal; we
  // intercept the submit that confirm-modal.js replays and post it as JSON.
  root.addEventListener('submit', function (event) {
    var form = event.target.closest('[data-live-delete]');
    if (!form) {
      return;
    }

    event.preventDefault();
    var section = form.getAttribute('data-live-delete');
    var tokenMeta = document.querySelector('meta[name="csrf-token"]');
    var token = tokenMeta ? tokenMeta.getAttribute('content') : '';

    var formData = new FormData(form);
    if (token && !formData.has('__token')) {
      formData.append('__token', token);
    }

    fetch(form.getAttribute('action'), {
      method: 'POST',
      headers: {
        'X-CSRF-TOKEN': token,
        'X-Requested-With': 'XMLHttpRequest',
        Accept: 'application/json'
      },
      body: formData,
      credentials: 'same-origin'
    })
      .then(function (response) {
        return response.json().catch(function () { return null; });
      })
      .then(function (payload) {
        if (!payload || !payload.ok) {
          var errors = (payload && payload.errors) || ['Could not delete that item.'];
          throw new Error(Array.isArray(errors) ? errors.join(' ') : String(errors));
        }
        notify('Deleted.');
        return refresh(section);
      })
      .catch(function (error) {
        notify(error.message || 'Could not delete that item.', true);
      });
  });

  function notify(message, isError) {
    if (window.GearsDashboard && window.GearsDashboard.notify) {
      window.GearsDashboard.notify(message, { error: Boolean(isError) });
    }
  }

  document.addEventListener('visibilitychange', function () {
    if (document.visibilityState === 'visible') {
      if (hasLiveWork()) {
        poll();
      }
      startPolling();
    } else {
      stopPolling();
    }
  });

  // ===== the socket =====

  var REALTIME = {
    key: (root.getAttribute('data-realtime-key') || '').trim(),
    cluster: (root.getAttribute('data-realtime-cluster') || 'mt1').trim(),
    host: (root.getAttribute('data-realtime-host') || '').trim(),
    port: (root.getAttribute('data-realtime-port') || '').trim(),
    authUrl: (root.getAttribute('data-realtime-auth-url') || '').trim(),
    channels: (root.getAttribute('data-realtime-channels') || '').split(/\s+/).filter(Boolean)
  };
  var PUSHER_SRC = 'https://js.pusher.com/8.2.0/pusher.min.js';
  var SELFTEST_EVENT = 'dashboard.selftest';
  var CHANGED_EVENT = 'dashboard.changed';
  var socket = null;
  var subscribed = {};
  var selfTestWaiters = {};

  function csrfToken() {
    var meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute('content') : '';
  }

  function loadPusher() {
    if (window.Pusher) {
      return Promise.resolve(window.Pusher);
    }
    return new Promise(function (resolve, reject) {
      var script = document.createElement('script');
      script.src = PUSHER_SRC;
      script.async = true;
      script.onload = function () {
        if (window.Pusher) {
          resolve(window.Pusher);
        } else {
          reject(new Error('Pusher did not load'));
        }
      };
      script.onerror = reject;
      document.head.appendChild(script);
    });
  }

  // Signing goes through fetch rather than pusher-js's stock XHR authorizer.
  // tab-slot.js wraps both, so either keeps this tab's account, but this way
  // the CSRF header and the error path are explicit: a 403 for a channel this
  // account may not have is reported to pusher-js as a failed subscription,
  // not as a parse error.
  function authorize(params, callback) {
    var body = new URLSearchParams();
    body.set('socket_id', params.socketId);
    body.set('channel_name', params.channelName);
    fetch(REALTIME.authUrl, {
      method: 'POST',
      credentials: 'same-origin',
      headers: {
        'X-CSRF-TOKEN': csrfToken(),
        'X-Requested-With': 'XMLHttpRequest',
        Accept: 'application/json',
        'Content-Type': 'application/x-www-form-urlencoded'
      },
      body: body.toString()
    })
      .then(function (response) {
        if (!response.ok) {
          throw new Error('Channel authorization failed (' + response.status + ')');
        }
        return response.json();
      })
      .then(function (data) { callback(null, data); })
      .catch(function (error) { callback(error, null); });
  }

  function pusherOptions() {
    // Same keepalive as the kiosk (welcome-screen.js): a quiet socket can be
    // dropped by the network after about 60s with neither end told, so ping
    // after 25s of quiet rather than pusher-js's 120s default.
    var options = {
      cluster: REALTIME.cluster,
      activityTimeout: 25000,
      pongTimeout: 8000,
      channelAuthorization: { customHandler: authorize }
    };
    if (REALTIME.host) {
      // Self-hosted Pusher-protocol server (Soketi) behind nginx, TLS
      // terminating there, so forceTLS follows the page's own scheme.
      options.wsHost = REALTIME.host;
      options.wsPort = Number(REALTIME.port) || 80;
      options.wssPort = Number(REALTIME.port) || 443;
      options.forceTLS = window.location.protocol === 'https:';
      options.enabledTransports = ['ws', 'wss'];
    }
    return options;
  }

  function onSelfTest(data) {
    var nonce = data && data.nonce;
    var waiter = nonce && selfTestWaiters[nonce];
    if (waiter) {
      delete selfTestWaiters[nonce];
      waiter(data);
    }
  }

  function connect() {
    if (!REALTIME.key || !REALTIME.authUrl || !REALTIME.channels.length) {
      return;
    }
    if (!window.__dashboardRealtimeCreate) {
      return;
    }

    realtime = window.__dashboardRealtimeCreate({
      hasSection: function (section) { return Boolean(panelFor(section)); },
      hasNotice: function (section) { return Boolean(noticeFor(section)); },
      isBusy: function (section) {
        var panel = panelFor(section) || noticeFor(section);
        return panel ? isBusy(panel) : false;
      },
      refresh: refresh,
      showNotice: showNotice,
      poll: poll,
      setPollInterval: setPollInterval
    });

    loadPusher()
      .then(function (Pusher) {
        socket = new Pusher(REALTIME.key, pusherOptions());
        socket.connection.bind('state_change', function (states) {
          realtime.onConnectionState(states && states.current);
          renderStatus();
        });
        REALTIME.channels.forEach(function (name) {
          var channel = socket.subscribe(name);
          channel.bind(CHANGED_EVENT, realtime.onEvent);
          channel.bind(SELFTEST_EVENT, onSelfTest);
          channel.bind('pusher:subscription_succeeded', function () { subscribed[name] = true; });
          channel.bind('pusher:subscription_error', function () { subscribed[name] = false; });
        });
      })
      .catch(function () {
        // No socket (blocked CDN, offline): the poll alone keeps the page
        // current, exactly as it did before the socket existed.
      });

    // Rule 2 in dashboard-realtime.js: retry deferred panels as soon as they
    // go idle. focusout bubbles, so leaving any field anywhere is a signal; a
    // <dialog>'s close does not bubble, so it is caught in the capture phase.
    root.addEventListener('focusout', function () {
      window.setTimeout(realtime.idle, 0);
    });
    root.addEventListener('close', function () {
      window.setTimeout(realtime.idle, 0);
    }, true);
  }

  function status() {
    if (!REALTIME.key) {
      return 'disabled';
    }
    return realtime ? realtime.status() : 'polling';
  }

  var STATUS_TEXT = {
    connected: 'Live updates: connected.',
    polling: 'Live updates: reconnecting. Checking for changes every 20 seconds.',
    disabled: 'Live updates are off. Checking for changes every 20 seconds.'
  };

  function renderStatus() {
    var state = status();
    Array.prototype.forEach.call(root.querySelectorAll('[data-live-status]'), function (node) {
      node.setAttribute('data-state', state);
      node.textContent = STATUS_TEXT[state] || '';
      node.hidden = false;
    });
  }

  /**
   * End-to-end check for operators: asks the server to send a nonce to this
   * account's own channel and resolves when it comes back over the socket.
   * That proves the whole browser path (TLS WebSocket through the proxy, an
   * authorized subscription, delivery), which GET /gears/realtime/health,
   * a server-to-broker call, cannot.
   *
   *   await DashboardLive.selfTest()  ->  {ok: true, ms: 180, ...}
   */
  function selfTest(timeoutMs) {
    var started = Date.now();
    var userChannel = REALTIME.channels.filter(function (name) {
      return name.indexOf('private-user-') === 0;
    })[0];
    var report = {
      status: status(),
      channels: REALTIME.channels.map(function (name) {
        return { name: name, subscribed: subscribed[name] === true };
      })
    };
    if (!socket || !userChannel) {
      report.ok = false;
      report.error = 'No live connection on this page.';
      return Promise.resolve(report);
    }

    var body = new URLSearchParams();
    body.set('__token', csrfToken());
    return fetch('/gears/realtime/self-test', {
      method: 'POST',
      credentials: 'same-origin',
      headers: {
        'X-CSRF-TOKEN': csrfToken(),
        'X-Requested-With': 'XMLHttpRequest',
        Accept: 'application/json',
        'Content-Type': 'application/x-www-form-urlencoded'
      },
      body: body.toString()
    })
      .then(function (response) { return response.json(); })
      .then(function (payload) {
        report.sent = Boolean(payload && payload.delivered);
        if (!report.sent) {
          report.ok = false;
          report.error = (payload && (payload.error || (payload.errors || []).join(' '))) ||
            'The server could not send the probe.';
          return report;
        }
        return new Promise(function (resolve) {
          var timer = window.setTimeout(function () {
            delete selfTestWaiters[payload.nonce];
            report.ok = false;
            report.error = 'The probe was sent but never arrived over the socket.';
            resolve(report);
          }, timeoutMs || 10000);
          selfTestWaiters[payload.nonce] = function () {
            window.clearTimeout(timer);
            report.ok = true;
            report.ms = Date.now() - started;
            resolve(report);
          };
        });
      })
      .catch(function (error) {
        report.ok = false;
        report.error = String((error && error.message) || error);
        return report;
      });
  }

  window.DashboardLive = {
    refresh: refresh,
    poll: poll,
    startPolling: startPolling,
    stopPolling: stopPolling,
    status: status,
    selfTest: selfTest
  };

  // Seed the stamps so the first poll compares against the rendered page rather
  // than refreshing everything once for no reason.
  if (hasLiveWork()) {
    poll().then(startPolling);
    connect();
    renderStatus();
  }
})();

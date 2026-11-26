"""Tell open CMS tabs that a section changed, so they refetch it.

Before this, the dashboards had no push path at all: dashboard-live.js polled
/gears/dashboard/stamps every 20s, stopped while a tab was hidden, and the
super admin console and several panels were not wired to it at all. This is
the push half; the poll stays as the catch-up for anything a socket missed.

The event is a signal, never content. The payload is {"sections": [...]} and
nothing else -- no ids, titles or names -- and the browser fetches the fresh
rows through the same authenticated /gears/dashboard/fragment/@section route
the poll uses, which re-checks the caller's role. So a duplicated, reordered or
lost event is at worst a redundant fetch or a poll's delay.

The channels are still private (private-*) and authorized per subscription by
RealtimeController.auth against may_subscribe() below: the section names alone
say when the review queue moves, and nobody outside the newsroom needs that.

Best-effort, like KioskBroadcast: a broker outage must never fail, block or
slow a save. Delivery runs on a daemon thread with its own short-timeout
client, so the request thread never waits on the network. The thread builds a
plain pusher.Pusher from settings captured beforehand and touches nothing in
Masonite's container -- Response is a container singleton (see CLAUDE.md), and
nothing here may reach it from a second thread.
"""

import re
import sys
import threading

import pusher
from masonite.configuration import config

from app.services.KioskBroadcast import pusher_configured

EVENT = "dashboard.changed"
SELFTEST_EVENT = "dashboard.selftest"

STAFF_CHANNEL = "private-gears-staff"
ADMIN_CHANNEL = "private-gears-admin"
SUPERADMIN_CHANNEL = "private-gears-superadmin"

#: The pusher library's default is 5s. Delivery is off the request thread, so
#: this bounds how long a dead broker holds a daemon thread, not a save.
TIMEOUT_SECONDS = 3

#: Tests flip this so a patched _deliver runs synchronously (tests/unit/conftest.py).
RUN_INLINE = False

#: section -> who may see it. "user" sections belong to one account and go to
#: that account's private-user-<id> channel only. Every section a dashboard
#: page marks data-live-section or data-live-notice must be listed here, and
#: the audience must match DashboardController.SECTION_ROLES.
SECTION_AUDIENCE = {
    # Editor dashboard lists (fragment refresh).
    "events": "staff",
    "archives": "staff",
    "videos": "staff",
    "org-board-organizations": "staff",
    "editor-overview": "staff",
    # Editor dashboard interactive editors (notice only; never swapped).
    "org-board-members": "staff",
    "about-lspu": "staff",
    "tour-scenes": "staff",
    # Admin console.
    "review": "admin",
    "admin-stats": "admin",
    "editors": "admin",
    # Super admin console.
    "sa-stats": "superadmin",
    "sa-accounts": "superadmin",
    # One account's own rows.
    "post-library": "user",
    "notifications": "user",
}

_ROLE_CHANNELS = {
    "staff": STAFF_CHANNEL,
    "admin": ADMIN_CHANNEL,
    "superadmin": SUPERADMIN_CHANNEL,
}

# A positive integer with no leading zero, so "private-user-05" cannot alias
# account 5 under a second channel name.
_USER_CHANNEL = re.compile(r"^private-user-([1-9][0-9]*)$")


def user_channel(user_id):
    return f"private-user-{int(user_id)}"


def _role(user):
    return (getattr(user, "role", "") or "").strip().lower() if user else ""


def _user_id(user):
    try:
        value = int(getattr(user, "id", None) or 0)
    except (TypeError, ValueError):
        return 0
    return value if value > 0 else 0


def may_subscribe(user, channel_name):
    """Whether `user` may receive events on `channel_name`.

    The role checks are the same predicates as AdminMiddleware and
    SuperAdminMiddleware (exact role, trimmed, case-folded), so a channel is
    open to exactly the people who can open the page it serves.
    """
    if not _user_id(user) or not isinstance(channel_name, str):
        return False

    if channel_name == STAFF_CHANNEL:
        return True
    if channel_name == ADMIN_CHANNEL:
        return _role(user) == "admin"
    if channel_name == SUPERADMIN_CHANNEL:
        return _role(user) == "superadmin"

    match = _USER_CHANNEL.match(channel_name)
    return bool(match) and int(match.group(1)) == _user_id(user)


def channels_for(user):
    """The channels the signed-in user's page subscribes to.

    Each role lands on one console (an admin is redirected off the editor
    dashboard, a super admin has its own page), so each gets that console's
    channel plus its own. The server still authorizes every one of these.
    """
    user_id = _user_id(user)
    if not user_id:
        return []
    role = _role(user)
    if role == "admin":
        console = ADMIN_CHANNEL
    elif role == "superadmin":
        console = SUPERADMIN_CHANNEL
    else:
        console = STAFF_CHANNEL
    return [console, user_channel(user_id)]


def audiences_for(user):
    """The section audiences whose stamps and events this user's page reads.

    Same split as channels_for(): one console audience plus "user".
    """
    if not _user_id(user):
        return set()
    role = _role(user)
    console = role if role in ("admin", "superadmin") else "staff"
    return {console, "user"}


def enabled():
    """Credentials present and the DASHBOARD_REALTIME_ENABLED kill switch on."""
    if not config("broadcast.dashboard_realtime", True):
        return False
    return pusher_configured()


def settings():
    broadcasts = config("broadcast.broadcasts", {}) or {}
    return dict(broadcasts.get("pusher") or {})


def _client(options):
    return pusher.Pusher(
        app_id=str(options.get("app_id")),
        key=options.get("client") or options.get("key"),
        secret=options.get("secret"),
        cluster=options.get("cluster"),
        host=options.get("host") or None,
        port=int(options["port"]) if options.get("port") else None,
        ssl=bool(options.get("ssl")),
        timeout=TIMEOUT_SECONDS,
    )


def _deliver(batch, options):
    """The one call that touches the network. Tests patch this."""
    _client(options).trigger_batch(batch)


def _log(message):
    print(message, file=sys.stderr, flush=True)


def describe_failure(exception):
    """Exception class and HTTP status, never str(exception).

    The pusher library signs REST calls in the query string, and requests'
    connection errors quote the full URL, so the message would carry the
    auth signature into the log.
    """
    status = getattr(exception, "status_code", None)
    if status is None:
        status = getattr(getattr(exception, "response", None), "status_code", None)
    suffix = f", HTTP {status}" if status is not None else ""
    return f"{type(exception).__name__}{suffix}"


def _safe_deliver(batch, options):
    try:
        _deliver(batch, options)
    except Exception as exception:
        channels = ",".join(item["channel"] for item in batch)
        _log(f"DashboardBroadcast: delivery to {channels} failed ({describe_failure(exception)})")


def _batch(sections, user_ids):
    per_channel = {}
    for section in sections:
        audience = SECTION_AUDIENCE.get(section)
        if audience is None:
            continue
        if audience == "user":
            targets = [user_channel(uid) for uid in user_ids]
        else:
            targets = [_ROLE_CHANNELS[audience]]
        for channel in targets:
            names = per_channel.setdefault(channel, [])
            if section not in names:
                names.append(section)

    return [
        {"channel": channel, "name": EVENT, "data": {"sections": names}}
        for channel, names in per_channel.items()
    ]


def _clean_user_ids(user_ids):
    seen = []
    for value in user_ids or ():
        try:
            uid = int(value or 0)
        except (TypeError, ValueError):
            continue
        if uid > 0 and uid not in seen:
            seen.append(uid)
    return seen


def changed(*sections, user_ids=()):
    """Signal that `sections` changed. True if a delivery was dispatched.

    `user_ids` names the accounts whose "user" sections (post-library,
    notifications) moved. Call once per request, after the write has committed:
    a tab that refetches before the commit lands would read the old rows.
    """
    if not enabled():
        return False

    batch = _batch(sections, _clean_user_ids(user_ids))
    if not batch:
        return False

    options = settings()
    if RUN_INLINE:
        _safe_deliver(batch, options)
    else:
        threading.Thread(
            target=_safe_deliver,
            args=(batch, options),
            daemon=True,
            name="dashboard-broadcast",
        ).start()
    return True


def selftest(user_id, nonce):
    """Send a probe to one account's own channel, synchronously.

    The realtime self-test needs to report whether the broker took the event,
    so unlike changed() this waits for the answer. Returns (delivered, error).
    """
    if not enabled():
        return False, "not configured"
    try:
        _client(settings()).trigger(user_channel(user_id), SELFTEST_EVENT, {"nonce": nonce})
        return True, None
    except Exception as exception:
        return False, describe_failure(exception)


def broker_probe():
    """One signed REST call to the broker: credentials valid and reachable?

    Returns (reachable, open_channel_count, error). Only a count leaves this
    function -- channel names would list which staff are online.
    """
    if not enabled():
        return False, None, "not configured"
    try:
        info = _client(settings()).channels_info(prefix_filter="private-")
        channels = (info or {}).get("channels") or {}
        return True, len(channels), None
    except Exception as exception:
        return False, None, describe_failure(exception)


#: Pusher's own socket id shape. fullmatch, not match + "$": "$" also matches
#: before a trailing newline.
_SOCKET_ID = re.compile(r"[0-9]+\.[0-9]+")


def valid_socket_id(socket_id):
    return isinstance(socket_id, str) and bool(_SOCKET_ID.fullmatch(socket_id))


def authorize(channel_name, socket_id):
    """Sign one private-channel subscription. Pure HMAC: no network call.

    Only RealtimeController.auth calls this, and only after may_subscribe().
    """
    return _client(settings()).authenticate(channel=channel_name, socket_id=socket_id)


#: Everything a photo post shows up in across the three consoles: its author's
#: library, the admin queue and tiles, and the editors' overview.
POST_SECTIONS = ("post-library", "review", "admin-stats", "editor-overview")

#: Everything an account change shows up in.
ACCOUNT_SECTIONS = ("editors", "admin-stats", "sa-accounts", "sa-stats")


def post_changed(*author_ids):
    """A news row was created, edited, decided on or deleted."""
    return changed(*POST_SECTIONS, user_ids=author_ids)


def accounts_changed():
    """A staff account was created, removed or had its credentials reset."""
    return changed(*ACCOUNT_SECTIONS)


AUTH_URL = "/gears/realtime/auth"


def client_config():
    """What shell.html hands dashboard-live.js, or {} for a poll-only page.

    Resolves the user through the container because Jinja calls it with no
    arguments, the same way app/security_headers.csp_nonce() does. Shared as
    a function in AppProvider.register(): a shared value would freeze one
    request's user, and its channel list, into every later render.

    The key is Pusher's public app key, the same one the kiosk page carries.
    The secret never leaves the server.
    """
    if not enabled():
        return {}
    try:
        from masonite.facades import Request

        user = Request.user()
    except Exception:
        return {}

    channels = channels_for(user)
    if not channels:
        return {}

    options = settings()
    return {
        "key": options.get("client") or options.get("key") or "",
        "cluster": options.get("cluster") or "mt1",
        "host": options.get("host") or "",
        "port": str(options.get("port") or ""),
        "channels": channels,
        "auth_url": AUTH_URL,
    }

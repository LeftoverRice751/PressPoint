from masonite.environment import env


BROADCASTS = {
    "default": "pusher",
    "pusher": {
        "driver": "pusher",
        "client": env("PUSHER_KEY", env("PUSHER_CLIENT", cast=False), cast=False),
        "key": env("PUSHER_KEY", env("PUSHER_CLIENT", cast=False), cast=False),
        "app_id": env("PUSHER_APP_ID"),
        "secret": env("PUSHER_SECRET"),
        "cluster": env("PUSHER_CLUSTER"),
        "host": env("PUSHER_HOST", None),
        "port": env("PUSHER_PORT", None, cast=False),
        "ssl": False,
    },
}

# Kill switch for the CMS dashboards' push channel (app/services/DashboardBroadcast.py).
# false -> nothing is sent and pages render without realtime settings, so every
# dashboard falls back to its stamp poll. Needs a gunicorn restart to take effect.
DASHBOARD_REALTIME = env("DASHBOARD_REALTIME_ENABLED", True)

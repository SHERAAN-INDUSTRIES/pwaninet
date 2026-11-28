"""Local-development adapter that mirrors hosted_dev's React handoff.

Runs the same code as ``local`` but tells the Workspace authorization view
to redirect the rendered consent form to the local React dev server and
publishes this port as the OIDC issuer, matching the app-dev topology
(React app + Django adapter + Workspaces backend) on loopback.

Usage:
    DJANGO_SETTINGS_MODULE=pwaninet.settings.local_react \
        uvicorn pwaninet.asgi:application --port 8010
"""
from .local import *  # noqa: F403

VASTO_REACT_APP_URL = 'http://127.0.0.1:5174'

OAUTH2_PROVIDER = {
    **OAUTH2_PROVIDER,
    'OIDC_ISS_ENDPOINT': 'http://127.0.0.1:8010/o',
}

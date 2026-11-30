"""VOPS Operations Center — read-only BFF to the independent vops-agent.

The browser only ever talks to ``/api/v1/ops/*`` on this Django app.  This
package holds the server-side agent client (loopback, bearer token read
from a local file), the ``ops.*`` permission gate, the public readiness
endpoint, and the management command used by the owner to grant access.
"""

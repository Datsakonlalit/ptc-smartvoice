"""Code page: edit -> check -> publish, with versions and automatic rollback.

app/api/main.py mounts it on the Pi through app.codeedit.pi. PTC Voice opens it with mode="pc" (tools/code_server.py).
Files in this package, static/code and setup/code-guard can never be edited from the page.
"""

from app.codeedit.files import CodeEditSettings
from app.codeedit.routes import build_router, page_response

__all__ = ["CodeEditSettings", "build_router", "page_response"]

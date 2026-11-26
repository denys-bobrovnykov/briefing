"""PythonAnywhere entry point (optional hosted deployment).

In the PythonAnywhere "Web" tab, open the WSGI configuration file and replace its content with:

    import sys
    path = "/home/<your-user>/vn83_weather"
    if path not in sys.path:
        sys.path.insert(0, path)
    import os
    os.environ["FWA_PASSWORD"] = "<a long random password>"      # required - the app refuses to serve without it
    from wsgi import application                                  # noqa

Optional: FWA_USER (default "pilot"), FWA_SESSION_TTL_H (default 4).
Cloud mode is forced here; the Windows PC keeps using run.bat / app.py (local mode, out/ folder).
"""
import os

os.environ["FWA_MODE"] = "cloud"

from app import app as application  # noqa: E402

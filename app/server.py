"""The Safemob application: backend API, maps and web interface on one port."""
import mimetypes
import os
import sys
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages" / "hazard_geo"))

from hazard_geo import SEVERITY_ORDER  # noqa: E402
from safemob_backend.app import create_app as create_backend  # noqa: E402
from safemob_backend.settings import Settings  # noqa: E402

# Windows can have another type for .js in its registry, and browsers then refuse to run the scripts.
mimetypes.add_type("text/javascript", ".js")

BUILT_WEB = ROOT / "apps" / "web" / "dist"      # made by `npm run build` in apps/web
PLAIN_WEB = ROOT / "app" / "web"                # needs no build, used when there is none
SCREENS = ("/dashboard", "/performance", "/reports", "/reports/{item}", "/devices", "/hazards/{item}")

CSP = ("default-src 'self'; img-src 'self' data: blob: https:; connect-src 'self' https: ws: wss:; "
       "style-src 'self' 'unsafe-inline'; worker-src 'self' blob:; frame-ancestors 'none'")


def create_app():
    settings = Settings.from_env()
    app = create_backend(settings)

    @app.middleware("http")
    async def headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path.startswith("/assets/") and response.status_code == 200:      # the name has a hash
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        elif not request.url.path.startswith("/vendor/"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    @app.get("/app/config")
    def config():
        """Nothing secret: this is readable before signing in."""
        return {"stream_url": os.environ.get("JETSON_STREAM_URL", ""), "severity_order": SEVERITY_ORDER}

    @app.post("/app/local-session")
    def local_session(request: Request):
        """Signs in a browser on this same computer. Others must type the access code.

        The Host check stops a website that points its own name at 127.0.0.1. The custom header
        cannot be sent by another site without permission, which this server never gives.
        """
        host = request.headers.get("host", "").rsplit(":", 1)[0]
        local = request.client and request.client.host in ("127.0.0.1", "::1")
        if not local or host not in ("localhost", "127.0.0.1") or request.headers.get("x-safemob") != "1":
            raise HTTPException(403, "Enter the access code")
        return JSONResponse({"token": settings.app_token})

    built = (BUILT_WEB / "index.html").is_file()
    if built:
        # Only the screens of the web app open its page. Any other unknown address, also under /v1, stays a 404.
        def screen():
            return FileResponse(BUILT_WEB / "index.html")
        for path in SCREENS:
            app.add_api_route(path, screen, methods=["GET"])
    app.mount("/", StaticFiles(directory=BUILT_WEB if built else PLAIN_WEB, html=True))
    return app

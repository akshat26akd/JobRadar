"""JobRadar's web app: puts the pages together."""
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from .core.config import APP_NAME, session_secret
from .search import agent, browser
from .web import account, dashboard, jobs, logos, settings, setup
from .web.common import WEB_DIR, Redirect, render


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    await agent.stop_all()
    await browser.shutdown_all()


app = FastAPI(title=APP_NAME, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(SessionMiddleware, secret_key=session_secret(), session_cookie="jobradar_session",
                   same_site="strict", https_only=False, max_age=14 * 24 * 3600)


@app.middleware("http")
async def _revalidate_static(request: Request, call_next):
    """Make browsers check for a newer script or stylesheet, so an updated app never runs with old ones."""
    response = await call_next(request)
    if request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


app.mount("/static", StaticFiles(directory=str(WEB_DIR / "static")), name="static")


@app.exception_handler(Redirect)
async def _redirect_handler(request: Request, exc: Redirect):
    return RedirectResponse(exc.url, status_code=303)


@app.exception_handler(StarletteHTTPException)
async def _http_error(request: Request, exc: StarletteHTTPException):
    message = "That page or job doesn't exist any more." if exc.status_code == 404 else str(exc.detail)
    response = render(request, "error.html", message=message)
    response.status_code = exc.status_code
    return response


@app.get("/api/ping")
async def ping():
    """Lets a second start.bat find the copy that is already running."""
    return JSONResponse({"app": APP_NAME})


for pages in (account, setup, dashboard, jobs, settings, logos):
    app.include_router(pages.router)

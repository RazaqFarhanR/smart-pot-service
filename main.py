from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from core.auth import AdminSessions, LOGIN_PATH, require_admin, router as auth_router
from fastapi.middleware.cors import CORSMiddleware
from starlette.responses import JSONResponse

from contextlib import asynccontextmanager

from features.health.router import router as health_router
from features.devices.router import router as devices_router
from features.telemetry.router import router as telemetry_router

from core.model import ModelService
from features.predictions.router import router as predictions_router

from features.sessions.router import router as sessions_router
import asyncio
import logging
from contextlib import suppress

from core.database import init_db

from core.config import settings
from core.logging import configure_logging
from features.devices.service import BoardNotFound
from features.sessions.service import fail_interrupted_sessions

configure_logging(settings.log_level)

@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.admin = AdminSessions()
    init_db()
    fail_interrupted_sessions()
    app.state.mqtt_client = None
    app.state.model = ModelService(settings.resolved_model_path)

    if settings.mqtt_enabled:
        from core.mqtt import start_mqtt, stop_mqtt

        client = start_mqtt(app.state.model)
        app.state.mqtt_client = client
        from features.sessions.service import dispatch_commands

        async def dispatch_loop():
            while True:
                try:
                    await asyncio.to_thread(dispatch_commands, client)
                except Exception:
                    logging.getLogger(__name__).exception("Dispatch sesi gagal")
                await asyncio.sleep(2)

        task = asyncio.create_task(dispatch_loop())
        try:
            yield
        finally:
            if task is not None:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
            stop_mqtt(client)
    else:
        yield


app = FastAPI(
    title="Smart Pot Dashboard API",
    lifespan=lifespan,
    docs_url="/docs" if settings.development else None,
    redoc_url=None,
    openapi_url="/openapi.json" if settings.development else None,
)


@app.exception_handler(BoardNotFound)
async def board_not_found(request, exc):
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    if request.url.path == LOGIN_PATH:
        return JSONResponse({"detail": "Format login tidak valid."}, status_code=422)
    return await request_validation_exception_handler(request, exc)


@app.middleware("http")
async def web_security(request: Request, call_next):
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        origins = request.headers.getlist("origin")
        if len(origins) != 1 or origins[0] not in settings.web_origins:
            return JSONResponse({"detail": "Origin tidak diizinkan."}, status_code=403,
                                headers={"Cache-Control": "no-store"})
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    return response


app.add_middleware(
    CORSMiddleware,
    allow_origins=list(settings.web_origins),
    allow_methods=["GET", "POST"],
    allow_credentials=True,
    expose_headers=["Content-Disposition", "Retry-After"],
)

protected = [Depends(require_admin)]
app.include_router(auth_router)
app.include_router(health_router)
app.include_router(devices_router, dependencies=protected)
if settings.development:
    app.include_router(predictions_router, dependencies=protected)
app.include_router(sessions_router, dependencies=protected)
app.include_router(telemetry_router, dependencies=protected)


if __name__ == "__main__":
    import uvicorn
    from core.config import settings

    uvicorn.run(
        "main:app",
        host=settings.host,
        port=settings.port,
        reload=settings.reload,
    )

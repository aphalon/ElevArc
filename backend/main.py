"""FastAPI backend for ElevArc with SSE progress streaming, subpath support, and GPX export."""

from __future__ import annotations

import asyncio
from datetime import datetime
import json
from typing import Optional

from fastapi import APIRouter, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from backend.config import BASE_PATH, FRONTEND_DIR, normalize_base_path
from backend.geocoding import geocode_location
from backend.gpx import build_gpx_xml
from backend.models import GpxExportRequest
from backend.pipeline import parse_distance_input, run_route_pipeline


def _resolve_effective_prefix(request: Request, app_base_path: str) -> str:
    """Resolve the browser-visible base path from BASE_PATH, X-Forwarded-Prefix, or ASGI root_path."""
    if app_base_path:
        return app_base_path
    forwarded = normalize_base_path(request.headers.get("x-forwarded-prefix"))
    if forwarded:
        return forwarded
    scope_root = normalize_base_path(request.scope.get("root_path"))
    return scope_root


def create_app(base_path: Optional[str] = None) -> FastAPI:
    """Build the ElevArc FastAPI application, optionally mounted under a sub-URL prefix."""
    app_base = BASE_PATH if base_path is None else normalize_base_path(base_path)

    application = FastAPI(title="ElevArc", version="1.0.0")
    application.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    router = APIRouter(prefix=app_base)

    @router.get("/api/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "app": "ElevArc", "base_path": app_base or "/"}

    @router.get("/api/geocode")
    async def api_geocode(q: str = Query(..., min_length=1)):
        try:
            loc = await geocode_location(q)
            return loc.model_dump()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Geocoding error: {exc}") from exc

    @router.get("/api/generate-route-stream")
    async def generate_route_stream(
        request: Request,
        end: str = Query(..., description="End point (postcode, lat,lon, or place)"),
        start1: str = Query(..., description="Start point 1"),
        start2: str = Query(..., description="Start point 2"),
        distance: Optional[str] = Query(
            "auto", description="Optional distance e.g. '15km', '10mi', or 'auto'"
        ),
    ):
        """Stream real-time 6-stage progress and final route payload over Server-Sent Events (SSE)."""
        try:
            target_km = parse_distance_input(distance)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"Invalid distance: {exc}") from exc

        queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()

        async def on_progress(event) -> None:
            await queue.put(("progress", event.model_dump_json()))

        async def worker() -> None:
            try:
                result = await run_route_pipeline(
                    end_query=end,
                    start1_query=start1,
                    start2_query=start2,
                    target_distance_km=target_km,
                    on_progress=on_progress,
                )
                await queue.put(("result", result.model_dump_json()))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                await queue.put(("error", json.dumps({"detail": str(exc)})))
            finally:
                await queue.put(("done", "{}"))

        task = asyncio.create_task(worker())

        async def event_generator():
            try:
                while True:
                    if await request.is_disconnected():
                        task.cancel()
                        break
                    try:
                        event_type, payload = await asyncio.wait_for(queue.get(), timeout=0.5)
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
                        continue

                    if event_type == "done":
                        break
                    yield f"event: {event_type}\ndata: {payload}\n\n"
            finally:
                if not task.done():
                    task.cancel()
                    try:
                        await task
                    except asyncio.CancelledError:
                        pass

        return StreamingResponse(
            event_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @router.post("/api/export-gpx")
    async def export_gpx(req: GpxExportRequest) -> Response:
        try:
            xml = build_gpx_xml(req.track_points, route_name=req.name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        safe_name = (
            "".join(c if c.isalnum() or c in "-_" else "_" for c in req.name).strip("_")
            or "elevarc_route"
        )
        timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
        return Response(
            content=xml,
            media_type="application/gpx+xml",
            headers={"Content-Disposition": f'attachment; filename="{safe_name}_{timestamp}.gpx"'},
        )

    async def render_index(request: Request) -> HTMLResponse:
        html_path = FRONTEND_DIR / "index.html"
        html = html_path.read_text(encoding="utf-8")
        prefix = _resolve_effective_prefix(request, app_base)
        base_href = f"{prefix}/" if prefix else "/"
        html = html.replace(
            "<!-- ELEVARC_BASE_TAG -->",
            f'<base href="{base_href}" />',
        )
        return HTMLResponse(content=html)

    if app_base:
        router.add_api_route("", render_index, methods=["GET"], include_in_schema=False)
    router.add_api_route("/", render_index, methods=["GET"], include_in_schema=False)

    application.include_router(router)

    # Keep root /api/health available when mounted under BASE_PATH for container healthchecks
    if app_base:
        @application.get("/api/health", include_in_schema=False)
        async def root_health() -> dict[str, str]:
            return {"status": "ok", "app": "ElevArc", "base_path": app_base}

    if FRONTEND_DIR.exists():
        static_mount = f"{app_base}/static" if app_base else "/static"
        application.mount(
            static_mount, StaticFiles(directory=str(FRONTEND_DIR)), name="static"
        )

    return application


app = create_app()

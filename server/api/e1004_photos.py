"""E1004 photo frame — BFF pass-through (docs/design/e1004-photo-frame.md, phase 2).

Hugh's rule: the HA server may RELAY photos to the panel but never STORE them. Every route here forwards one
request to the panel's own HTTP API and returns its answer; an upload body lives only in this request's memory
(bounded to one photo) and is never written to disk, logged, or cached. The SD card on the panel is the library.

The browser does all conversion (server/web/photo_convert.js) — the panel accepts only its exact 4-bit BMP.
Routes are admin-gated like the other device-admin routes; the panel itself checks its own bearer token
(instance/e1004_photo_token), which never leaves the server.
"""

import logging
import os
import re
from pathlib import Path

log = logging.getLogger("ha.api.e1004_photos")

PHOTO_BYTES = 960078            # 1200x1600 4-bit BMP, exactly what the converter writes and the panel accepts
NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
DEFAULT_PANEL_URL = "http://192.168.1.102"   # e1004-bench on the air-gap (override: HA_E1004_URL)


def make_e1004_photos_router(api_authz, token_path: Path, panel_url: str | None = None):
    import httpx
    from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
    from fastapi.responses import JSONResponse, Response

    base = (panel_url or os.environ.get("HA_E1004_URL") or DEFAULT_PANEL_URL).rstrip("/")
    router = APIRouter(prefix="/api/v1/e1004/photos", tags=["e1004"])

    def require_admin(authorization: str | None = Header(default=None)):
        if api_authz is None or not api_authz(authorization):
            raise HTTPException(status_code=401, detail="unauthorized", headers={"WWW-Authenticate": "Bearer"})

    def panel_headers() -> dict:
        try:
            tok = Path(token_path).read_text().strip()
        except OSError:
            raise HTTPException(status_code=503, detail="panel token not installed on this server")
        return {"Authorization": f"Bearer {tok}"}

    def check_name(name: str) -> str:
        if not NAME_RE.match(name or ""):
            raise HTTPException(status_code=400, detail="name: 1-40 of A-Z a-z 0-9 _ -")
        return name

    async def relay(method: str, path: str, *, params=None, content=None, timeout=20.0, raw=False):
        headers = panel_headers()
        if content is not None:
            headers["Content-Type"] = "application/octet-stream"
        try:
            async with httpx.AsyncClient(timeout=timeout) as c:
                r = await c.request(method, base + path, params=params, content=content, headers=headers)
        except httpx.HTTPError as e:
            log.warning("e1004 photos: panel unreachable (%s %s): %s", method, path, type(e).__name__)
            raise HTTPException(status_code=502, detail="panel unreachable")
        if raw and r.status_code == 200:
            return Response(content=r.content, media_type="application/octet-stream",
                            headers={"Cache-Control": "no-store"})
        try:
            body = r.json()
        except ValueError:
            body = {"error": r.text[:200]}
        return JSONResponse(status_code=r.status_code, content=body, headers={"Cache-Control": "no-store"})

    @router.get("", dependencies=[Depends(require_admin)])
    async def list_photos():
        return await relay("GET", "/photos")

    @router.get("/thumb", dependencies=[Depends(require_admin)])
    async def thumb(name: str = Query(...)):
        # 300x400 ink indices, 2 per byte — the PWA renders them in the measured ink colours
        return await relay("GET", "/photos/thumb", params={"name": check_name(name)}, timeout=70.0, raw=True)

    @router.post("", dependencies=[Depends(require_admin)])
    async def upload(request: Request, name: str = Query(...)):
        check_name(name)
        declared = request.headers.get("content-length")
        if declared is not None and declared.isdigit() and int(declared) != PHOTO_BYTES:
            raise HTTPException(status_code=422, detail=f"expected a converted photo ({PHOTO_BYTES} bytes)")
        body = bytearray()
        async for chunk in request.stream():            # bounded read: never more than one photo in memory
            body += chunk
            if len(body) > PHOTO_BYTES:
                raise HTTPException(status_code=422, detail="too large")
        if len(body) != PHOTO_BYTES or body[:2] != b"BM":
            raise HTTPException(status_code=422, detail=f"expected a converted photo ({PHOTO_BYTES} bytes)")
        # the panel writes it to SD when its display is idle — allow a full refresh (~31 s) plus the write
        resp = await relay("POST", "/photos/upload", params={"name": name}, content=bytes(body), timeout=75.0)
        del body
        log.info("e1004 photos: relayed %s -> panel HTTP %s (no copy kept)", name, resp.status_code)
        return resp

    @router.post("/delete", dependencies=[Depends(require_admin)])
    async def delete(name: str = Query(...)):
        return await relay("POST", "/photos/delete", params={"name": check_name(name)}, timeout=70.0)

    @router.post("/show", dependencies=[Depends(require_admin)])
    async def show(name: str = Query(...)):
        return await relay("POST", "/photos/show", params={"name": check_name(name)})

    return router

"""2.35.0 over HTTP: which movie is this picture from (the search screen's 📷), without face recognition."""
from __future__ import annotations

import base64
import re

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel

from . import features


class ImageReq(BaseModel):
    image: str


def register(app, hub_of, current_user) -> None:
    @app.post("/api/movies/identify")
    async def identify(body: ImageReq, request: Request, user: dict = Depends(current_user)):
        if not features.on("identify_media"):
            raise HTTPException(404, "התכונה כבויה כרגע")
        hub = hub_of(request)
        m = re.match(r"data:(image/(?:jpeg|png|webp));base64,(.*)$", body.image, re.S)
        mime, raw = (m.group(1), m.group(2)) if m else ("image/jpeg", body.image)
        try:
            data = base64.b64decode(raw, validate=False)
        except Exception:  # noqa: BLE001
            raise HTTPException(400, "התמונה לא תקינה") from None
        if not data or len(data) > 4_000_000:
            raise HTTPException(400, "התמונה גדולה מדי (עד 4MB)")
        from .hub import RateLimited
        try:
            hub.rate_limit(user["id"])
        except RateLimited:
            raise HTTPException(429, "יותר מדי בקשות. נסו שוב בעוד דקה.") from None
        r = await hub.ident.from_picture(user["id"], data, mime)
        if not r["best"] and not r["maybe"]:
            raise HTTPException(404, "לא זיהיתי את הסרט בתמונה. נסו תמונה ברורה יותר, עם השם או הפוסטר.")
        return r

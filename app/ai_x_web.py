"""Wave 8 A over HTTP: the assistant's settings, title tools, finding, admin AI tools. Every route checks its switch."""
from __future__ import annotations

import asyncio
import base64

from fastapi import Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel

from . import features
from .ai_x import MOODS, AILimit


class PrefsReq(BaseModel):
    persona: str | None = None
    ctx: int | None = None
    safe: bool | None = None


class PromptReq(BaseModel):
    name: str
    text: str


class QReq(BaseModel):
    q: str


class CompareReq(BaseModel):
    a: int
    b: int


class OptReq(BaseModel):
    kind: str
    on: bool


class AnswerReq(BaseModel):
    id: int
    choice: int


class ModelReq(BaseModel):
    key: str
    provider_id: int | None = None
    model: str = ""


class VoiceReq(BaseModel):
    data: str
    mime: str = "audio/webm"


def need(*keys: str) -> None:
    if not any(features.on(k) for k in keys):
        raise HTTPException(404, "התכונה כבויה כרגע")


def register(app, hub_of, current_user, admin_user) -> None:
    X = lambda r: hub_of(r).aix  # noqa: E731

    def bad(e):
        raise HTTPException(400, str(e))

    # ------------------------------------------------------------ the assistant
    @app.get("/api/ai/me")
    async def me(request: Request, user: dict = Depends(current_user)):
        ax = X(request)
        out = {"prefs": ax.prefs(user["id"]), "on": {k: features.on(k) for k in (
            "ai_persona", "ai_context_length", "ai_safe_mode", "ai_clear_memory", "ai_prompt_library", "ai_chat_export", "ai_cost_estimate",
            "ai_daily_tip", "personal_recs", "ai_chat_search", "ai_trivia", "weekly_digest", "ai_user_weekly", "voice_command",
            "ai_rate_limit_user", "ai_compare_titles", "ai_mood_tags")}}
        if features.on("ai_prompt_library"):
            out["prompts"] = ax.prompts(user["id"])
        if features.on("ai_daily_tip"):
            out["tip"] = ax.tip()
        if features.on("weekly_digest"):
            out["digest"] = ax.optin(user["id"], "weekly_digest")
        if features.on("ai_user_weekly"):
            out["myweek"] = ax.optin(user["id"], "ai_user_weekly")
        if features.on("ai_mood_tags"):
            out["moods"] = MOODS
        return out

    @app.post("/api/ai/prefs")
    async def prefs(body: PrefsReq, request: Request, user: dict = Depends(current_user)):
        try:
            return X(request).set_prefs(user["id"], body.persona, body.ctx, body.safe)
        except ValueError as e:
            bad(e)

    @app.post("/api/ai/optin")
    async def optin(body: OptReq, request: Request, user: dict = Depends(current_user)):
        need(body.kind if body.kind in ("weekly_digest", "ai_user_weekly") else "-")
        return {"on": X(request).optin(user["id"], body.kind, body.on)}

    @app.post("/api/ai/prompts")
    async def prompt_save(body: PromptReq, request: Request, user: dict = Depends(current_user)):
        need("ai_prompt_library")
        try:
            return {"id": X(request).save_prompt(user["id"], body.name, body.text)}
        except ValueError as e:
            bad(e)

    @app.post("/api/ai/prompts/{pid}/delete")
    async def prompt_del(pid: int, request: Request, user: dict = Depends(current_user)):
        need("ai_prompt_library")
        X(request).del_prompt(user["id"], pid)
        return {"ok": True}

    @app.get("/api/ai/export")
    async def export(request: Request, user: dict = Depends(current_user)):
        need("ai_chat_export")
        return Response(content=X(request).export(user["id"]).encode("utf-8"), media_type="text/plain; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="chat.txt"'})

    @app.post("/api/ai/estimate")
    async def estimate(body: QReq, request: Request, user: dict = Depends(current_user)):
        need("ai_cost_estimate")
        return X(request).estimate(user["id"], body.q[:4000])

    @app.post("/api/ai/voice")
    async def voice(body: VoiceReq, request: Request, user: dict = Depends(current_user)):
        need("voice_command")
        try:
            data = base64.b64decode(body.data.split(",", 1)[-1])
        except Exception:  # noqa: BLE001
            raise HTTPException(400, "ההקלטה לא תקינה")
        if len(data) > 8 * 2**20:
            raise HTTPException(400, "ההקלטה ארוכה מדי")
        ext = "webm" if "webm" in body.mime else "ogg" if "ogg" in body.mime else "m4a"
        try:
            return {"text": await X(request).transcribe(data, body.mime, f"voice.{ext}")}
        except ValueError as e:
            bad(e)

    # ------------------------------------------------------------ titles
    @app.get("/api/ai/title/{mid}")
    async def title_extras(mid: int, request: Request, user: dict = Depends(current_user)):
        try:
            return X(request).item_extras({"id": mid, **X(request).movie(mid)})
        except ValueError as e:
            raise HTTPException(404, str(e))

    @app.post("/api/ai/title/{mid}/{kind}")
    async def title_text(mid: int, kind: str, request: Request, user: dict = Depends(current_user)):
        hub = hub_of(request)
        try:
            hub.rate_limit(-abs(user["id"]) - 3 * 10**12, 12)
        except Exception:  # noqa: BLE001
            raise HTTPException(429, "יותר מדי בקשות. נסו שוב בעוד דקה.")
        try:
            return {"text": await X(request).title_text(mid, kind, refresh=False)}
        except ValueError as e:
            bad(e)
        except Exception:  # noqa: BLE001
            raise HTTPException(503, "העוזר לא זמין כרגע. נסו שוב עוד מעט.")

    @app.post("/api/ai/compare")
    async def compare(body: CompareReq, request: Request, user: dict = Depends(current_user)):
        try:
            return {"text": await X(request).compare(body.a, body.b)}
        except ValueError as e:
            bad(e)
        except Exception:  # noqa: BLE001
            raise HTTPException(503, "העוזר לא זמין כרגע. נסו שוב עוד מעט.")

    # ------------------------------------------------------------ finding
    @app.get("/api/ai/recs")
    async def recs(request: Request, user: dict = Depends(current_user)):
        need("personal_recs")
        return {"items": await asyncio.to_thread(X(request).recs, user["id"], 20)}

    @app.post("/api/ai/find")
    async def find(body: QReq, request: Request, user: dict = Depends(current_user)):
        need("ai_chat_search")
        try:
            return await X(request).chat_search(user["id"], body.q[:300])
        except ValueError as e:
            bad(e)
        except Exception:  # noqa: BLE001
            raise HTTPException(503, "העוזר לא זמין כרגע. נסו שוב עוד מעט.")

    @app.get("/api/ai/search-help")
    async def search_help(request: Request, q: str = "", user: dict = Depends(current_user)):
        """Nothing was found: TMDB (spelling, actors) and the AI's guesses."""
        ax, out = X(request), {}
        q = q[:100]
        if features.on("smart_search_tmdb"):
            out["tmdb"] = await ax.smart_tmdb(q)
        if features.on("ai_search_fallback") and not (out.get("tmdb") or {}).get("items"):
            try:
                out["ai"] = await ax.search_fallback(q)
            except Exception:  # noqa: BLE001
                out["ai"] = {}
        if not out:
            raise HTTPException(404, "התכונה כבויה כרגע")
        return out

    @app.get("/api/ai/mood/{kind}/{tag}")
    async def mood(kind: str, tag: str, request: Request, user: dict = Depends(current_user)):
        need("ai_mood_tags")
        try:
            return {"items": X(request).by_mood("song" if kind == "song" else "movie", tag)}
        except ValueError as e:
            bad(e)

    @app.post("/api/ai/trivia")
    async def trivia(request: Request, user: dict = Depends(current_user)):
        need("ai_trivia")
        try:
            return await X(request).trivia(user["id"])
        except ValueError as e:
            bad(e)

    @app.post("/api/ai/trivia/answer")
    async def trivia_answer(body: AnswerReq, request: Request, user: dict = Depends(current_user)):
        need("ai_trivia")
        try:
            return X(request).trivia_answer(user["id"], body.id, body.choice)
        except ValueError as e:
            bad(e)

    @app.get("/api/music/playlists/{pid}/cover.jpg")
    async def playlist_cover(pid: int, request: Request, user: dict = Depends(current_user)):
        need("ai_playlist_cover")
        ax = X(request)
        await ax.warm_covers(pid)
        return Response(content=await asyncio.to_thread(ax.playlist_cover, pid), media_type="image/jpeg",
                        headers={"Cache-Control": "private, max-age=3600"})

    # ------------------------------------------------------------ admin
    @app.get("/api/admin/ai")
    async def admin_ai(request: Request, user: dict = Depends(admin_user)):
        ax = X(request)
        hub = hub_of(request)
        keys = ("ai_name_fixer", "ai_genre_fixer", "ai_kids_classify", "ai_song_fixer", "ai_mood_tags", "ai_model_per_role", "ai_task_router",
                "ai_daily_tip", "ai_rate_limit_user")
        out = {"on": {k: features.on(k) for k in keys}, "suggestions": ax.suggestions(),
               "providers": [{"id": p["id"], "name": p["name"], "model": p["model"]} for p in hub.router.list_providers()]}
        if features.on("ai_model_per_role"):
            out["role_models"] = {r: hub.db.meta_get(f"ai_model:{r}", "") for r in ("admin", "user")}
        if features.on("ai_task_router"):
            import json
            out["tasks"] = ax.TASKS
            out["task_models"] = json.loads(hub.db.meta_get("ai_task_models", "") or "{}")
        if features.on("ai_daily_tip"):
            out["tips"] = hub.db.meta_get("ai_tips", "")
        if features.on("ai_rate_limit_user"):
            out["daily_limit"] = ax.limit()
        return out

    @app.post("/api/admin/ai/run/{kind}")
    async def admin_run(kind: str, request: Request, user: dict = Depends(admin_user)):
        ax = X(request)
        fn = {"name": ax.fix_names, "genre": ax.fix_genres, "kids": ax.kids_classify, "song": ax.fix_songs, "mood": ax.tag_moods}.get(kind)
        if not fn:
            raise HTTPException(404, "לא מוכר")
        try:
            return {"added": await fn(25)}
        except ValueError as e:
            bad(e)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(503, f"העוזר לא זמין כרגע: {type(e).__name__}")

    @app.post("/api/admin/ai/suggest/{sid}/{verdict}")
    async def admin_decide(sid: int, verdict: str, request: Request, user: dict = Depends(admin_user)):
        try:
            return X(request).decide(sid, verdict == "ok", user["id"])
        except ValueError as e:
            bad(e)

    @app.post("/api/admin/ai/model")
    async def admin_model(body: ModelReq, request: Request, user: dict = Depends(admin_user)):
        ax = X(request)
        try:
            if body.key in ("admin", "user"):
                need("ai_model_per_role")
                ax.set_role_model(body.key, body.provider_id, body.model)
            else:
                need("ai_task_router")
                ax.set_task_model(body.key, body.provider_id, body.model)
        except ValueError as e:
            bad(e)
        return {"ok": True}

    @app.post("/api/admin/ai/tips")
    async def admin_tips(body: QReq, request: Request, user: dict = Depends(admin_user)):
        need("ai_daily_tip")
        hub_of(request).db.meta_set("ai_tips", body.q[:4000])
        return {"ok": True}


__all__ = ["register", "AILimit"]

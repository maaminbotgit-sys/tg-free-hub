"""Wave 4 HTTP API (movies: personal, discovery, TMDB extras, moderation). Every route checks its switch."""
from __future__ import annotations

import asyncio

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel

from .. import features
from .personal import MOODS, browse_where
from . import genres as G
from . import watch_mode


class MarkReq(BaseModel):
    kind: str
    on: bool = True


class VoteReq(BaseModel):
    v: int


class TextReq(BaseModel):
    text: str = ""


class ReportReq(BaseModel):
    source_id: int
    note: str = ""


class KidsReq(BaseModel):
    band: str = ""


class WatchReq(BaseModel):
    mode: str = "auto"


class RevealReq(BaseModel):
    movie_id: int = 0


class ListReq(BaseModel):
    title: str = ""


class ListItemReq(BaseModel):
    movie_id: int
    add: bool = True


class SeasonReq(BaseModel):
    movie_id: int
    season: int


class FlagReq(BaseModel):
    on: bool = True


class StatusReq(BaseModel):
    status: str = "fixed"


def need(key: str) -> None:
    if not features.on(key):
        raise HTTPException(404, "התכונה כבויה כרגע")


def register(app, hub_of, current_user, admin_user) -> None:
    P = lambda request: hub_of(request).movies.personal  # noqa: E731
    cards = lambda request, rows: hub_of(request).movies.cards(rows)  # noqa: E731

    def bad(e):
        raise HTTPException(400, str(e))

    @app.get("/api/movies/me")
    async def mv_me(request: Request, user: dict = Depends(current_user)):
        """Everything personal for the home screen of the movies page (not cached: per user)."""
        p = P(request)
        out = {"rows": p.home_rows(user["id"]),
               "kids": hub_of(request).db.meta_get(f"kids:{user['id']}", "") if features.on("kids_mode") else None,
               "moods": {k: v[0] for k, v in MOODS.items()} if features.on("mood_browse") else {},
               "tonight": features.on("tonight_picker"), "random": features.on("random_movie")}
        if features.on("watch_time_stats"):
            out["stats"] = p.stats(user["id"])
        if watch_mode.on():
            out["watch"] = watch_mode.get(hub_of(request).db, user["id"])     # 2.40.4
        return out

    @app.get("/api/movies/item/{mid}/more")
    async def mv_more(mid: int, request: Request, user: dict = Depends(current_user)):
        """The extra parts of the title screen: marks, votes, comments, TMDB data (cast, trailer, similar …)."""
        hub = hub_of(request)
        p = hub.movies.personal
        out = {"marks": p.marks_of(user["id"], mid)}
        if features.on("ratings_by_users"):
            out["votes"] = p.votes(mid, user["id"])
        if features.on("comments_on_title"):
            out["comments"] = p.comments(mid)
        if user["is_admin"] and features.on("featured_row"):
            out["featured"] = p.is_featured(mid)
        data = await p.extra(mid)
        if data:
            ex = {}
            if features.on("movie_synopsis"):
                ex.update(cast=data["cast"][:10], crew=data["crew"], tagline=data.get("tagline", ""))
            elif features.on("directors_page"):
                ex.update(crew=data["crew"])
            if features.on("inline_trailer") or features.on("movie_synopsis"):
                ex["trailer"] = data.get("trailer", "")
            if features.on("runtime_info") and data.get("runtime"):
                ex["runtime"] = data["runtime"]
            if features.on("age_rating") and data.get("age", -1) >= 0:
                ex["age"] = data["age"]
            if features.on("watch_providers"):
                ex["providers"] = data.get("providers", [])
            if features.on("collections") and data.get("collection"):
                ex["collection"] = data["collection"]
            if features.on("real_seasons") or features.on("missing_episodes"):
                ex["seasons"] = p.missing(mid, data)
            if features.on("similar_titles"):
                ex["similar"] = cards(request, p.similar_rows(data, mid))
            out["extra"] = ex
        return out

    @app.post("/api/movies/{mid}/mark")
    async def mv_mark(mid: int, body: MarkReq, request: Request, user: dict = Depends(current_user)):
        try:
            P(request).mark(user["id"], mid, body.kind, body.on)
        except ValueError as e:
            bad(e)
        return P(request).marks_of(user["id"], mid)

    @app.post("/api/movies/{mid}/vote")
    async def mv_vote(mid: int, body: VoteReq, request: Request, user: dict = Depends(current_user)):
        try:
            return P(request).vote(user["id"], mid, body.v)
        except ValueError as e:
            bad(e)

    @app.post("/api/movies/{mid}/comments")
    async def mv_comment(mid: int, body: TextReq, request: Request, user: dict = Depends(current_user)):
        try:
            P(request).add_comment(user["id"], mid, body.text)
        except ValueError as e:
            bad(e)
        return {"items": P(request).comments(mid)}

    @app.post("/api/movies/comments/{cid}/report")
    async def mv_comment_report(cid: int, request: Request, user: dict = Depends(current_user)):
        need("comments_on_title")
        P(request).report_comment(cid)
        return {"ok": True}

    @app.post("/api/movies/report")
    async def mv_report(body: ReportReq, request: Request, user: dict = Depends(current_user)):
        hub = hub_of(request)
        try:
            r = P(request).report_broken(user["id"], body.source_id, body.note)
        except ValueError as e:
            bad(e)
        await hub.notify_admins(f"🛠 דיווח על קובץ שלא עובד (#{r['id']}) ממשתמש {user['id']}. רשימה: ניהול ← 🎬 סרטים.")
        return r

    @app.post("/api/movies/request")
    async def mv_request(body: TextReq, request: Request, user: dict = Depends(current_user)):
        try:
            return P(request).request(user["id"], body.text)
        except ValueError as e:
            bad(e)

    @app.get("/api/movies/mood")
    async def mv_mood(request: Request, m: str = "", user: dict = Depends(current_user)):
        need("mood_browse")
        return {"title": MOODS.get(m, ("",))[0], "items": cards(request, P(request).mood(user["id"], m))}

    @app.get("/api/movies/tonight")
    async def mv_tonight(request: Request, minutes: int = 120, mood: str = "", kind: str = "", user: dict = Depends(current_user)):
        need("tonight_picker")
        return {"items": cards(request, P(request).tonight(user["id"], minutes, mood, kind))}

    @app.get("/api/movies/random")
    async def mv_random(request: Request, genre: int = 0, user: dict = Depends(current_user)):
        need("random_movie")
        return {"id": P(request).random_pick(user["id"], genre or None)}

    @app.get("/api/movies/person/{pid}")
    async def mv_person(pid: int, request: Request, user: dict = Depends(current_user)):
        need("directors_page")
        return P(request).person(pid)

    @app.get("/api/movies/collection/{cid}")
    async def mv_collection(cid: int, request: Request, user: dict = Depends(current_user)):
        need("collections")
        return {"items": cards(request, await P(request).collection(cid))}

    @app.get("/api/movies/history")
    async def mv_history(request: Request, user: dict = Depends(current_user)):
        need("send_history")
        return {"items": P(request).history(user["id"], 50)}

    @app.get("/api/movies/year-review")
    async def mv_year(request: Request, year: int = 0, user: dict = Depends(current_user)):
        need("year_in_review")
        return P(request).year_review(user["id"], year or None)

    @app.post("/api/movies/kids")
    async def mv_kids(body: KidsReq, request: Request, user: dict = Depends(current_user)):
        try:
            return {"band": P(request).set_kids(user["id"], body.band)}
        except ValueError as e:
            bad(e)

    @app.post("/api/movies/series-reveal")
    async def mv_series_reveal(body: RevealReq, request: Request, user: dict = Depends(current_user)):
        """2.43.0: "👁 להציג בכל זאת" - this user sees a series that is still missing an episode."""
        sxn = hub_of(request).seasons
        sxn.reveal(user["id"], int(body.movie_id))
        return {"ok": True}

    @app.post("/api/movies/watchmode")
    async def mv_watchmode(body: WatchReq, request: Request, user: dict = Depends(current_user)):
        """2.40.4 watch_choice: auto / telegram / player."""
        try:
            return {"mode": watch_mode.put(hub_of(request).db, user["id"], body.mode)}
        except ValueError as e:
            bad(e)

    @app.post("/api/movies/resend-last")
    async def mv_resend(request: Request, user: dict = Depends(current_user)):
        need("resend_last")
        hub = hub_of(request)
        last = P(request).last_sent(user["id"])
        if not last:
            raise HTTPException(404, "עוד לא נשלח לך כלום")
        try:
            name = await hub.movies.send(last["source_id"], user["id"])
        except Exception as e:  # noqa: BLE001
            bad(e)
        return {"ok": True, "name": name}

    @app.post("/api/movies/send-season")
    async def mv_season(body: SeasonReq, request: Request, user: dict = Depends(current_user)):
        need("send_whole_season")
        hub = hub_of(request)
        ids = P(request).season_sources(body.movie_id, body.season)
        if not ids:
            raise HTTPException(404, "אין פרקים בעונה הזו")
        if len(ids) > 40:
            raise HTTPException(400, "העונה ארוכה מדי לשליחה בבת אחת")

        async def run():
            for sid in ids:
                try:
                    await hub.movies.send(sid, user["id"])
                except Exception:  # noqa: BLE001 - one bad file does not stop the season
                    pass
                await asyncio.sleep(1.0)
        t = asyncio.create_task(run())
        request.app.state.tasks.add(t)
        t.add_done_callback(request.app.state.tasks.discard)
        return {"ok": True, "count": len(ids)}

    @app.get("/api/lists")
    async def lists(request: Request, user: dict = Depends(current_user)):
        need("shared_watchlist")
        return {"items": P(request).lists_of(user["id"])}

    @app.post("/api/lists")
    async def list_new(body: ListReq, request: Request, user: dict = Depends(current_user)):
        try:
            return P(request).new_list(user["id"], body.title)
        except ValueError as e:
            bad(e)

    @app.post("/api/lists/{lid}/join")
    async def list_join(lid: str, request: Request, user: dict = Depends(current_user)):
        need("shared_watchlist")
        try:
            return P(request).join_list(user["id"], lid)
        except ValueError as e:
            bad(e)

    @app.get("/api/lists/{lid}")
    async def list_get(lid: str, request: Request, user: dict = Depends(current_user)):
        need("shared_watchlist")
        try:
            return {"items": cards(request, P(request).list_items(user["id"], lid))}
        except ValueError as e:
            bad(e)

    @app.post("/api/lists/{lid}/items")
    async def list_item(lid: str, body: ListItemReq, request: Request, user: dict = Depends(current_user)):
        need("shared_watchlist")
        try:
            P(request).list_toggle(user["id"], lid, body.movie_id, body.add)
        except ValueError as e:
            bad(e)
        return {"ok": True}

    # ------------------------------------------------------------ admin
    @app.post("/api/admin/movies/{mid}/featured")
    async def adm_featured(mid: int, body: FlagReq, request: Request, user: dict = Depends(admin_user)):
        need("featured_row")
        return {"featured": P(request).set_featured(mid, body.on)}

    @app.get("/api/admin/movies/inbox")
    async def adm_inbox(request: Request, user: dict = Depends(admin_user)):
        p = P(request)
        return {"broken": p.broken() if features.on("report_broken_file") else [],
                "requests": p.requests() if features.on("movie_requests") else [],
                "comments": p.reported_comments() if features.on("comments_on_title") else [],
                "trending_missing": (p.trending_cached() or {}).get("missing", []) if features.on("il_trending") else []}

    @app.post("/api/admin/movies/broken/{rid}")
    async def adm_broken(rid: int, body: StatusReq, request: Request, user: dict = Depends(admin_user)):
        P(request).close_broken(rid, body.status if body.status in ("fixed", "ignored", "open") else "fixed")
        return {"ok": True}

    @app.post("/api/admin/movies/comments/{cid}")
    async def adm_comment(cid: int, body: FlagReq, request: Request, user: dict = Depends(admin_user)):
        P(request).moderate(cid, body.on)
        return {"ok": True}

    @app.post("/api/admin/movies/trending")
    async def adm_trending(request: Request, user: dict = Depends(admin_user)):
        need("il_trending")
        r = await P(request).trending()
        hub_of(request).movies._home_hit = None
        return {"have": len(r.get("have", [])), "missing": r.get("missing", [])}

    # browse with the wave 4 filters (registered before the old route: same path, more parameters)
    @app.get("/api/movies/browse")
    async def movies_browse(request: Request, q: str = "", genre: int = 0, group: str = "", type: str = "",
                            sort: str = "new", offset: int = 0, limit: int = 30, total: int = 0,
                            year_from: int = 0, year_to: int = 0, min_rating: float = 0,
                            lang: str = "", mylist: int = 0, person: int = 0, genres: str = "", region: str = "",
                            user: dict = Depends(current_user)):
        hub = hub_of(request)
        extra = browse_where(user["id"], hub.movies.personal, year_from, year_to, min_rating)
        from .search_x import extra_where                     # wave 6: language, my list only, one person
        w6 = extra_where(user["id"], lang[:8], bool(mylist), person)
        extra = (extra[0] + w6[0], list(extra[1]) + w6[1])
        cats = hub.cats                                       # 2.34.0: genres together ("וגם"), typed or picked
        combo = [int(x) for x in genres.split(",") if x.strip().lstrip("-").isdigit()][:4] if features.on("genre_combo") else []
        typed = cats.parse_genres(q) if q.strip() and not combo and not genre else []
        if typed:
            combo, q = typed, ""
        hidden = hub.restrict.hidden_genres(user["id"])
        if any(g in hidden for g in combo + ([genre] if genre else [])):
            return {"items": [], "more": False, "total": 0}
        if combo:
            cw = cats.combo_where(combo)
            extra = (extra[0] + cw[0], list(extra[1]) + cw[1])
        if region:                                            # 20.7: the owner's Asian sections; anyone else: nothing
            try:
                rw = cats.region_where(user["id"], region[:4])
            except PermissionError:
                raise HTTPException(404, "לא נמצא") from None
            extra = (extra[0] + rw[0], list(extra[1]) + rw[1])
        out = await asyncio.to_thread(hub.movies.browse, q[:100], genre or None, group[:30], type, sort,
                                      max(offset, 0), limit, bool(total) and features.on("results_count"), extra)
        if features.on("watched_mark") or features.on("not_interested"):
            marks = {r["movie_id"]: r["kind"] for r in hub.db.q(
                "SELECT movie_id, kind FROM user_marks WHERE user_id=? AND kind IN ('watched','nope')", (user["id"],))}
            out["items"] = [dict(c, watched=marks.get(c["id"]) == "watched") for c in out["items"] if marks.get(c["id"]) != "nope"]
        if q.strip() and not offset:
            hub.admin.log_search(user["id"], q, len(out["items"]))     # wave 7: reports_panel / zero_result_searches
        if typed:
            out["genres_combo"] = [{"id": g, "name": G.name(g)} for g in typed]
        if q.strip() and not offset:                          # wave 6: people, "did you mean", the AI's transliteration
            sx = hub.movies.searchx
            if features.on("search_by_actor"):
                out["people"] = await asyncio.to_thread(sx.people, q)
            if not out["items"] and features.on("translit_search"):
                guess = await sx.ai_translit(hub.router, q)
                if guess and guess.lower() != q.lower():
                    alt = await asyncio.to_thread(hub.movies.browse, guess, genre or None, group[:30], type, sort, 0, limit, False, extra)
                    if alt["items"]:
                        out["items"], out["translit"] = alt["items"], guess
            if not out["items"] and features.on("did_you_mean"):
                out["did_you_mean"] = await asyncio.to_thread(sx.did_you_mean, q)
            out["can_alert"] = not out["items"] and features.on("search_alert")
            sxn = getattr(hub, "seasons", None)              # 2.43.0: series hidden until whole, shown with the reason
            if sxn is not None and sxn.on() and not offset:
                out["partial"] = [{**p, "status": sxn.status(p["id"])} for p in await asyncio.to_thread(sxn.matches, q, user["id"])]
        return hub.more.demo(user["id"], out)                 # wave 7: demo_mode


# ====================================================================== wave 4 B: the admin's catalog tools
class RuleReq(BaseModel):
    find: str = ""
    repl: str = ""
    regex: bool = False
    kind: str = ""
    value: str = ""


class NumReq(BaseModel):
    value: float = 0


class GenresReq(BaseModel):
    ids: list[int] = []


class EditReq(BaseModel):
    title: str | None = None
    title_en: str | None = None
    year: int | None = None
    hidden: bool | None = None
    note: str | None = None
    type: str | None = None


class ImportTextReq(BaseModel):
    text: str


class PosterReq(BaseModel):
    path: str


def register_admin_tools(app, hub_of, current_user, admin_user) -> None:
    from fastapi.responses import Response
    from . import genres as G
    A = lambda request: hub_of(request).movies.admin  # noqa: E731

    def bad(e):
        raise HTTPException(400, str(e))

    @app.get("/api/movies/genres-list")
    async def genres_list(request: Request, user: dict = Depends(current_user)):
        return {"items": [{"id": g, "name": G.name(g)} for g in G.all_ids()]}            # 2.39.0: every genre

    @app.get("/api/admin/movies/tools")
    async def tools(request: Request, user: dict = Depends(admin_user)):
        a = A(request)
        return {**a.status(), "rename": a.rename_rules(), "hide": a.hide_rules(),
                "on": {k: features.on(k) for k in ("min_file_size", "sample_filter", "exclude_podcasts", "rename_rules", "hide_by_rule",
                                                   "genre_review_list", "genre_confirm", "catalog_export", "catalog_import",
                                                   "undo_catalog_edit", "missing_poster_list", "logo_poster_detect",
                                                   "poster_manual_replace", "movie_notes", "net_count", "last_update_info")}}

    @app.post("/api/admin/movies/rename-rules")
    async def rename_add(body: RuleReq, request: Request, user: dict = Depends(admin_user)):
        need("rename_rules")
        try:
            return A(request).add_rename(body.find, body.repl, body.regex)
        except ValueError as e:
            bad(e)

    @app.delete("/api/admin/movies/rename-rules/{rid}")
    async def rename_del(rid: int, request: Request, user: dict = Depends(admin_user)):
        A(request).del_rename(rid)
        return {"ok": True}

    @app.post("/api/admin/movies/hide-rules")
    async def hide_add(body: RuleReq, request: Request, user: dict = Depends(admin_user)):
        need("hide_by_rule")
        try:
            return A(request).add_hide_rule(body.kind, body.value)
        except ValueError as e:
            bad(e)

    @app.delete("/api/admin/movies/hide-rules/{rid}")
    async def hide_del(rid: int, request: Request, user: dict = Depends(admin_user)):
        return {"hidden": A(request).del_hide_rule(rid)}

    @app.post("/api/admin/movies/min-mb")
    async def min_mb(body: NumReq, request: Request, user: dict = Depends(admin_user)):
        need("min_file_size")
        v = max(0, min(int(body.value), 20000))
        hub_of(request).db.meta_set("cat:min_mb", str(v))
        return {"min_mb": v}

    @app.get("/api/admin/movies/genre-review")
    async def genre_review(request: Request, offset: int = 0, user: dict = Depends(admin_user)):
        need("genre_review_list")
        return A(request).guessed(max(0, offset), 20)

    @app.post("/api/admin/movies/{mid}/genres")
    async def genres_set(mid: int, body: GenresReq, request: Request, user: dict = Depends(admin_user)):
        need("genre_confirm")
        return {"genres": A(request).set_genres(mid, body.ids, user["id"])}

    @app.post("/api/admin/movies/{mid}/genres/confirm")
    async def genres_ok(mid: int, request: Request, user: dict = Depends(admin_user)):
        A(request).confirm_genres(mid)
        return {"ok": True}

    @app.post("/api/admin/movies/{mid}/edit")
    async def edit(mid: int, body: EditReq, request: Request, user: dict = Depends(admin_user)):
        ch = {k: v for k, v in body.model_dump().items() if v is not None}
        if "note" in ch and not features.on("movie_notes"):
            ch.pop("note")
        try:
            return {"changed": A(request).edit(mid, ch, user["id"])}
        except ValueError as e:
            bad(e)

    @app.get("/api/admin/movies/log")
    async def cat_log(request: Request, mid: int = 0, user: dict = Depends(admin_user)):
        need("undo_catalog_edit")
        return {"items": A(request).history(mid or None)}

    @app.post("/api/admin/movies/log/{lid}/undo")
    async def cat_undo(lid: int, request: Request, user: dict = Depends(admin_user)):
        need("undo_catalog_edit")
        try:
            return A(request).undo(lid, user["id"])
        except ValueError as e:
            bad(e)

    @app.get("/api/admin/movies/export")
    async def export(request: Request, fmt: str = "csv", user: dict = Depends(admin_user)):
        need("catalog_export")
        data, mime = A(request).export("json" if fmt == "json" else "csv")
        return Response(data, media_type=mime, headers={"Content-Disposition": f'attachment; filename="catalog.{"json" if fmt == "json" else "csv"}"'})

    @app.post("/api/admin/movies/import")
    async def import_(body: ImportTextReq, request: Request, user: dict = Depends(admin_user)):
        need("catalog_import")
        if len(body.text) > 5_000_000:
            raise HTTPException(400, "הקובץ גדול מדי")
        try:
            return A(request).import_rows(body.text, user["id"])
        except ValueError as e:
            bad(e)

    @app.get("/api/admin/movies/{mid}/posters")
    async def posters(mid: int, request: Request, user: dict = Depends(admin_user)):
        need("poster_manual_replace")
        return {"items": await A(request).posters(mid)}

    @app.post("/api/admin/movies/{mid}/poster")
    async def poster(mid: int, body: PosterReq, request: Request, user: dict = Depends(admin_user)):
        need("poster_manual_replace")
        if not body.path.startswith("/") or len(body.path) > 100:
            raise HTTPException(400, "תמונה לא תקינה")
        return {"changed": A(request).edit(mid, {"poster": body.path}, user["id"])}

    @app.get("/api/admin/movies/no-poster")
    async def no_poster(request: Request, user: dict = Depends(admin_user)):
        need("missing_poster_list")
        return {"items": A(request).missing_posters()}

    @app.post("/api/admin/movies/detect-logos")
    async def logos(request: Request, user: dict = Depends(admin_user)):
        need("logo_poster_detect")
        n = await asyncio.to_thread(A(request).detect_logos)
        hub_of(request).movies._home_hit = None
        return {"marked": n}

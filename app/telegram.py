import asyncio
import os

import httpx


SENT_METHODS = {"sendMessage", "sendDocument", "sendVideo", "sendAudio", "sendPhoto", "sendVoice", "sendAnimation",
                "copyMessage", "forwardMessage"}


def split_text(text: str, n: int = 4000) -> list[str]:
    """Pieces of at most n characters, cut at a line end (or a space) when there is one in the last quarter."""
    out, t = [], text or ""
    while len(t) > n:
        cut = t.rfind("\n", n * 3 // 4, n)
        if cut < 0:
            cut = t.rfind(" ", n * 3 // 4, n)
        if cut < 0:
            cut = n
        out.append(t[:cut])
        t = t[cut:].lstrip("\n")
    if t or not out:
        out.append(t)
    return out


try:                                   # 2.39.0: orjson when it is installed (faster), the standard json otherwise
    import orjson as _orjson
except ImportError:
    _orjson = None


def _loads(r):
    content = getattr(r, "content", None)
    if _orjson is not None and isinstance(content, (bytes, bytearray)) and content:
        try:
            return _orjson.loads(content)
        except ValueError:
            pass
    return r.json()


class TGError(Exception):
    def __init__(self, method: str, description: str, code: int = 0):
        super().__init__(f"{method}: {description}")
        self.method = method
        self.description = description
        self.code = code
        self.retry_after = 0


class TG:
    def __init__(self, token: str, client: httpx.AsyncClient):
        self.token = token
        self.client = client
        self.base = f"https://api.telegram.org/bot{token}/"
        self.on_sent = None          # cards.Cards: remembers the bot's messages (for "🧹 ניקוי הצ'אט")
        from .panelnav import PanelNav
        self.nav = PanelNav()        # 2.29.0 panel_prev_next: "⬅️ הקודם" / "הבא ➡️" under every panel

    perf = None                    # wave 8: telegram_flood_guard, tg_send_queue
    fast = None                    # 2.31.0 fast_replies: early answers to slow buttons

    async def call(self, method: str, http_timeout: float = 30, **params):
        if method == "answerCallbackQuery" and self.fast is not None:
            handled, res = await self.fast.intercept(params)
            if handled:
                return res
        from .botstyle import apply as _style            # wave 6: bot_message_style, bot_button_icons
        params = _style(method, params)
        nav = getattr(self, "nav", None)
        if nav is not None:
            try:
                params = nav.before(method, params)
            except Exception:  # noqa: BLE001 - the buttons must never break a send
                pass
        for attempt in range(2):
            if self.perf is not None:
                await self.perf.before_send(method)
            try:
                r = await self.client.post(self.base + method, json=params, timeout=http_timeout)
                data = _loads(r)
            except (httpx.HTTPError, ValueError) as e:
                raise TGError(method, f"network error: {type(e).__name__}") from None
            if not data.get("ok"):
                err = TGError(method, data.get("description", "unknown error"), data.get("error_code", 0))
                err.retry_after = (data.get("parameters") or {}).get("retry_after", 0)
                wait = self.perf.flood_wait(err.retry_after) if self.perf is not None and err.code == 429 and attempt == 0 else None
                if wait:
                    await asyncio.sleep(wait)                 # telegram_flood_guard: wait as asked, then once more
                    continue
                if method == "answerCallbackQuery" and ("too old" in err.description or "query id is invalid" in err.description.lower()):
                    return False                              # bug_callback_expired: an old button; nothing to answer, not an error
                raise err
            break
        if nav is not None:
            try:
                nav.after(method, params, data["result"])
            except Exception:  # noqa: BLE001
                pass
        if self.on_sent and method in SENT_METHODS:
            try:
                self.on_sent(method, params, data["result"])
            except Exception:  # noqa: BLE001 - bookkeeping must never break a send
                pass
        return data["result"]

    async def send_message(self, chat_id: int, text: str, **kw):
        # Telegram caps messages at 4096 chars (bug_big_message_split: cut at a line / space, keep the formatting on every part)
        chunks = split_text(text, 4000) or [""]
        last = None
        for i, c in enumerate(chunks):
            extra = kw if i == len(chunks) - 1 else {k: v for k, v in kw.items() if k in ("parse_mode", "disable_web_page_preview",
                                                                                          "link_preview_options", "disable_notification")}
            last = await self.call("sendMessage", chat_id=chat_id, text=c, **extra)
        return last

    async def send_document_bytes(self, chat_id: int, filename: str, data: bytes, caption: str = "",
                                  reply_markup: dict | None = None):
        import json as _json
        files = {"document": (filename, data)}
        form = {"chat_id": str(chat_id), "caption": caption[:1020]}
        if reply_markup:
            form["reply_markup"] = _json.dumps(reply_markup)
        r = await self.client.post(self.base + "sendDocument", data=form, files=files,
                                   timeout=60 + len(data) // 200_000)
        j = r.json()
        if not j.get("ok"):
            raise TGError("sendDocument", j.get("description", "unknown"), j.get("error_code", 0))
        return j["result"]

    async def send_photo_bytes(self, chat_id: int, data: bytes, caption: str = "", reply_markup: dict | None = None):
        import json as _json
        form = {"chat_id": str(chat_id), "caption": caption[:1020]}
        nav = getattr(self, "nav", None)
        p = {"chat_id": chat_id, "caption": caption[:1020], "reply_markup": reply_markup} if reply_markup else {}
        if reply_markup and nav is not None:
            try:
                p = nav.before("sendPhoto", p)
                reply_markup = p["reply_markup"]
            except Exception:  # noqa: BLE001
                pass
        if reply_markup:
            form["reply_markup"] = _json.dumps(reply_markup)
        r = await self.client.post(self.base + "sendPhoto", data=form, files={"photo": ("screen.jpg", data)}, timeout=60)
        j = r.json()
        if not j.get("ok"):
            raise TGError("sendPhoto", j.get("description", "unknown"), j.get("error_code", 0))
        if p and nav is not None:
            try:
                nav.after("sendPhoto", p, j["result"])
            except Exception:  # noqa: BLE001
                pass
        return j["result"]

    async def call_files(self, method: str, files: dict, http_timeout: float = 90, **params):
        """2.39.0: any method with uploaded files (multipart): params that are dicts / lists go as JSON, as Telegram
        expects (reply_markup, reply_parameters, media for editMessageMedia / sendMediaGroup with attach://)."""
        import json as _json
        form = {k: (_json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v))
                for k, v in params.items() if v is not None}
        if self.perf is not None:
            await self.perf.before_send(method)
        try:
            r = await self.client.post(self.base + method, data=form, files=files, timeout=http_timeout)
            j = r.json()
        except (httpx.HTTPError, ValueError) as e:
            raise TGError(method, f"network error: {type(e).__name__}") from None
        if not j.get("ok"):
            err = TGError(method, j.get("description", "unknown"), j.get("error_code", 0))
            err.retry_after = (j.get("parameters") or {}).get("retry_after", 0)
            raise err
        if self.on_sent and method in SENT_METHODS:
            try:
                self.on_sent(method, {"chat_id": params.get("chat_id"), **{k: v for k, v in params.items() if k != "chat_id"}}, j["result"])
            except Exception:  # noqa: BLE001
                pass
        return j["result"]

    async def download(self, file_id: str) -> bytes:
        info = await self.call("getFile", file_id=file_id)
        r = await self.client.get(
            f"https://api.telegram.org/file/bot{self.token}/{info['file_path']}", timeout=60
        )
        r.raise_for_status()
        return r.content

    async def send_file_path(self, chat_id: int, path: str, caption: str = "", as_video: bool = False):
        """Upload a local file with the plain Bot API (limit: 50MB). Returns the sent message dict."""
        method, field = ("sendVideo", "video") if as_video else ("sendDocument", "document")
        data = {"chat_id": str(chat_id), "caption": caption[:1000]}
        if as_video:
            data["supports_streaming"] = "true"
        with open(path, "rb") as f:
            r = await self.client.post(self.base + method, data=data,
                                       files={field: (os.path.basename(path), f)}, timeout=900)
        j = r.json()
        if not j.get("ok"):
            raise TGError(method, j.get("description", "unknown"), j.get("error_code", 0))
        return j["result"]

    async def send_audio_path(self, chat_id: int, path: str, *, title: str = "", performer: str = "",
                              duration: int = 0, thumb: bytes | None = None, caption: str = "",
                              silent: bool = True) -> dict:
        """Upload a song with its name, artist and cover (what Telegram's player shows). Returns the sent message."""
        data = {"chat_id": str(chat_id), "caption": caption[:1000], "title": title[:120], "performer": performer[:120],
                "disable_notification": "true" if silent else "false"}
        if duration:
            data["duration"] = str(int(duration))
        with open(path, "rb") as f:
            files = {"audio": (os.path.basename(path), f)}
            if thumb:
                files["thumbnail"] = ("cover.jpg", thumb)
            r = await self.client.post(self.base + "sendAudio", data=data, files=files, timeout=600)
        j = r.json()
        if not j.get("ok"):
            raise TGError("sendAudio", j.get("description", "unknown"), j.get("error_code", 0))
        return j["result"]

    async def file_url(self, file_id: str) -> tuple[str, int]:
        """-> (download URL on Telegram's file server, size). Bot API: files up to 20MB. The URL holds the bot
        token, so it is used only by the server and never sent to a browser."""
        info = await self.call("getFile", file_id=file_id)
        return f"https://api.telegram.org/file/bot{self.token}/{info['file_path']}", int(info.get("file_size") or 0)

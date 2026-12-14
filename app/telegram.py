import os

import httpx


SENT_METHODS = {"sendMessage", "sendDocument", "sendVideo", "sendAudio", "sendPhoto", "sendVoice", "sendAnimation",
                "copyMessage", "forwardMessage"}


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

    async def call(self, method: str, http_timeout: float = 30, **params):
        try:
            r = await self.client.post(self.base + method, json=params, timeout=http_timeout)
            data = r.json()
        except (httpx.HTTPError, ValueError) as e:
            raise TGError(method, f"network error: {type(e).__name__}") from None
        if not data.get("ok"):
            err = TGError(method, data.get("description", "unknown error"), data.get("error_code", 0))
            err.retry_after = (data.get("parameters") or {}).get("retry_after", 0)
            raise err
        if self.on_sent and method in SENT_METHODS:
            try:
                self.on_sent(method, params, data["result"])
            except Exception:  # noqa: BLE001 - bookkeeping must never break a send
                pass
        return data["result"]

    async def send_message(self, chat_id: int, text: str, **kw):
        # Telegram caps messages at 4096 chars
        chunks = [text[i:i + 4000] for i in range(0, len(text), 4000)] or [""]
        last = None
        for i, c in enumerate(chunks):
            extra = kw if i == len(chunks) - 1 else {}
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
        if reply_markup:
            form["reply_markup"] = _json.dumps(reply_markup)
        r = await self.client.post(self.base + "sendPhoto", data=form, files={"photo": ("screen.jpg", data)}, timeout=60)
        j = r.json()
        if not j.get("ok"):
            raise TGError("sendPhoto", j.get("description", "unknown"), j.get("error_code", 0))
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

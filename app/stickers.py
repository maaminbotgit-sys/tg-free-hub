"""2.34.0 separator stickers (section 10.5): "עונה 1–30", "סרט 1–15", "חלק 1–6" and "מיוחדים", in the bot's look.

Made once with Pillow (WEBP, 512x512), uploaded with createNewStickerSet (the owner of the set is the main admin: a
sticker set must belong to a user), and kept by label -> file_id. If anything fails, the posts use a text separator
("━━ עונה 2 ━━") and the set is tried again a day later."""
from __future__ import annotations

import io
import json
import logging
import os
import re
import secrets
import time

log = logging.getLogger("stickers")

META = "sep_stickers"
LABELS = [f"עונה {i}" for i in range(1, 31)] + [f"סרט {i}" for i in range(1, 16)] + [f"חלק {i}" for i in range(1, 7)] + ["מיוחדים"]
EMOJI = {"עונה": "📺", "סרט": "🎬", "חלק": "🧩", "מיוחדים": "⭐"}
FONT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web", "fonts", "opensans-he.woff")
HEB = re.compile(r"[\u0590-\u05FF]")


def visual(text: str) -> str:
    """Without a bidi layout engine Pillow draws Hebrew letters left to right: the words are put in visual order by
    hand (Hebrew words reversed, numbers kept, the order of words reversed)."""
    return " ".join(w[::-1] if HEB.search(w) else w for w in reversed(text.split()))


def render(label: str, accent=(242, 181, 74)) -> bytes:
    from PIL import Image, ImageDraw, ImageFont, features
    W = 512
    im = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((16, 136, W - 16, W - 136), radius=64, fill=(18, 22, 31, 255), outline=accent + (255,), width=10)
    d.rounded_rectangle((52, 172, 92, 340), radius=20, fill=accent + (255,))
    raqm = features.check("raqm")
    text = label if raqm else visual(label)
    size = 150 if len(label) <= 7 else 118
    def load(sz):
        try:
            f = ImageFont.truetype(FONT, sz)
            try:
                f.set_variation_by_axes([800, 85])         # the bot's titles: bold, a little condensed
            except Exception:  # noqa: BLE001 - a font without axes
                pass
            return f
        except OSError:
            return ImageFont.load_default()
    font = load(size)
    kw = {"direction": "rtl", "language": "he"} if raqm else {}
    while True:
        box = d.textbbox((0, 0), text, font=font, **kw)
        if box[2] - box[0] <= W - 170 or size <= 60:
            break
        size -= 10
        font = load(size)
    tw, th = box[2] - box[0], box[3] - box[1]
    x = 120 + (W - 160 - tw) / 2 - box[0]
    y = (W - th) / 2 - box[1]
    d.text((x, y), text, font=font, fill=(242, 238, 229, 255), **kw)
    out = io.BytesIO()
    im.save(out, "WEBP", quality=90)
    return out.getvalue()


def emoji_for(label: str) -> str:
    return EMOJI.get(label.split()[0], "📺")


class Stickers:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        self._busy = False

    def ids(self) -> dict[str, str]:
        try:
            return json.loads(self.db.meta_get(META, "") or "{}").get("ids", {})
        except ValueError:
            return {}

    def get(self, label: str) -> str:
        return self.ids().get(label, "")

    async def ensure(self) -> dict[str, str]:
        """The set exists -> label -> file_id. Made once (about a minute: 52 pictures)."""
        have = self.ids()
        if have or self._busy:
            return have
        failed = float(self.db.meta_get(META + "_failed", "0") or 0)
        if time.time() - failed < 86400:
            return {}
        owner = self._owner()
        if not owner:
            return {}
        self._busy = True
        try:
            return await self._create(owner)
        except Exception as e:  # noqa: BLE001 - text separators until tomorrow
            log.warning("separator stickers: %s", e)
            self.db.meta_set(META + "_failed", str(time.time()))
            return {}
        finally:
            self._busy = False

    def _owner(self) -> int:
        rs = getattr(self.hub, "restrict", None)
        uid = rs.main_admin() if rs is not None else 0
        return int(uid or next(iter(sorted(self.hub.s.admin_ids or [])), 0) or 0)

    async def _create(self, owner: int) -> dict[str, str]:
        tg = self.hub.tg
        me = await tg.call("getMe")
        bot = (me or {}).get("username") or ""
        if not bot:
            raise RuntimeError("no bot username")
        name = f"sep{secrets.token_hex(3)}_by_{bot}"
        first, rest = LABELS[:50], LABELS[50:]
        files = {f"s{i}": (f"s{i}.webp", render(lb), "image/webp") for i, lb in enumerate(first)}
        stickers = [{"sticker": f"attach://s{i}", "format": "static", "emoji_list": [emoji_for(lb)]} for i, lb in enumerate(first)]
        await self._post("createNewStickerSet", {"user_id": str(owner), "name": name, "title": "מפרידים · עונות, סרטים, חלקים",
                                                 "stickers": json.dumps(stickers, ensure_ascii=False)}, files)
        for lb in rest:
            await self._post("addStickerToSet", {"user_id": str(owner), "name": name, "sticker": json.dumps(
                {"sticker": "attach://s0", "format": "static", "emoji_list": [emoji_for(lb)]}, ensure_ascii=False)},
                {"s0": ("s0.webp", render(lb), "image/webp")})
        st = await tg.call("getStickerSet", name=name)
        got = [s.get("file_id") for s in (st or {}).get("stickers", [])]
        if len(got) < len(LABELS):
            raise RuntimeError(f"the set has {len(got)} stickers")
        ids = dict(zip(LABELS, got))
        self.db.meta_set(META, json.dumps({"name": name, "owner": owner, "ids": ids}, ensure_ascii=False))
        return ids

    async def _post(self, method: str, data: dict, files: dict) -> dict:
        tg = self.hub.tg
        r = await tg.client.post(tg.base + method, data=data, files=files, timeout=120)
        j = r.json()
        if not j.get("ok"):
            from .telegram import TGError
            raise TGError(method, j.get("description", "unknown"), j.get("error_code", 0))
        return j.get("result")

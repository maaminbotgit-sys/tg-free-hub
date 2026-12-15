"""share_card_image: a picture to share a title (poster, name, year, rating, the bot's name). Pillow only."""
from __future__ import annotations

import io
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

FONT = Path(__file__).resolve().parent.parent.parent / "web" / "fonts" / "opensans-he.woff"
W, H = 1080, 1350


def _font(size: int, bold: bool = False):
    try:
        f = ImageFont.truetype(str(FONT), size)
        if bold:
            try:
                f.set_variation_by_axes([800, 85])
            except Exception:  # noqa: BLE001 - not a variable font build
                pass
        return f
    except OSError:
        return ImageFont.load_default()


def _rtl_kw() -> dict:
    from PIL import features
    return {"direction": "rtl"} if features.check("raqm") else {}


def make_card(title: str, year: int = 0, rating: float = 0, genres: list[str] | None = None,
              poster: bytes | None = None, bot: str = "") -> bytes:
    base = Image.new("RGB", (W, H), (13, 15, 20))
    if poster:
        try:
            p = Image.open(io.BytesIO(poster)).convert("RGB")
            bg = p.resize((W, int(W * p.height / p.width))).filter(ImageFilter.GaussianBlur(40))
            base.paste(bg.crop((0, 0, W, H)) if bg.height >= H else bg.resize((W, H)), (0, 0))
            shade = Image.new("RGBA", (W, H), (8, 10, 14, 170))
            base = Image.alpha_composite(base.convert("RGBA"), shade).convert("RGB")
            ph = min(int(620 * p.height / p.width), H - 90 - 360)
            pw = int(ph * p.width / p.height)
            pp = p.resize((pw, ph))
            mask = Image.new("L", (pw, ph), 0)
            ImageDraw.Draw(mask).rounded_rectangle((0, 0, pw, ph), 28, fill=255)
            base.paste(pp, ((W - pw) // 2, 90), mask)
            top = 90 + ph + 50
        except Exception:  # noqa: BLE001 - a broken image: the card without it
            top = 420
    else:
        top = 420
    d = ImageDraw.Draw(base)
    kw = _rtl_kw()
    tf = _font(76, True)
    line = title.strip()[:40]
    tw = d.textlength(line, font=tf, **kw)
    d.text(((W - tw) / 2, top), line, font=tf, fill=(242, 238, 229), **kw)
    meta = " · ".join(x for x in [str(year) if year else "", f"דירוג {rating:.1f}" if rating else "", *(genres or [])[:2]] if x)
    if meta:
        mf = _font(40)
        mw = d.textlength(meta, font=mf, **kw)
        d.text(((W - mw) / 2, top + 105), meta, font=mf, fill=(161, 169, 184), **kw)
    if bot:
        bf = _font(38)
        txt = f"זמין בבוט \u2066@{bot}\u2069"
        bw = d.textlength(txt, font=bf, **kw)
        d.rounded_rectangle(((W - bw) / 2 - 30, H - 130, (W + bw) / 2 + 30, H - 60), 35, fill=(242, 181, 74))
        d.text(((W - bw) / 2, H - 122), txt, font=bf, fill=(27, 19, 6), **kw)
    out = io.BytesIO()
    base.save(out, "JPEG", quality=88)
    return out.getvalue()

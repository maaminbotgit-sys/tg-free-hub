"""2.40.0 caption_links_clean: a caption keeps its words and loses its links.

* A link (http / https / www. / tg:// / t.me/... / telegram.me/...) or an @username is removed, and only it: the rest of
  the line stays.
* A word that was a hidden link (the movie's name or details as a text_link) stays as plain text: every caption the
  bot writes is plain text without entities, so the link is gone and the words remain.
* An e-mail address (name@host) is not an @username and stays.
"""
from __future__ import annotations

import re

URL = re.compile(r"(?i)(?:\b(?:https?://|www\.|tg://)[^\s<>\"'”»\)\]\}]+|\b(?:t|telegram)\.me/[^\s<>\"'”»\)\]\}]+)")
# 2.51.2: a bare short link without http ("solo.to/natimedia", "bit.ly/x", "linktr.ee/x"): a domain with a path, or a
# short-link domain alone
BARE = re.compile(r"(?i)(?<![\w@./])(?:[a-z0-9][a-z0-9-]{0,40}\.)+(?:(?:com|net|org|io|co|tv|app|il|info|biz|site|xyz|club|"
                  r"online|live)(?=/)|(?:to|ly|me|link|bio|gg|ee|page|cc|su))(?:/[^\s<>\"'”»\)\]\}]*)?(?![\w.])")
MENTION = re.compile(r"(?<![\w@.])@[A-Za-z][A-Za-z0-9_]{3,31}\b")
EMPTY_BRACKETS = re.compile(r"[\(\[\{]\s*[\)\]\}]")
BRIDGE_TAG = re.compile(r"⟦[^⟧]{0,80}⟧")             # the bot's own mark on a bridged file (never shown to people)
LINK_ENTITY_TYPES = {"url", "text_link", "mention", "text_mention",
                     "MessageEntityUrl", "MessageEntityTextUrl", "MessageEntityMention", "MessageEntityMentionName",
                     "InputMessageEntityMentionName"}
EDGE = " \t-–—|•·:>»"


def strip_links(text: str) -> str:
    """The same text without links and @usernames. Lines that only held a link disappear; blank runs shrink to one."""
    if not text:
        return ""
    out: list[str] = []
    for line in str(text).splitlines():
        new = MENTION.sub("", BARE.sub("", URL.sub("", line)))
        if new != line:
            new = EMPTY_BRACKETS.sub("", new)
            new = re.sub(r"[ \t]{2,}", " ", new).strip(EDGE)
            if not any(ch.isalnum() for ch in new):
                continue                       # the line was only a link (and its arrow, emoji or label separator)
        out.append(new.rstrip())
    # at most one empty line in a row, none at the edges
    res: list[str] = []
    for ln in out:
        if not ln.strip() and (not res or not res[-1].strip()):
            continue
        res.append(ln)
    while res and not res[-1].strip():
        res.pop()
    return "\n".join(res).strip()


def entity_type(e) -> str:
    if isinstance(e, dict):
        return str(e.get("type") or "")
    return type(e).__name__


def has_links(text: str, entities=None) -> bool:
    """True when the caption has a visible link, an @username, or a hidden link (an entity)."""
    if text and (URL.search(text) or MENTION.search(text)):
        return True
    return any(entity_type(e) in LINK_ENTITY_TYPES for e in (entities or []))


def clean_for_send(caption: str, fallback: str = "") -> str:
    """The caption the bot sends instead of the original one: without links, or the fallback (the file's name) when
    nothing is left."""
    c = strip_links(BRIDGE_TAG.sub("", caption or ""))
    return (c or strip_links(fallback or "") or (fallback or ""))[:1000]

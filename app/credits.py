"""Credits shown in /about, in the help screen, in the admin app and at /api/credits."""

CREDITS = (
    ("מר ✖️✖️✖️✖️", "תודה מיוחדת"),
    ("Yy15Aa26", "תודה מיוחדת"),
)


def credits_line() -> str:
    return "💙 תודה מיוחדת ל" + " ול".join(name for name, _role in CREDITS)


def credits_text(version: str) -> str:
    lines = [f"ℹ️ TG Free Hub · גרסה {version}", "", "קרדיטים:"]
    lines += [f"• {name}: {role}" for name, role in CREDITS]
    return "\n".join(lines)


def credits_json() -> list[dict]:
    return [{"name": n, "role": r} for n, r in CREDITS]

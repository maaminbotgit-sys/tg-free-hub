"""/askai + a scheduled task: asks the AI (ctx.ai) and, once a day, tells the admins how many files the library has."""

_last = {"day": ""}


async def askai(ctx):
    if not ctx.args.strip():
        return await ctx.reply("שימוש: /askai שאלה")
    try:
        await ctx.reply("🧠 " + await ctx.ai(ctx.args, "ענה בעברית, במשפט או שניים."))
    except RuntimeError as e:
        await ctx.reply(f"⚠️ {e}")


async def daily(ctx):
    import time
    day = time.strftime("%Y-%m-%d")
    if _last["day"] == day:
        return
    _last["day"] = day
    n = len(ctx.search("", 1000))
    await ctx.notify_admins(f"📚 בוקר טוב! בספרייה יש לפחות {n} קבצים.")


def register(api):
    api.command("askai", askai, help="🧠 דוגמה: שאלה ל-AI מתוך תוסף")
    api.every(3600, daily)

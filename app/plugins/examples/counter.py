"""/count: keeps a number for each user in the plugin's own storage (store_get / store_set)."""


async def count(ctx):
    key = f"n:{ctx.user_id}"
    n = int(ctx.store_get(key, 0)) + 1
    ctx.store_set(key, n)
    await ctx.reply(f"🔢 לחצת {n} פעמים. " + ("(איפוס: /count reset)" if n > 1 else ""))
    if ctx.args.strip() == "reset":
        ctx.store_set(key, 0)
        await ctx.reply("🔄 אופס.")


def register(api):
    api.command("count", count, help="🔢 דוגמה: מונה אישי שנשמר")

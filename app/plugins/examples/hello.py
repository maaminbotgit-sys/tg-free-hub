"""/hello: the smallest plugin - a command that answers with buttons, and a button that answers back."""


async def hello(ctx):
    name = ctx.args.strip() or "חבר"
    await ctx.reply(f"👋 שלום {name}!", [[("🎲 מספר מזל", "lucky"), ("📖 המדריך", "https://core.telegram.org/bots")]])


async def on_button(ctx):
    if ctx.data == "lucky":
        import random
        await ctx.reply(f"🍀 המספר שלך: {random.randint(1, 99)}")


def register(api):
    api.command("hello", hello, help="👋 דוגמה: פקודה עם כפתורים")
    api.callback(on_button)

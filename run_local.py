#!/usr/bin/env python3
"""Local CLI-only nyx. No web UI, no temp codes, no PIN.
Shows ASCII banner, reads token from arg/env, logs in,
and only responds to commands from the authenticated user
(or a configured OWNER_ID)."""
from __future__ import annotations
import os
import sys
import asyncio

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "nyx"))

from nyx.cli_ui import BANNER
from nyx.bootstrap import ensure_runtime_files
from nyx.config import ConfigManager, load_env, resolve_path, CONFIG_PATH

async def main():
    print("\n".join(BANNER))
    print("discord self-bot · local CLI\n")

    load_env()
    ensure_runtime_files()
    config = ConfigManager(resolve_path(CONFIG_PATH))
    prefix = config.get().prefix

    token = os.getenv("DISCORD_TOKEN", "").strip()
    if not token and len(sys.argv) > 1:
        token = sys.argv[1].strip()
    if not token:
        print("ERROR: No token provided. Set DISCORD_TOKEN env var or pass as arg.", file=sys.stderr)
        sys.exit(1)

    OWNER_ID = int(os.getenv("NYX_OWNER_ID", "0"))

    import discord
    from discord.ext import commands

    bot = commands.Bot(command_prefix=prefix, help_command=commands.DefaultHelpCommand())

    def is_owner(ctx: commands.Context) -> bool:
        if OWNER_ID == 0:
            return ctx.author == bot.user
        return ctx.author.id == OWNER_ID

    bot.add_check(is_owner)

    from nyx.bot.cogs.core import Core
    from nyx.bot.cogs.media import Media
    from nyx.bot.cogs.productivity import Productivity
    from nyx.bot.cogs.automation import Automation

    for cog in (Core, Media, Productivity, Automation):
        try:
            await bot.add_cog(cog(bot))
        except Exception as e:
            print(f"Failed to load cog {cog.__name__}: {e}", file=sys.stderr)

    print("Logging in ...", file=sys.stderr)
    try:
        await bot.start(token)
    except Exception as e:
        print(f"Bot crashed: {e}", file=sys.stderr)
        sys.exit(1)

if __name__ == "__main__":
    asyncio.run(main())

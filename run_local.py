#!/usr/bin/env python3
"""Local CLI-only nyx. No web UI, no temp codes, no PIN.
Shows ASCII banner, prompts for token, logs in, and only
responds to commands from the authenticated user (or a
configured OWNER_ID)."""
from __future__ import annotations
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "nyx"))

from nyx.cli_ui import BANNER
from nyx.bootstrap import ensure_runtime_files
from nyx.config import ConfigManager, load_env, resolve_path, CONFIG_PATH

# ---------------------------------------------------------------------------
# 1. Show banner
# ---------------------------------------------------------------------------
print("\n".join(BANNER))
print("discord self-bot · local CLI\n")

# ---------------------------------------------------------------------------
# 2. Load env and config
# ---------------------------------------------------------------------------
load_env()
ensure_runtime_files()
config = ConfigManager(resolve_path(CONFIG_PATH))
prefix = config.get().prefix

# ---------------------------------------------------------------------------
# 3. Prompt for token
# ---------------------------------------------------------------------------
token = os.getenv("DISCORD_TOKEN", "").strip()
if not token:
    token = input("Enter your Discord token: ").strip()
    if token:
        os.environ["DISCORD_TOKEN"] = token

# ---------------------------------------------------------------------------
# 4. Determine owner ID
# ---------------------------------------------------------------------------
OWNER_ID = int(os.getenv("NYX_OWNER_ID", "0"))
if OWNER_ID == 0:
    owner_input = input("Enter owner user ID (leave blank to allow only the logged-in account): ").strip()
    if owner_input:
        OWNER_ID = int(owner_input)

# ---------------------------------------------------------------------------
# 5. Build bot with owner-only check
# ---------------------------------------------------------------------------
import discord
from discord.ext import commands

bot = commands.Bot(command_prefix=prefix, help_command=None)

def is_owner(ctx: commands.Context) -> bool:
    if OWNER_ID == 0:
        return ctx.author == bot.user
    return ctx.author.id == OWNER_ID

bot.add_check(is_owner)

# ---------------------------------------------------------------------------
# 6. Load cogs
# ---------------------------------------------------------------------------
from nyx.bot.cogs.core import Core
from nyx.bot.cogs.media import Media
from nyx.bot.cogs.productivity import Productivity
from nyx.bot.cogs.automation import Automation

for cog in (Core, Media, Productivity, Automation):
    try:
        bot.add_cog(cog(bot))
    except Exception as e:
        print(f"Failed to load cog {cog.__name__}: {e}", file=sys.stderr)

# ---------------------------------------------------------------------------
# 7. Run
# ---------------------------------------------------------------------------
if token:
    try:
        bot.run(token)
    except Exception as e:
        print(f"Bot failed to start: {e}", file=sys.stderr)
        sys.exit(1)
else:
    print("No token provided. Exiting.", file=sys.stderr)
    sys.exit(1)

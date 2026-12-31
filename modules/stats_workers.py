"""Global and guild counts for the stats command."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import datetime

from peewee import fn

from modules import models


_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='polybot-stats')


def load_stats(guild_id: int, today: datetime.date) -> tuple[tuple[int, int], ...]:
    """Return pairs of global and local counts in display order."""
    game = models.Game
    local = game.guild_id == guild_id
    recent = [game.date > today - datetime.timedelta(days=n) for n in (90, 30, 7)]
    started = game.is_pending == False
    filters = [
        game.is_completed == True,
        started & (game.is_completed == False),
        *(started & window for window in recent),
    ]

    def counts(field, conditions):
        for condition in conditions:
            yield fn.COUNT(field).filter(condition)
            yield fn.COUNT(field).filter(condition & local)

    with models.db.connection_context():
        games = game.select(*counts(game.id, filters)).tuples().get()
        # Participants include pending games and count a member only once
        # globally, even if they have played in multiple guilds.
        member = models.Player.discord_member.distinct()
        participants = (
            models.Lineup.select(*counts(member, recent))
            .join(game)
            .join_from(models.Lineup, models.Player)
            .where(recent[0])
            .tuples().get()
        )
    values = games + participants
    return tuple(zip(values[::2], values[1::2]))


async def run_stats(guild_id: int):
    return await asyncio.get_running_loop().run_in_executor(
        _executor, load_stats, guild_id, datetime.date.today()
    )

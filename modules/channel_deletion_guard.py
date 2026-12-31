"""Fresh database checks for destructive Discord operations under a game lock."""

import asyncio
import datetime

from modules import models


def _eligible(game, completed_ts, now):
    if game is None or game.league_season:
        return False
    if completed_ts is None:  # unstart
        if not game.is_pending or game.is_completed or game.is_confirmed:
            return False
    elif (
        game.is_pending or not game.is_completed or not game.is_confirmed
        or game.completed_ts != completed_ts
        or not now - datetime.timedelta(days=14) < completed_ts < now - datetime.timedelta(days=1)
    ):
        return False
    notes = (game.notes or '').upper()
    return not (
        'NOVA RED' in notes and 'NOVA BLUE' in notes and game.completed_ts
        and game.completed_ts > now - datetime.timedelta(days=4)
    )


def _validate(game_id, guild_id, side_id, channel_id, target_guild_id, completed_ts):
    with models.db.connection_context():
        game = models.Game.get_or_none(
            (models.Game.id == game_id) & (models.Game.guild_id == guild_id)
        )
        if not _eligible(game, completed_ts, datetime.datetime.now()):
            return False
        # Discord IDs are global. Reject ambiguous references across all guilds.
        games = list(models.Game.select(models.Game.id).where(
            models.Game.game_chan == channel_id
        ).limit(2).tuples())
        sides = list(models.GameSide.select(
            models.GameSide.id, models.GameSide.game,
            models.GameSide.team_chan_external_server,
        ).where(models.GameSide.team_chan == channel_id).limit(2).tuples())
        if side_id is None:
            return not sides and games == [(game_id,)] and target_guild_id == guild_id
        return (
            not games and len(sides) == 1 and sides[0][:2] == (side_id, game_id)
            and (sides[0][2] or guild_id) == target_guild_id
        )


async def validate(*, game_id, guild_id, side_id, channel_id, target_guild_id, completed_ts):
    return await asyncio.to_thread(
        _validate, game_id, guild_id, side_id, channel_id, target_guild_id, completed_ts,
    )


async def finish_deletion(operation):
    """Keep the game locked through reconciliation even if the caller cancels."""
    task = asyncio.create_task(operation)
    cancellation = None
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as exc:
            cancellation = exc
        except Exception:
            break
    result = task.result()
    if cancellation is not None:
        raise cancellation
    return result

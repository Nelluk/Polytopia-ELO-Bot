"""Read-only MVP leaderboard for one league tier, or for rookies."""

from __future__ import annotations

import asyncio
import logging
import math
from fractions import Fraction

import discord
import peewee
from peewee import Case, fn

from modules import league_season, models

logger = logging.getLogger(__name__)

# Command argument -> game.league_tier. Rookie spans every tier.
CATEGORIES = {
    'plat': 1, 'gold': 2, 'silver': 3, 'bronze': 4, 'copper': 5, 'rookie': None,
}
EXCLUDED_PLAYER_IDS = (5216, 53285)  # Statbot, Dyno
MIN_GAMES = 3
LIMIT = 10
NAME_WIDTH = 20
FORMULA_NOTE = (
    'NOTE: this ranking is computed using the new MVP formula introduced '
    'from S23 onwards'
)
FORMULA_SUMMARY = (
    f'CRITERIA: Must have {MIN_GAMES}+ games, then ranked by wins minus losses, '
    'then higher opponent Elo, then lower teammate Elo.'
)


def usage(prefix: str) -> str:
    return f'Usage: `{prefix}mvp [season] {" | ".join(CATEGORIES)}`'


def parse_arguments(argument: str) -> tuple[int | None, str] | None:
    """Read ``[season] category`` in either order, or None if invalid."""

    words = str(argument or '').casefold().split()
    seasons = [w for w in words if w.isdecimal() and 1 <= int(w) <= 32767]
    categories = [w for w in words if w in CATEGORIES]
    if (
        len(categories) != 1 or len(seasons) > 1
        or len(seasons) + len(categories) != len(words)
    ):
        return None
    return (int(seasons[0]) if seasons else None), categories[0]


def _team_name():
    """A side's team name without "The ", used to match Elo to a record."""

    return fn.REPLACE(models.GameSide.sidename, 'The ', '')


def _season_filter(guild_id: int, season: int):
    return (
        (models.Game.guild_id == int(guild_id))
        & (models.Game.league_season == int(season))
    )


def _record_rows(guild_id: int, season: int) -> list[dict]:
    """Games, wins, losses and incomplete games per player, team and tier."""

    game, side, member = models.Game, models.GameSide, models.SquadMember
    team = _team_name()

    def count_if(condition):
        return fn.SUM(Case(None, [(condition, 1)], 0))

    return list(
        game.select(
            member.player.alias('player_id'),
            models.Player.name.alias('name'),
            team.alias('team'),
            game.league_tier.alias('tier'),
            fn.COUNT(side.id).alias('games'),
            count_if(game.winner == side.id).alias('wins'),
            count_if(game.winner != side.id).alias('losses'),
            count_if(game.is_completed == False).alias('incomplete'),
        )
        .join(side, on=(side.game == game.id))
        .join(member, on=(member.squad == side.squad))
        .join(models.Player, on=(member.player == models.Player.id))
        .where(_season_filter(guild_id, season))
        .group_by(member.player, models.Player.name, team, game.league_tier)
        .dicts()
    )


def _average_elos(guild_id: int, season: int, *, opponents: bool) -> dict:
    """Map (player, team, tier) to the average teammate or opponent Elo.

    Elo is averaged within each game first, then across the games.
    """

    game, side = models.Game, models.GameSide
    mine, other = models.Lineup.alias('mine'), models.Lineup.alias('other')
    team = _team_name()
    if opponents:
        pairing = (mine.game == other.game) & (mine.gameside != other.gameside)
        rated = other.elo_after_game_moonrise.is_null(False)
    else:
        pairing = (mine.gameside == other.gameside) & (mine.player != other.player)
        rated = (
            other.elo_after_game_moonrise.is_null(False)
            & mine.elo_after_game_moonrise.is_null(False)
        )
    # Sum and count, not AVG, so that averages and ties stay exact.
    rows = (
        mine.select(
            mine.player.alias('player_id'),
            team.alias('team'),
            game.league_tier.alias('tier'),
            fn.SUM(other.elo_after_game_moonrise).coerce(False).alias('total'),
            fn.COUNT(other.id).alias('count'),
        )
        .join(other, on=pairing)
        .join_from(mine, side, on=(mine.gameside == side.id))
        .join_from(mine, game, on=(mine.game == game.id))
        .where(_season_filter(guild_id, season) & rated)
        .group_by(mine.game, mine.player, team, game.league_tier)
        .tuples()
    )
    per_game: dict = {}
    for player_id, team_name, tier, total, count in rows:
        per_game.setdefault((player_id, team_name, tier), []).append(
            Fraction(int(total), int(count))
        )
    return {key: sum(values) / len(values) for key, values in per_game.items()}


def _veterans(guild_id: int, season: int) -> set[int]:
    """Players with a game in any earlier season."""

    # Lineup, not squad membership: 1v1 sides have no squad.
    game, lineup = models.Game, models.Lineup
    query = (
        lineup.select(lineup.player)
        .join(game, on=(lineup.game == game.id))
        .where((game.guild_id == int(guild_id)) & (game.league_season < int(season)))
        .distinct()
        .tuples()
    )
    return {player_id for (player_id,) in query}


def load_mvp(
    guild_id: int, category: str, season: int | None = None
) -> tuple[int | None, list[dict]]:
    """Return (season, top players); the season defaults to the latest one."""

    tier = CATEGORIES[category]
    with models.db.connection_context():
        season = season or (
            models.Game.select(fn.MAX(models.Game.league_season))
            .where(models.Game.guild_id == int(guild_id))
            .scalar()
        )
        if season is None:
            return None, []
        records = _record_rows(guild_id, season)
        opponent_elo = _average_elos(guild_id, season, opponents=True)
        team_elo = _average_elos(guild_id, season, opponents=False)
        veterans = _veterans(guild_id, season) if tier is None else set()

    players = []
    for row in records:
        key = (row['player_id'], row['team'], row['tier'])
        if (
            row['player_id'] in EXCLUDED_PLAYER_IDS
            or row['tier'] is None
            or (tier is not None and row['tier'] != tier)
            or (tier is None and row['player_id'] in veterans)
        ):
            continue
        players.append({
            **row,
            'opponent_elo': opponent_elo.get(key),
            'team_elo': team_elo.get(key),
        })
    players.sort(key=lambda p: (
        p['games'] < MIN_GAMES,
        p['losses'] - p['wins'],
        # A player with no rated game has no Elo, and loses that tie-break.
        math.inf if p['opponent_elo'] is None else -p['opponent_elo'],
        math.inf if p['team_elo'] is None else p['team_elo'],
        str(p['name']).casefold(),  # only so that full ties keep one order
    ))
    return int(season), players[:LIMIT]


def _round(value: Fraction) -> int:
    return math.floor(value + Fraction(1, 2))  # half up, like PostgreSQL


def _elo_text(value: Fraction | None) -> str:
    return '-' if value is None else str(_round(value))


def message(category: str, season: int | None, players: list[dict]) -> str:
    if season is None:
        return 'No league season data was found.'
    title = f'S{season} MVP ranking - {category.title()}'
    if not players:
        return f'No players to show for {title}.'
    lines = [f' #  {"Player":<{NAME_WIDTH}}  {"W-L-I":<6}   Opp  Team']
    for rank, p in enumerate(players, 1):
        # A backtick or line break in a name must not end the code block.
        name = ' '.join(str(p['name']).replace('`', "'").split())[:NAME_WIDTH]
        record = f'{p["wins"]}-{p["losses"]}-{p["incomplete"]}'
        lines.append(
            f'{rank:>2}  {name:<{NAME_WIDTH}}  {record:<6}  '
            f'{_elo_text(p["opponent_elo"]):>4}  {_elo_text(p["team_elo"]):>4}'
        )
    table = '\n'.join(lines)
    return f'**{title}**\n```\n{table}\n```\n\n{FORMULA_NOTE}\n{FORMULA_SUMMARY}'


async def run_prefix(ctx, argument: str) -> None:
    error = league_season.native_access_error(
        ctx.author, ctx.guild.id, ctx.channel.id
    )
    if error:
        return await ctx.send(error)
    parsed = parse_arguments(argument)
    if parsed is None:
        return await ctx.send(usage(ctx.prefix))
    season, category = parsed
    async with ctx.typing():
        try:
            season, players = await asyncio.to_thread(
                load_mvp, ctx.guild.id, category, season
            )
        except peewee.PeeweeException:
            logger.exception('MVP leaderboard database failure')
            return await ctx.send('That leaderboard could not be loaded.')
    await ctx.send(
        message(category, season, players),
        allowed_mentions=discord.AllowedMentions.none(),
    )

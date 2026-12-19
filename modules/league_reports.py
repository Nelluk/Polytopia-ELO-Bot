"""Read-only league reports: tier head-to-head grid."""

from __future__ import annotations

import asyncio
import io
import logging

import discord
import peewee
from peewee import Case, fn

import settings
from modules import interaction_lifecycle, league_season, models

logger = logging.getLogger(__name__)

MAX_TEAMS = 24  # keeps the image near the ELO graphs' 1200px width


class ReportError(Exception):
    """A user-facing problem (bad input or no data)."""


def resolve_tier(text: str) -> tuple[int, str]:
    """Match a tier number, name, or unique name prefix to (number, name)."""

    needle = str(text or '').strip().casefold()
    tiers = [(int(tier[0]), str(tier[1])) for tier in settings.league_tiers]
    if needle.isdigit():
        matches = [tier for tier in tiers if tier[0] == int(needle)]
    elif needle:
        matches = [tier for tier in tiers if tier[1].casefold() == needle] or [
            tier for tier in tiers if tier[1].casefold().startswith(needle)
        ]
    else:
        matches = []
    if len(matches) != 1:
        raise ReportError(
            f'Unknown tier "{text}". Available: '
            f'{", ".join(name for _, name in tiers)}.'
        )
    return matches[0]


# --- Tier head-to-head grid -------------------------------------------------

def _pair_rows(guild_id: int, season: int, tier_number: int) -> list[dict]:
    """Wins and completed games for each ordered pair of teams in a tier."""

    row_side = models.GameSide.alias('row_side')
    column_side = models.GameSide.alias('column_side')
    games = fn.SUM(Case(None, [(models.Game.is_confirmed, 1)], 0))
    wins = fn.SUM(Case(
        None,
        [(models.Game.is_confirmed & (row_side.id == models.Game.winner), 1)],
        0,
    ))
    return list(
        models.Game.select(
            row_side.team.alias('row_team'),
            column_side.team.alias('column_team'),
            wins.alias('wins'),
            games.alias('games'),
        )
        .join(row_side, on=(row_side.game == models.Game.id))
        .join_from(
            models.Game, column_side, on=(column_side.game == models.Game.id)
        )
        .where(
            (models.Game.guild_id == int(guild_id))
            & (models.Game.league_tier == int(tier_number))
            & (models.Game.league_season == int(season))
            & (models.Game.is_pending == False)
            & row_side.team.is_null(False)
            & column_side.team.is_null(False)
            & (row_side.team != column_side.team)
        )
        .group_by(row_side.team, column_side.team)
        .dicts()
    )


def render_grid(title: str, band: int, names, cells) -> bytes:
    """Render a heatmap PNG. ``names`` is ordered; ``cells`` maps (row, col)
    positions to (wins, games)."""

    import numpy as np
    from matplotlib.colors import LinearSegmentedColormap
    from matplotlib.figure import Figure

    count = len(names)
    margin = np.full((count, count), np.nan)
    for (row, column), (wins, games) in cells.items():
        if games:
            margin[row, column] = 2 * wins - games
    cmap = LinearSegmentedColormap.from_list(
        'pale_blue_orange', ['#f2b88a', '#f7f7f7', '#8fc1e3']
    )  # colour-blind safe: orange = behind, blue = ahead
    cmap.set_bad('#e6e6e6')  # never played / diagonal
    side = 0.7 * count + 1.5  # compact cells; saved with tight margins below
    figure = Figure(figsize=(side, side))  # default 100 dpi, like the ELO graphs
    axis = figure.add_subplot()
    axis.imshow(
        np.ma.masked_invalid(margin), cmap=cmap, vmin=-band, vmax=band
    )
    axis.set_xticks(range(count), labels=names, rotation=45, ha='left')
    axis.set_yticks(range(count), labels=names)
    axis.xaxis.tick_top()
    axis.tick_params(length=0)
    # Light grey border around every cell (including unplayed ones).
    axis.set_xticks([x - 0.5 for x in range(count + 1)], minor=True)
    axis.set_yticks([y - 0.5 for y in range(count + 1)], minor=True)
    axis.grid(which='minor', color='#c8c8c8', linewidth=1)
    axis.tick_params(which='minor', length=0)
    for spine in axis.spines.values():
        spine.set_color('#c8c8c8')
    for (row, column), (wins, games) in cells.items():
        if games:
            axis.text(
                column, row, f'{wins}/{games}', ha='center', va='center',
                color='black',
            )
    # Clear the 45-degree column labels, whose height grows with name length.
    axis.set_title(
        title, fontsize=16, pad=4.2 * max(len(str(name)) for name in names) + 14
    )
    output = io.BytesIO()
    figure.savefig(output, format='png', bbox_inches='tight', pad_inches=0.15)
    return output.getvalue()


def _tiergrid_png(guild_id: int, season: int, tier_number: int, title: str) -> bytes:
    with models.db.connection_context():
        pairs = _pair_rows(guild_id, season, tier_number)
        team_ids = {
            int(pair[key]) for pair in pairs for key in ('row_team', 'column_team')
        }
        names = {
            team.id: team.name
            for team in models.Team.select(models.Team.id, models.Team.name)
            .where(models.Team.id.in_(list(team_ids)))
        } if team_ids else {}
    if not pairs:
        raise ReportError(f'No league games were found for {title}.')
    if len(team_ids) > MAX_TEAMS:
        raise ReportError('That tier has too many teams to draw.')
    # Standings-like order: most wins, then fewest losses, then name.
    totals = {team_id: [0, 0] for team_id in team_ids}
    for pair in pairs:
        totals[int(pair['row_team'])][0] += int(pair['wins'] or 0)
        totals[int(pair['row_team'])][1] += int(pair['games'] or 0)
    order = sorted(
        team_ids,
        key=lambda team_id: (
            -totals[team_id][0],
            totals[team_id][1] - totals[team_id][0],
            str(names.get(team_id, '')).casefold(),
        ),
    )
    position = {team_id: index for index, team_id in enumerate(order)}
    cells = {
        (position[int(pair['row_team'])], position[int(pair['column_team'])]): (
            int(pair['wins'] or 0), int(pair['games'] or 0),
        )
        for pair in pairs
    }
    # Platinum plays 3 games per pairing, every other tier plays 2.
    band = 3 if tier_number == 1 else 2
    return render_grid(
        title, band, [str(names.get(team_id, team_id)) for team_id in order], cells
    )


async def tiergrid_report(season: int, tier_text: str, guild_id: int):
    tier_number, tier_name = resolve_tier(tier_text)
    title = f'Season {int(season)} {tier_name}'
    png = await asyncio.to_thread(
        _tiergrid_png, guild_id, season, tier_number, title
    )
    return f'**{title}**', discord.File(io.BytesIO(png), filename='tiergrid.png')


# --- Command plumbing shared by the slash and prefix commands ---------------

async def run_slash(interaction: discord.Interaction, make_report) -> None:
    """Run ``make_report() -> (content, file | None)`` for a slash command."""

    error = (
        'This command requires a server.' if interaction.guild is None
        else league_season.native_access_error(
            interaction.user, interaction.guild.id, interaction.channel_id
        )
    )
    if error:
        return await interaction.response.send_message(error, ephemeral=True)
    await interaction.response.defer(ephemeral=True)
    try:
        content, file = await make_report()
        await interaction_lifecycle.public_interaction_sender(interaction)(
            content, **({'file': file} if file else {})
        )
    except ReportError as exc:
        await interaction.followup.send(str(exc), ephemeral=True)
    except Exception:
        logger.exception('League report failed')
        await interaction.followup.send(
            'That report could not be completed.', ephemeral=True
        )


async def run_prefix(ctx, make_report) -> None:
    """Run ``make_report() -> (content, file | None)`` for a prefix command."""

    error = league_season.native_access_error(
        ctx.author, ctx.guild.id, ctx.channel.id
    )
    if error:
        return await ctx.send(error)
    async with ctx.typing():
        try:
            content, file = await make_report()
        except ReportError as exc:
            return await ctx.send(str(exc))
        except peewee.PeeweeException:
            logger.exception('League report database failure')
            return await ctx.send('That report could not be loaded.')
        await ctx.send(content, file=file)

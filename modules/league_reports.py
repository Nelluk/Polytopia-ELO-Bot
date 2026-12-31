"""Read-only league reports: tier head-to-head grid and FAT price rankings."""

from __future__ import annotations

import asyncio
import io
import logging

import discord
import peewee
from discord.ext import commands
from peewee import Case, fn

import settings
from modules import (
    interaction_bans, interaction_lifecycle, league_season, league_trade_price,
    leaderboard_views, models, utilities,
)

logger = logging.getLogger(__name__)

MAX_TEAMS = 24  # keeps the image near the ELO graphs' 1200px width
FAT_PAGE_SIZE = 10  # same page size as $lb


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


# --- FAT (trade) price rankings ----------------------------------------------

def _season_rows(guild_id: int, first_season: int, last_season: int) -> list[dict]:
    """One row per player, season and tier: games, record and open games."""

    completed = (models.Game.is_completed == True) & (models.Game.is_confirmed == True)
    won = completed & (models.Lineup.gameside == models.Game.winner)
    return list(
        models.Lineup.select(
            models.Lineup.player.alias('player'),
            models.Game.league_season.alias('season'),
            models.Game.league_tier.alias('tier'),
            fn.COUNT(models.Lineup.id).alias('assigned'),
            fn.SUM(Case(None, [(completed, 1)], 0)).alias('games'),
            fn.SUM(Case(None, [(won, 1)], 0)).alias('wins'),
            fn.SUM(Case(None, [(models.Game.is_confirmed == False, 1)], 0)).alias('unconfirmed'),
        )
        .join(models.Game)
        .where(
            (models.Game.guild_id == int(guild_id))
            & models.Game.league_season.between(first_season, last_season)
        )
        .group_by(
            models.Lineup.player, models.Game.league_season, models.Game.league_tier
        )
        .dicts()
    )


def _player_price(seasons: dict, latest: int, explicit: bool, leadership: bool):
    """Return (price, {game tier: [wins, losses]}, ending season), or None.

    None means the player has no games in the window.

    The price matches ``/league roster price``; the record covers the same
    games, split by the tier each was played in.

    ``seasons`` maps season number to that player's ``_season_rows`` rows.
    Without an explicit season, a player with an unconfirmed game in the latest
    season is priced on the window ending one season earlier.
    """

    ending = latest
    if not explicit and any(row['unconfirmed'] for row in seasons.get(latest, ())):
        ending -= 1
    record = []
    by_tier: dict = {}
    for season in range(ending - 2, ending + 1):
        rows = seasons.get(season, ())
        tier = models.trade_price_tier(
            (row['tier'], row['assigned']) for row in rows
        )
        games = sum(int(row['games'] or 0) for row in rows)
        if tier and games:
            wins = sum(int(row['wins'] or 0) for row in rows)
            record.append((int(tier), games, wins))
            for row in rows:
                if row['games']:
                    totals = by_tier.setdefault(row['tier'], [0, 0])
                    totals[0] += int(row['wins'] or 0)
                    totals[1] += int(row['games']) - int(row['wins'] or 0)
        else:
            record.append((None, 0, 0))
    if not any(games for _, games, _ in record):
        return None
    return utilities.trade_price_formula(record, leadership), by_tier, ending


def _fat_prices(guild_id: int, season: int | None, members: dict):
    """Return (latest season, players sorted by price).

    ``members`` maps the Discord ID of each current non-bot server member to
    whether they get the leadership adjustment.
    """

    with models.db.connection_context():
        latest = season or (
            models.Game.select(fn.MAX(models.Game.league_season))
            .where(models.Game.guild_id == int(guild_id))
            .scalar()
        )
        if not latest:
            raise ReportError('No league season data was found.')
        # One extra season for players who step back because of an open game.
        history: dict = {}
        for row in _season_rows(guild_id, latest - (2 if season else 3), latest):
            history.setdefault(row['player'], {}).setdefault(row['season'], []).append(row)
        players = list(
            models.Player.select(
                models.Player.id,
                models.Player.name,
                models.DiscordMember.discord_id,
                models.Team.name.alias('team'),
                models.Team.emoji.alias('team_emoji'),
                models.Team.is_hidden,
                models.Team.is_archived,
                models.House.name.alias('house'),
                models.House.emoji.alias('house_emoji'),
            )
            .join(models.DiscordMember)
            .join_from(models.Player, models.Team, peewee.JOIN.LEFT_OUTER)
            .join_from(models.Team, models.House, peewee.JOIN.LEFT_OUTER)
            .where(
                (models.Player.guild_id == int(guild_id))
                & models.Player.id.in_(list(history))
            )
            .dicts()
        ) if history else []

    priced = []
    for player in players:
        discord_id = int(player['discord_id'])
        if discord_id not in members:
            continue
        priced_record = _player_price(
            history[player['id']], int(latest), season is not None, members[discord_id]
        )
        if priced_record is None:
            continue
        price, by_tier, ending = priced_record
        active_team = not (player['is_hidden'] or player['is_archived'])
        priced.append({
            'name': str(player['name'] or discord_id),
            'team': player['team'] if active_team else None,
            'house': player['house'] if active_team else None,
            'team_emoji': (player['team_emoji'] or '') if active_team else '',
            'house_emoji': (player['house_emoji'] or '') if active_team else '',
            'price': price,
            'record': by_tier,
            # Set only when an open game moved this player's window back.
            'window': (
                f'S{ending - 2}-{ending}'
                if season is None and ending != latest else None
            ),
        })
    if not priced:
        raise ReportError('No players have games in that three-season window.')
    priced.sort(key=lambda p: (-p['price'], p['name'].casefold()))
    return int(latest), priced


def _entry(
    rank: int, emoji: str, name: str, *details: str, extra=()
) -> tuple[str, str]:
    """One embed field, laid out like a ``$lb`` row, plus any ``extra`` lines."""

    prefix = f'{emoji} ' if emoji else ''
    lines = [(chr(160) * 4).join(details), *extra]
    return f'{rank:>3}. {prefix}{name}', '\n'.join(f'`{line}`' for line in lines)


def _house_label(house) -> str:
    return f'House {house}' if house else 'No House'


def _total_details(total: int, count: int) -> tuple[str, str, str]:
    return f'FAT {total}', f'Players {count}', f'FAT/Player {total / count:.1f}'


def _record_lines(by_tier: dict, per_line: int = 3) -> list[str]:
    """For example ``[PLAT 10-2, GOLD 3-1]``, highest tier first."""

    names = {int(number): str(name) for number, name in settings.league_tiers}
    parts = []
    for tier, (wins, losses) in sorted(
        by_tier.items(), key=lambda item: (item[0] is None, item[0] or 0)
    ):
        name = names.get(tier, 'Other').upper().replace('PLATINUM', 'PLAT')
        parts.append(f'{name} {wins}-{losses}')
    lines = [
        ', '.join(parts[start:start + per_line])
        for start in range(0, len(parts), per_line)
    ]
    if lines:  # one pair of brackets around the whole record
        lines[0] = f'[{lines[0]}'
        lines[-1] = f'{lines[-1]}]'
    return lines


def fat_player_entries(
    players: list[dict], records: bool = True
) -> list[tuple[str, str]]:
    return [
        _entry(
            rank, p['team_emoji'],
            f'{p["name"]} ({_house_label(p["house"])})',
            f'FAT {p["price"]}' + (f' ({p["window"]})' if p.get('window') else ''),
            *([', '.join(_record_lines(p['record'], per_line=7))] if records else []),
        )
        for rank, p in enumerate(players, 1)
    ]


def _fat_totals(players: list[dict], key, group: str) -> list[tuple]:
    """(key, total, player count, summed record) for players with a ``group``."""

    totals: dict = {}
    for p in players:
        if p[group]:
            entry = totals.setdefault(key(p), [0, 0, {}])
            entry[0] += p['price']
            entry[1] += 1
            for tier, (wins, losses) in p['record'].items():
                record = entry[2].setdefault(tier, [0, 0])
                record[0] += wins
                record[1] += losses
    if not totals:
        raise ReportError(f'No priced players are in a {group}.')
    return sorted(
        ((name, *entry) for name, entry in totals.items()),
        key=lambda row: (-row[1], row[0]),
    )


def fat_house_entries(
    players: list[dict], records: bool = False
) -> list[tuple[str, str]]:
    rows = _fat_totals(
        players, lambda p: (p['house'], p['house_emoji']), 'house'
    )
    return [
        _entry(
            rank, emoji, house, *_total_details(total, count),
            extra=_record_lines(record) if records else (),
        )
        for rank, ((house, emoji), total, count, record) in enumerate(rows, 1)
    ]


def fat_team_entries(
    players: list[dict], records: bool = False
) -> list[tuple[str, str]]:
    rows = _fat_totals(
        players, lambda p: (p['team'], p['house'], p['team_emoji']), 'team'
    )
    return [
        _entry(
            rank, emoji, f'{team} ({_house_label(house)})',
            *_total_details(total, count),
            extra=_record_lines(record) if records else (),
        )
        for rank, ((team, house, emoji), total, count, record) in enumerate(rows, 1)
    ]


def fat_page_embed(title: str, entries, page_index: int) -> discord.Embed:
    """One slash-command page, matching the slash leaderboard embeds."""

    start = page_index * FAT_PAGE_SIZE
    rows = entries[start:start + FAT_PAGE_SIZE]
    embed = discord.Embed(title=title)
    for name, value in rows:
        embed.add_field(name=name[:256], value=value[:1024], inline=False)
    pages = -(-len(entries) // FAT_PAGE_SIZE)
    embed.set_footer(
        text=(
            f'Page {page_index + 1} of {pages}'
            f' • showing {start + 1}-{start + len(rows)} of {len(entries)}'
        )
    )
    return embed


def member_adjustments(guild) -> dict:
    """Snapshot current non-bot members on the event loop."""

    return {
        int(member.id): any(
            role.name in league_trade_price.LEADERSHIP_ROLES for role in member.roles
        )
        for member in guild.members
        if not member.bot
    }


# kind: heading, what is counted, entry builder, season records shown by default
_FAT_REPORTS = {
    'players': ('FAT Price Leaderboard', 'ranked players', fat_player_entries, True),
    'houses': ('FAT Value by House', 'Houses', fat_house_entries, False),
    'teams': ('FAT Value by Team', 'teams', fat_team_entries, False),
}


def parse_fat_filters(filters: str) -> tuple[int | None, bool | None]:
    """Read ``[season] [record|norecord]``, in either order."""

    season = records = None
    for word in str(filters or '').casefold().split():
        if word.isdecimal() and 1 <= int(word) <= 32767:
            season = int(word)
        elif word in ('record', 'records'):
            records = True
        elif word in ('norecord', 'norecords'):
            records = False
        else:
            raise ReportError(
                'Use a season number, `record` or `norecord`, for example '
                '`22 record`.'
            )
    return season, records


async def fat_report(
    kind: str, guild, season: int | None = None, records: bool | None = None
):
    """Return (embed title, [(field name, field value)]) for one ranking."""

    heading, unit, build, default_records = _FAT_REPORTS[kind]
    members = member_adjustments(guild)
    latest, players = await asyncio.to_thread(_fat_prices, guild.id, season, members)
    entries = build(players, default_records if records is None else records)
    title = f'**{heading} (Seasons {latest - 2}-{latest})**\n{len(entries)} {unit}'
    if any(p['window'] for p in players):
        title += (
            f'\nPlayers with an open S{latest} game are priced on '
            f'S{latest - 3}-{latest - 1}'
        )
    return title, entries


async def run_fat_prefix(bot, ctx, kind: str, filters: str = '') -> None:
    """Page a FAT ranking with reactions, the way ``$lb`` does."""

    error = league_season.native_access_error(
        ctx.author, ctx.guild.id, ctx.channel.id
    )
    if error:
        return await ctx.send(error)
    async with ctx.typing():
        try:
            season, records = parse_fat_filters(filters)
            title, entries = await fat_report(kind, ctx.guild, season, records)
        except ReportError as exc:
            return await ctx.send(str(exc))
        except peewee.PeeweeException:
            logger.exception('FAT report database failure')
            return await ctx.send('That report could not be loaded.')
    await utilities.paginate(
        bot, ctx, title=title, message_list=entries,
        page_start=0, page_end=FAT_PAGE_SIZE, page_size=FAT_PAGE_SIZE,
    )


async def run_fat_slash(
    interaction: discord.Interaction, command, kind: str, season: int | None,
    records: bool | None = None,
) -> None:
    """Post a FAT ranking with page buttons, like ``/leaderboard players``."""

    if interaction.guild is None:
        return await interaction.response.send_message(
            'This command requires a server.', ephemeral=True
        )
    await interaction.response.defer()
    # Apply the prefix command's channel and ban checks.
    ctx = await commands.Context.from_interaction(interaction)
    ctx.prefix = settings.guild_setting(interaction.guild.id, 'command_prefix')
    ctx.invoked_with = command.name
    if not await interaction_bans.prefix_command_can_run(command, ctx):
        return
    error = league_season.native_access_error(
        interaction.user, interaction.guild.id, interaction.channel_id
    )
    if error:
        return await interaction.followup.send(error, ephemeral=True)
    try:
        title, entries = await fat_report(
            kind, interaction.guild, season, records
        )
    except ReportError as exc:
        return await interaction.followup.send(str(exc), ephemeral=True)
    except Exception:
        logger.exception('FAT report failed')
        return await interaction.followup.send(
            'That report could not be completed.', ephemeral=True
        )
    view = leaderboard_views._LeaderboardView(
        interaction.user.id,
        -(-len(entries) // FAT_PAGE_SIZE),
        lambda page_index: fat_page_embed(title, entries, page_index),
    )
    view.message = await interaction.edit_original_response(
        embed=view.render_page(0), view=view
    )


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

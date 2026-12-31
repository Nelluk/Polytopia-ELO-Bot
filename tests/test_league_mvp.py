"""Focused coverage for the ``$mvp`` leaderboard, run against SQLite."""

import types
import unittest
from unittest import mock

import peewee

from tests.test_newgame_worker import import_offline_runtime

mvp = import_offline_runtime('modules.league_mvp')
league = import_offline_runtime('modules.league')
models = mvp.models

GUILD = 1
# Only the columns that the leaderboard reads.
SCHEMA = (
    'CREATE TABLE game (id INTEGER PRIMARY KEY, guild_id INTEGER, '
    'league_season INTEGER, league_tier INTEGER, winner_id INTEGER, '
    'is_completed INTEGER)',
    'CREATE TABLE gameside (id INTEGER PRIMARY KEY, game_id INTEGER, '
    'squad_id INTEGER, sidename TEXT)',
    'CREATE TABLE squadmember (id INTEGER PRIMARY KEY, player_id INTEGER, '
    'squad_id INTEGER)',
    'CREATE TABLE lineup (id INTEGER PRIMARY KEY, game_id INTEGER, '
    'gameside_id INTEGER, player_id INTEGER, elo_after_game_moonrise INTEGER)',
    'CREATE TABLE player (id INTEGER PRIMARY KEY, name TEXT)',
)


class LeaderboardTests(unittest.TestCase):
    def setUp(self):
        self.db = peewee.SqliteDatabase(':memory:')
        tables = [
            models.Game, models.GameSide, models.SquadMember, models.Lineup,
            models.Player,
        ]
        binding = self.db.bind_ctx(tables, bind_refs=False, bind_backrefs=False)
        binding.__enter__()
        self.addCleanup(binding.__exit__, None, None, None)
        patcher = mock.patch.object(models, 'db', self.db)
        patcher.start()
        self.addCleanup(patcher.stop)
        # Keep one connection open so the in-memory database survives.
        self.db.connect()
        self.db.connection_context = lambda: self.db.atomic()
        for statement in SCHEMA:
            self.db.execute_sql(statement)
        self.next_id = 0

    def insert(self, table, **values):
        self.next_id += 1
        values = {'id': self.next_id, **values}
        self.db.execute_sql(
            f'INSERT INTO {table} ({", ".join(values)}) '
            f'VALUES ({", ".join("?" * len(values))})',
            tuple(values.values()),
        )
        return self.next_id

    def game(self, players, *, season=5, tier=3, result='win', opp=1000,
             mate=1000):
        """One 2v2 per (player id, ...) entry, against two fresh opponents.

        ``result`` is ``win``, ``loss`` or ``open`` for ``players``.
        """

        for player in players:
            game = self.insert(
                'game', guild_id=GUILD, league_season=season, league_tier=tier,
                winner_id=None, is_completed=int(result != 'open'),
            )
            teammate, foe1, foe2 = (player + n * 1000 for n in (1, 2, 3))
            sides = []
            for name, members in (
                ('The Home', ((player, 1000), (teammate, mate))),
                ('The Away', ((foe1, opp), (foe2, opp))),
            ):
                side = self.insert(
                    'gameside', game_id=game, sidename=name, squad_id=None,
                )
                self.db.execute_sql(
                    'UPDATE gameside SET squad_id = ? WHERE id = ?', (side, side)
                )
                sides.append(side)
                for member, elo in members:
                    self.db.execute_sql(
                        'INSERT OR IGNORE INTO player VALUES (?, ?)',
                        (member, f'p{member}'),
                    )
                    self.insert('squadmember', player_id=member, squad_id=side)
                    self.insert(
                        'lineup', game_id=game, gameside_id=side,
                        player_id=member,
                        # Elo is only stored once a game has a result.
                        elo_after_game_moonrise=None if result == 'open' else elo,
                    )
            if result != 'open':
                self.db.execute_sql(
                    'UPDATE game SET winner_id = ? WHERE id = ?',
                    (sides[0] if result == 'win' else sides[1], game),
                )

    def ranked(self, category, only=range(1, 100)):
        _, players = mvp.load_mvp(GUILD, category)
        return [p['player_id'] for p in players if p['player_id'] in only]

    def test_each_tier_argument_reads_its_own_tier(self):
        for player, (category, tier) in enumerate(mvp.CATEGORIES.items(), 1):
            if tier:
                self.game([player], tier=tier)
        for player, (category, tier) in enumerate(mvp.CATEGORIES.items(), 1):
            if tier:
                self.assertEqual(self.ranked(category), [player], category)

    def test_three_games_outrank_a_better_margin(self):
        self.game([1, 1], result='win')  # 2-0
        self.game([2, 2], result='loss')
        self.game([2], result='open')  # 0-2-1, but three games
        self.assertEqual(self.ranked('silver', (1, 2)), [2, 1])
        _, players = mvp.load_mvp(GUILD, 'silver')
        row = next(p for p in players if p['player_id'] == 2)
        self.assertEqual(
            (row['wins'], row['losses'], row['incomplete']), (0, 2, 1)
        )

    def test_margin_then_higher_opponent_elo(self):
        self.game([1], opp=1100)
        self.game([2], opp=1200)
        self.game([3, 3], opp=900)
        self.assertEqual(self.ranked('silver', (1, 2, 3)), [3, 2, 1])

    def test_lower_teammate_elo_breaks_the_last_tie(self):
        self.game([1], mate=1200)
        self.game([2], mate=1100)
        self.assertEqual(self.ranked('silver', (1, 2)), [2, 1])

    def test_elo_is_averaged_per_game_then_across_games(self):
        self.game([1], mate=1000)
        self.game([1], mate=1101)
        _, players = mvp.load_mvp(GUILD, 'silver')
        row = next(p for p in players if p['player_id'] == 1)
        self.assertEqual(mvp._round(row['team_elo']), 1051)

    def test_elo_tie_breaks_stay_within_their_tier(self):
        self.game([1], tier=3, opp=900, mate=1000)
        self.game([1], tier=1, opp=1200, mate=1400)
        _, players = mvp.load_mvp(GUILD, 'silver')
        row = next(p for p in players if p['player_id'] == 1)
        self.assertEqual((row['opponent_elo'], row['team_elo']), (900, 1000))

    def test_only_unfinished_games_are_listed_without_elo(self):
        self.game([1, 1, 1], result='open')
        self.game([2, 2, 2], result='win')
        self.game([2, 2, 2], result='loss')  # same margin as player 1
        self.assertEqual(self.ranked('silver', (1, 2)), [2, 1])
        _, players = mvp.load_mvp(GUILD, 'silver')
        row = next(p for p in players if p['player_id'] == 1)
        self.assertEqual((row['incomplete'], row['opponent_elo']), (3, None))
        self.assertTrue(
            mvp.message('silver', 5, [row]).split('```')[1].rstrip()
            .endswith('-     -')
        )

    def test_an_earlier_game_without_a_squad_still_ends_rookie_status(self):
        game = self.insert(
            'game', guild_id=GUILD, league_season=4, league_tier=3,
            winner_id=None, is_completed=1,
        )
        side = self.insert(
            'gameside', game_id=game, sidename='p1', squad_id=None,
        )
        self.insert(
            'lineup', game_id=game, gameside_id=side, player_id=1,
            elo_after_game_moonrise=1000,
        )
        self.game([1, 2], season=5)
        self.assertEqual(self.ranked('rookie', (1, 2)), [2])

    def test_rookies_have_no_earlier_season_and_span_tiers(self):
        self.game([1], season=4)
        self.game([1, 2], season=5)
        self.game([2], season=5, tier=1)
        _, players = mvp.load_mvp(GUILD, 'rookie')
        rows = [(p['player_id'], p['tier']) for p in players]
        self.assertNotIn(1, [player for player, _ in rows])
        self.assertIn((2, 1), rows)
        self.assertIn((2, 3), rows)

    def test_a_chosen_season_sets_the_games_and_rookie_eligibility(self):
        self.game([1], season=4)
        self.game([1, 2], season=5)
        season, players = mvp.load_mvp(GUILD, 'rookie', 4)
        found = [p['player_id'] for p in players]
        self.assertEqual(season, 4)
        self.assertIn(1, found)  # a rookie in season 4, not in season 5
        self.assertNotIn(2, found)

    def test_bots_are_excluded_and_latest_season_is_used(self):
        self.game([mvp.EXCLUDED_PLAYER_IDS[0]], season=5)
        self.game([1], season=4)
        season, players = mvp.load_mvp(GUILD, 'silver')
        self.assertEqual(season, 5)
        self.assertNotIn(1, [p['player_id'] for p in players])
        self.assertNotIn(
            mvp.EXCLUDED_PLAYER_IDS[0], [p['player_id'] for p in players]
        )


class MessageTests(unittest.TestCase):
    def row(self, name):
        return {
            'name': name, 'wins': 3, 'losses': 0, 'incomplete': 1,
            'opponent_elo': 1100, 'team_elo': 1200,
        }

    def test_names_cannot_break_the_block_and_long_messages_fit(self):
        text = mvp.message(
            'silver', 23, [self.row('``` @everyone\n' + 'x' * 80)] * 10
        )
        self.assertTrue(text.startswith('**S23 MVP ranking - Silver**\n```\n'))
        self.assertTrue(text.endswith(
            '```\n\nNOTE: this ranking is computed using the new MVP formula '
            'introduced from S23 onwards\n'
            'CRITERIA: Must have 3+ games, then ranked by wins minus losses, '
            'then higher opponent Elo, then lower teammate Elo.'
        ))
        self.assertEqual(text.count('```'), 2)
        self.assertEqual(len(text.splitlines()), 17)
        self.assertLess(len(text), 2000)

    def test_empty_category_says_so(self):
        self.assertEqual(
            mvp.message('copper', 23, []),
            'No players to show for S23 MVP ranking - Copper.',
        )


class CommandTests(unittest.IsolatedAsyncioTestCase):
    async def run_command(self, argument):
        ctx = mock.MagicMock()
        ctx.prefix = '$'
        ctx.send = mock.AsyncMock()
        ctx.guild = types.SimpleNamespace(id=GUILD)
        with mock.patch.object(
            mvp.league_season, 'native_access_error', return_value=None
        ), mock.patch.object(
            mvp, 'load_mvp', return_value=(23, [])
        ) as load:
            await mvp.run_prefix(ctx, argument)
        return ctx.send.await_args.args[0], load

    async def test_every_argument_is_accepted_in_any_case(self):
        for category in mvp.CATEGORIES:
            text, load = await self.run_command(category.upper())
            load.assert_called_once_with(GUILD, category, None)
            self.assertIn(category.title(), text)

    async def test_missing_or_unknown_argument_replies_with_usage(self):
        for argument in ('', 'stone', 'silver gold', '22', '0 plat', '22 23 plat'):
            text, load = await self.run_command(argument)
            load.assert_not_called()
            self.assertEqual(
                text,
                'Usage: `$mvp [season] plat | gold | silver | bronze | copper '
                '| rookie`',
            )

    async def test_a_season_can_be_given_in_either_order(self):
        for argument in ('22 plat', 'PLAT 22'):
            _, load = await self.run_command(argument)
            load.assert_called_once_with(GUILD, 'plat', 22)

    def test_command_is_registered(self):
        self.assertEqual(league.league.mvp.name, 'mvp')

    def test_command_is_limited_to_mods(self):
        ctx = types.SimpleNamespace(author=object())
        checks = [
            check for check in league.league.mvp.checks
            if check.__qualname__.startswith('is_mod_check.')
        ]
        self.assertEqual(len(checks), 1)
        for allowed in (True, False):
            with mock.patch.object(
                league.settings, 'is_mod', return_value=allowed
            ) as is_mod:
                self.assertEqual(checks[0](ctx), allowed)
            is_mod.assert_called_once_with(ctx.author)


if __name__ == '__main__':
    unittest.main()

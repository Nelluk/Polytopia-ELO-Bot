"""Focused coverage for the tier grid and FAT price reports."""

import unittest

import peewee

from tests.test_newgame_worker import import_offline_runtime

reports = import_offline_runtime('modules.league_reports')
league = import_offline_runtime('modules.league')


class TierResolutionTests(unittest.TestCase):
    def test_name_prefix_and_number_resolve(self):
        self.assertEqual(reports.resolve_tier('Platinum'), (1, 'Platinum'))
        self.assertEqual(reports.resolve_tier('plat'), (1, 'Platinum'))
        self.assertEqual(reports.resolve_tier('3'), (3, 'Silver'))

    def test_unknown_blank_and_ambiguous_tiers_are_rejected(self):
        for text in ('nope', '', '99', 'p'):  # 'p': Platinum and Paper
            with self.assertRaises(reports.ReportError):
                reports.resolve_tier(text)


def _row(tier, games, wins, unconfirmed=0):
    return {
        'tier': tier, 'assigned': games + unconfirmed, 'games': games,
        'wins': wins, 'unconfirmed': unconfirmed,
    }


class FatPriceTests(unittest.TestCase):
    def test_open_game_moves_the_window_back_unless_season_is_explicit(self):
        seasons = {20: [_row(2, 4, 4)], 23: [_row(2, 1, 1, unconfirmed=1)]}
        self.assertEqual(
            reports._player_price(seasons, 23, False, False),
            reports._player_price({20: seasons[20]}, 22, True, False),
        )
        self.assertNotEqual(
            reports._player_price(seasons, 23, False, False),
            reports._player_price(seasons, 23, True, False),
        )

    def test_tier_rule_for_several_games_in_two_tiers(self):
        tier = reports.models.trade_price_tier
        for pairs, expected in (
            ([(1, 3), (2, 2)], 1),  # most played
            ([(2, 2), (1, 3)], 1),  # in any order
            ([(1, 2), (2, 2)], 2),  # tie: the lower tier
            ([(2, 2), (1, 2)], 2),
            ([(1, 2), (3, 1)], 1),  # a single game does not count
            ([(1, 1), (3, 1)], 3),
            ([(None, 0), (2, 1)], 2),
            ([], None),
        ):
            self.assertEqual(tier(pairs), expected, pairs)

    def test_roster_price_and_leaderboard_pick_the_same_tier(self):
        models = reports.models
        db = peewee.SqliteDatabase(':memory:')
        tables = [models.Game, models.GameSide, models.Lineup, models.Player]
        with db.bind_ctx(tables, bind_refs=False, bind_backrefs=False):
            for statement in (
                'CREATE TABLE game (id INTEGER PRIMARY KEY, '
                'league_season INTEGER, league_tier INTEGER)',
                'CREATE TABLE gameside (id INTEGER PRIMARY KEY, game_id INTEGER)',
                'CREATE TABLE lineup (id INTEGER PRIMARY KEY, game_id INTEGER, '
                'gameside_id INTEGER, player_id INTEGER)',
                'CREATE TABLE player (id INTEGER PRIMARY KEY)',
            ):
                db.execute_sql(statement)
            db.execute_sql('INSERT INTO player VALUES (1)')
            # Two games in tier 1, three in tier 2.
            for number, tier in enumerate((1, 1, 2, 2, 2), 1):
                db.execute_sql(f'INSERT INTO game VALUES ({number}, 23, {tier})')
                db.execute_sql(f'INSERT INTO gameside VALUES ({number}, {number})')
                db.execute_sql(
                    f'INSERT INTO lineup VALUES ({number}, {number}, {number}, 1)'
                )
            roster = models.Player(id=1).polychamps_season_tier(23)
        _, by_tier, _ = reports._player_price(
            {23: [_row(1, 2, 2), _row(2, 3, 0)]}, 23, True, False
        )
        self.assertEqual(roster, 2)
        self.assertEqual(set(by_tier), {1, 2})  # the record keeps both

    def test_rows_say_when_an_open_game_moved_the_window(self):
        player = {
            'name': 'a', 'team': None, 'house': None, 'price': 7,
            'team_emoji': '', 'record': {}, 'window': 'S20-22',
        }
        self.assertIn('FAT 7 (S20-22)', reports.fat_player_entries([player])[0][1])

    def test_record_adds_up_each_tier_across_seasons(self):
        seasons = {
            21: [_row(1, 7, 5)],
            22: [_row(2, 4, 3)],
            23: [_row(1, 5, 4)],
        }
        _, by_tier, _ = reports._player_price(seasons, 23, False, False)
        self.assertEqual(by_tier, {1: [9, 3], 2: [3, 1]})

    def test_no_games_in_window_is_unpriced(self):
        self.assertIsNone(
            reports._player_price({19: [_row(1, 4, 4)]}, 23, False, False)
        )

    def test_house_and_team_entries_rank_totals_and_skip_teamless_players(self):
        def player(name, team, house, price):
            return {
                'name': name, 'team': team, 'house': house, 'price': price,
                'team_emoji': '', 'house_emoji': '', 'record': {2: [3, 1], 1: [5, 0]},
            }

        players = [
            player('c', None, None, 99),
            player('d', 'Solo', None, 20),
            player('b', 'Big', 'H', 30),
            player('a', 'Small', 'H', 10),
        ]
        self.assertNotIn('PLAT', reports.fat_team_entries(players)[0][1])
        self.assertNotIn('PLAT', reports.fat_house_entries(players)[0][1])
        self.assertNotIn(
            'PLAT', reports.fat_player_entries(players, False)[0][1]
        )
        teams = reports.fat_team_entries(players)
        self.assertEqual([name.split('. ')[1] for name, _ in teams],
                         ['Big (House H)', 'Solo (No House)', 'Small (House H)'])
        ((house, value),) = reports.fat_house_entries(players, True)
        self.assertIn('H', house)
        self.assertIn('FAT 40', value)
        self.assertIn('Players 2', value)
        self.assertIn('FAT/Player 20.0', value)
        self.assertIn('`[PLAT 10-0, GOLD 6-2]`', value)
        name, value = reports.fat_player_entries(players)[0]
        self.assertIn('c (No House)', name)
        self.assertIn('[PLAT 5-0, GOLD 3-1]', value)

    def test_prefix_filters_take_season_and_record_in_either_order(self):
        self.assertEqual(reports.parse_fat_filters(''), (None, None))
        self.assertEqual(reports.parse_fat_filters('22 record'), (22, True))
        self.assertEqual(reports.parse_fat_filters('NoRecord 22'), (22, False))
        for text in ('0', 'nope', '22 plat'):
            with self.assertRaises(reports.ReportError):
                reports.parse_fat_filters(text)

    def test_slash_pages_hold_ten_entries(self):
        entries = [(str(n), 'v') for n in range(23)]
        embed = reports.fat_page_embed('t', entries, 2)
        self.assertEqual([field.name for field in embed.fields], ['20', '21', '22'])
        self.assertEqual(embed.footer.text, 'Page 3 of 3 • showing 21-23 of 23')


class RenderAndRegistrationTests(unittest.TestCase):
    def test_render_grid_returns_png(self):
        png = reports.render_grid(
            'Season 1 Gold', 2, ['A', 'B'],
            {(0, 1): (2, 2), (1, 0): (0, 2)},
        )
        self.assertEqual(png[:8], b'\x89PNG\r\n\x1a\n')

    def test_commands_are_registered(self):
        cog = league.league
        self.assertIn('tiergrid', {c.name for c in cog.league_group.commands})
        self.assertEqual(cog.tiergrid.name, 'tiergrid')
        for name in ('fatlb', 'fathouse', 'fatteam'):
            self.assertIn(name, {c.name for c in cog.league_group.commands})
            self.assertEqual(getattr(cog, name).name, name)


if __name__ == '__main__':
    unittest.main()

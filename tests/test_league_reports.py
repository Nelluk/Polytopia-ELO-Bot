"""Focused coverage for the tier head-to-head grid."""

import unittest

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


if __name__ == '__main__':
    unittest.main()

"""Regression tests for aggregate counts and Discord thread isolation."""

import datetime
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest import mock

from peewee import SqliteDatabase

from tests.test_newgame_worker import import_offline_runtime


misc = import_offline_runtime('modules.misc')
workers = misc.stats_workers


class StatsTests(unittest.IsolatedAsyncioTestCase):
    def test_counts_keep_distinct_members_and_strict_cutoffs(self):
        models = workers.models
        with tempfile.TemporaryDirectory() as directory:
            db = SqliteDatabase(directory + '/stats.sqlite')
            with db.connection_context():
                db.connection().executescript("""
                    CREATE TABLE game (id, guild_id, date, is_pending, is_completed);
                    CREATE TABLE player (id, discord_member_id);
                    CREATE TABLE lineup (game_id, player_id);
                    INSERT INTO game VALUES
                        (1, 10, '2026-04-01', 0, 1),
                        (2, 20, '2026-03-25', 0, 0),
                        (3, 10, '2026-03-02', 1, 0),
                        (4, 10, '2026-01-01', 0, 0);
                    INSERT INTO player VALUES (1, 100), (2, 100), (3, 200), (4, 300);
                    INSERT INTO lineup VALUES (1, 1), (2, 2), (2, 3), (3, 4), (4, 3);
                """)
            with db.bind_ctx(
                [models.Game, models.Lineup, models.Player],
                bind_refs=False, bind_backrefs=False,
            ), mock.patch.object(models, 'db', db), mock.patch.object(
                db, 'execute_sql', wraps=db.execute_sql
            ) as execute:
                result = workers.load_stats(10, datetime.date(2026, 4, 1))
                self.assertEqual(execute.call_count, 2)
            self.assertTrue(db.is_closed())
            self.assertEqual(result, (
                (1, 1), (2, 1), (2, 1), (2, 1), (1, 1), (3, 2), (2, 1), (1, 1),
            ))

    async def test_stats_runs_off_loop_and_sends_global_then_local(self):
        loop_thread = threading.get_ident()
        ctx = SimpleNamespace(guild=SimpleNamespace(id=10), send=mock.AsyncMock())

        def load(guild_id, today):
            self.assertNotEqual(threading.get_ident(), loop_thread)
            self.assertEqual(guild_id, 10)
            return tuple((i+10, i) for i in range(8))

        with mock.patch.object(workers, 'load_stats', load):
            await misc.misc.stats.callback(None, ctx)
        embed = ctx.send.call_args.kwargs['embed']
        self.assertEqual(len(embed.fields), 4)
        self.assertIn('10 (0)', embed.fields[1].name)
        self.assertIn('17 (7)', embed.fields[3].name)

"""Exercise the pre-delete queries against an isolated in-memory database."""

from contextlib import nullcontext
import datetime
from types import SimpleNamespace
import unittest
from unittest import mock

import peewee

from tests.test_newgame_worker import import_offline_runtime


guard = import_offline_runtime('modules.channel_deletion_guard')


class ChannelGuardTests(unittest.TestCase):
    def setUp(self):
        db = peewee.SqliteDatabase(':memory:')

        class Game(peewee.Model):
            guild_id = peewee.IntegerField()
            game_chan = peewee.IntegerField(null=True)
            is_pending = peewee.BooleanField(default=False)
            is_confirmed = peewee.BooleanField(default=True)
            is_completed = peewee.BooleanField(default=True)
            completed_ts = peewee.DateTimeField(null=True)
            league_season = peewee.IntegerField(null=True)
            notes = peewee.TextField(null=True)

            class Meta:
                database = db

        class Side(peewee.Model):
            game = peewee.ForeignKeyField(Game)
            team_chan = peewee.IntegerField()
            team_chan_external_server = peewee.IntegerField(null=True)

            class Meta:
                database = db

        self.enterContext(db.connection_context())
        db.create_tables([Game, Side])
        self.enterContext(mock.patch.object(
            guard, 'models', SimpleNamespace(Game=Game, GameSide=Side, db=SimpleNamespace(connection_context=nullcontext))
        ))
        self.ts = datetime.datetime.now() - datetime.timedelta(days=2)
        self.game = Game.create(guild_id=10, game_chan=900, completed_ts=self.ts)
        self.side = Side.create(game=self.game, team_chan=901, team_chan_external_server=11)

    def valid(self):
        return guard._validate(self.game.id, 10, None, 900, 10, self.ts)

    def test_reopen_reconfirmation_and_exemptions(self):
        self.assertTrue(self.valid())
        for changes in (
            dict(is_confirmed=False, is_completed=False, completed_ts=None),
            dict(completed_ts=self.ts - datetime.timedelta(hours=1)),
            dict(league_season=3), dict(notes='Nova Red vs Nova Blue'),
            dict(game_chan=902), dict(guild_id=11),
        ):
            with self.subTest(changes=changes):
                original = {key: getattr(self.game, key) for key in changes}
                for key, value in changes.items():
                    setattr(self.game, key, value)
                self.game.save()
                self.assertFalse(self.valid())
                for key, value in original.items():
                    setattr(self.game, key, value)
                self.game.save()

    def test_rejects_ambiguous_or_moved_side(self):
        self.assertTrue(guard._validate(self.game.id, 10, self.side.id, 901, 11, self.ts))
        self.assertFalse(guard._validate(self.game.id, 10, self.side.id, 901, 10, self.ts))
        self.side.team_chan = 900
        self.side.save()
        self.assertFalse(self.valid())
        self.assertFalse(guard._validate(self.game.id, 10, self.side.id, 900, 11, self.ts))

    def test_unstart_requires_still_pending(self):
        self.game.is_pending = True
        self.game.is_confirmed = self.game.is_completed = False
        self.game.completed_ts = None
        self.game.save()
        self.assertTrue(guard._validate(self.game.id, 10, None, 900, 10, None))
        self.game.is_pending = False
        self.game.save()
        self.assertFalse(guard._validate(self.game.id, 10, None, 900, 10, None))

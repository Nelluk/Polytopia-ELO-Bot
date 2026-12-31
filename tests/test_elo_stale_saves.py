"""Exercise real Peewee updates against isolated, minimal in-memory tables."""

import unittest

from peewee import SqliteDatabase

from tests.test_newgame_worker import import_offline_runtime


models = import_offline_runtime('modules.models')


class EloStaleSaveTests(unittest.TestCase):
    def test_independent_saves_preserve_both_changes(self):
        # Two workers read the same row before either commits. Reproduce both
        # commit orders deterministically, without scheduling threads or using
        # production PostgreSQL. Select only the columns under test.
        cases = (
            (models.Player, 'team', 'elo_moonrise'),
            (models.Player, 'is_banned', 'elo_alltime'),
            (models.DiscordMember, 'name', 'elo_max_moonrise'),
            (models.Team, 'emoji', 'elo_alltime'),
            (models.Squad, 'name', 'elo'),
            (models.Game, 'notes', 'is_confirmed'),
            (models.GameSide, 'team_chan', 'elo_change_team'),
            (models.Lineup, 'tribe', 'elo_change_player_moonrise'),
        )
        for model, metadata, rating in cases:
            for rating_first in (True, False):
                with self.subTest(model=model, field=metadata, rating_first=rating_first):
                    self.check_updates(model, metadata, rating, rating_first)

    def check_updates(self, model, metadata, rating, rating_first):
        db = SqliteDatabase(':memory:')
        fields = [model.id, getattr(model, metadata), getattr(model, rating)]
        columns = ', '.join(f'"{field.column_name}"' for field in fields)
        with db.connection_context(), db.bind_ctx(
            [model], bind_refs=False, bind_backrefs=False
        ):
            db.execute_sql(f'CREATE TABLE "{model._meta.table_name}" ({columns})')
            db.execute_sql(f'INSERT INTO "{model._meta.table_name}" VALUES (1, 0, 0)')
            query = model.select(*fields)
            editor = query.get()
            scorer = query.get()
            edit = 'new' if metadata in ('name', 'emoji', 'notes') else 1
            score = 1 if rating == 'is_confirmed' else 1025
            setattr(editor, metadata, edit)
            setattr(scorer, rating, score)
            for row in ((scorer, editor) if rating_first else (editor, scorer)):
                self.assertEqual(row.save(), 1)
            self.assertEqual(query.tuples().get(), (1, edit, score))

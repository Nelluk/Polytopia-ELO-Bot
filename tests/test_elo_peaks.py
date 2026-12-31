"""Run the reversal SQL on synthetic records, without a bot or host database."""

import unittest

from peewee import SqliteDatabase

from modules import elo_peaks


class PeakTests(unittest.TestCase):
    def setUp(self):
        self.db = SqliteDatabase(':memory:')
        self.db.connect()
        self.addCleanup(self.db.close)
        self.db.connection().executescript("""
            CREATE TABLE discordmember (
                id INTEGER PRIMARY KEY, discord_id, elo_max, elo_max_moonrise,
                elo_max_alltime, elo
            );
            CREATE TABLE player (
                id INTEGER PRIMARY KEY, discord_member_id, elo_max, elo_max_moonrise,
                elo_max_alltime, elo
            );
            CREATE TABLE game (
                id INTEGER PRIMARY KEY, is_completed, is_confirmed, is_ranked,
                winner_id, completed_ts
            );
            CREATE TABLE lineup (
                player_id, game_id, elo_after_game, elo_after_game_moonrise,
                elo_after_game_alltime, elo_after_game_global,
                elo_after_game_global_moonrise, elo_after_game_global_alltime
            );
            INSERT INTO discordmember VALUES (1, 123, 1700, 1700, 1700, 1020),
                                             (2, 456, 0, 0, 0, 0);
            INSERT INTO player VALUES (10, 1, 1600, 1600, 1600, 1010),
                                      (11, 1, 1500, 1500, 1500, 1100),
                                      (12, 2, 0, 0, 0, 0);
            INSERT INTO game VALUES (1,1,1,1,1,1), (2,1,1,1,2,2),
                                    (3,1,0,1,3,3), (4,1,1,0,4,4);
            INSERT INTO lineup VALUES
                (10,1,1010,NULL,1050,1020,NULL,1080),
                (10,2,NULL,900,1040,NULL,NULL,NULL),
                (11,2,NULL,1100,1100,NULL,1200,1190),
                (10,3,1800,1800,1800,1800,1800,1800),
                (10,4,1900,1900,1900,1900,1900,1900);
            ALTER TABLE player ADD COLUMN elo_moonrise;
            ALTER TABLE player ADD COLUMN elo_alltime;
            ALTER TABLE discordmember ADD COLUMN elo_moonrise;
            ALTER TABLE discordmember ADD COLUMN elo_alltime;
        """)

    def restore(self):
        elo_peaks.restore_peaks(self.db, (456, 789), {10, 12}, {1, 2})

    def rows(self):
        return self.db.execute_sql("""
            SELECT id, discord_member_id, elo_max, elo_max_moonrise, elo_max_alltime, elo
            FROM player UNION ALL
            SELECT id, discord_id, elo_max, elo_max_moonrise, elo_max_alltime, elo
            FROM discordmember ORDER BY id
        """).fetchall()

    def test_surviving_snapshots_all_eras_and_other_guild(self):
        with self.db.atomic():
            self.restore()
            self.restore()
        self.assertEqual(self.rows(), [
            (1, 123, 1020, 1200, 1190, 1020),
            (2, 456, 0, 0, 0, 0),
            (10, 1, 1010, 1000, 1050, 1010),
            (11, 1, 1500, 1500, 1500, 1100),
            (12, 2, 0, 0, 0, 0),
        ])

    def test_no_surviving_history_and_rollback(self):
        original = self.rows()
        with self.db.atomic() as tx:
            self.db.execute_sql('DELETE FROM lineup WHERE game_id IN (1,2)')
            self.restore()
            for row in self.rows():
                if row[0] in (1, 10):
                    self.assertEqual(row[2:5], (1000, 1000, 1000))
            tx.rollback()
        self.assertEqual(self.rows(), original)

    def test_empty_batch_never_updates_all_profiles(self):
        before = self.rows()
        elo_peaks.restore_peaks(self.db, (456, 789), set(), set())
        self.assertEqual(self.rows(), before)

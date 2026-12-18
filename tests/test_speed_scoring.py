"""Speed scoring: correct multiple-choice answers earn full points instantly,
half at the buzzer, linear between. Time is controlled by patching
``engine.time.time`` so the tests are exact and fast.
"""
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db
import engine


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class SpeedPointsTest(unittest.TestCase):
    def test_formula(self):
        self.assertEqual(engine.speed_points(10, 1.0), 10)
        self.assertEqual(engine.speed_points(10, 0.0), 5)
        self.assertEqual(engine.speed_points(10, 0.5), 8)    # 7.5 rounds up
        self.assertEqual(engine.speed_points(1000, 0.25), 625)
        self.assertEqual(engine.speed_points(10, None), 10)  # legacy answer
        self.assertEqual(engine.speed_points(10, 1.7), 10)   # clamped
        self.assertEqual(engine.speed_points(10, -1), 5)


class SpeedScoringTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "t.db")
        db.init_db(self.db_path)
        self.clock = Clock()
        self.patch = mock.patch.object(engine.time, "time", self.clock)
        self.patch.start()
        self.e = engine.GameEngine(self.db_path)
        g = self.e.create_game("Speed Night")
        self.game_id = g["game_id"]
        self.host = g["host_token"]
        self.a = self.e.join_team(self.game_id, "Alpha")["team_id"]
        self.b = self.e.join_team(self.game_id, "Beta")["team_id"]

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def _mc(self, n=1, points=10):
        self.e.add_questions(self.game_id, [{
            "stem": f"Q{i}?", "answer": "A", "options": ["A", "B", "C", "D"],
            "type": "mc", "points": points} for i in range(n)])

    def _totals(self):
        t = self.e.team_totals(self.game_id)
        return t.get(self.a, 0), t.get(self.b, 0)

    def test_new_games_default_on(self):
        snap = self.e.snapshot(self.game_id, "host", self.host)
        self.assertTrue(snap["speed_scoring"])

    def test_faster_correct_answer_scores_more(self):
        self._mc()
        self.e.start_game(self.game_id)          # 30s clock
        self.e.submit_answer(self.a, self.game_id, "A")   # 30s left
        self.clock.t += 15
        self.e.submit_answer(self.b, self.game_id, "A")   # 15s left
        self.e.reveal(self.game_id)
        self.assertEqual(self._totals(), (10, 8))

    def test_wrong_answer_scores_nothing(self):
        self._mc()
        self.e.start_game(self.game_id)
        self.e.submit_answer(self.a, self.game_id, "B")
        self.e.reveal(self.game_id)
        self.assertEqual(self._totals(), (0, 0))

    def test_buzzer_floor_and_late_answers(self):
        self._mc()
        self.e.start_game(self.game_id)
        self.clock.t += 30                        # exactly at the buzzer
        self.e.submit_answer(self.a, self.game_id, "A")
        self.clock.t += 1                         # after it: late, unscored
        self.e.submit_answer(self.b, self.game_id, "A")
        self.e.reveal(self.game_id)
        self.assertEqual(self._totals(), (5, 0))

    def test_changed_answer_uses_final_time(self):
        self._mc()
        self.e.start_game(self.game_id)
        self.e.submit_answer(self.a, self.game_id, "B")
        self.clock.t += 24                        # 6s of 30 left -> 0.2
        self.e.submit_answer(self.a, self.game_id, "A")
        self.e.reveal(self.game_id)
        self.assertEqual(self._totals(), (6, 0))

    def test_pause_does_not_change_score(self):
        self._mc()
        self.e.start_game(self.game_id)
        self.clock.t += 10                        # 20s left
        self.e.pause_clock(self.game_id)
        self.clock.t += 100                       # long pause
        self.e.start_clock(self.game_id)          # resume with 20s
        self.e.submit_answer(self.a, self.game_id, "A")
        self.e.reveal(self.game_id)
        # 20/30 left -> 10 * (0.5 + 0.333) = 8.33 -> 8
        self.assertEqual(self._totals(), (8, 0))

    def test_answer_while_paused_uses_time_left(self):
        self._mc()
        self.e.start_game(self.game_id)
        self.clock.t += 15
        self.e.pause_clock(self.game_id)
        self.clock.t += 60
        self.e.submit_answer(self.a, self.game_id, "A")   # 15s of 30 left
        self.e.reveal(self.game_id)
        self.assertEqual(self._totals(), (8, 0))

    def test_extended_time_never_beats_full(self):
        self._mc()
        self.e.start_game(self.game_id)
        self.e.extend_clock(self.game_id, 30)     # 60s left on a 30s question
        self.e.submit_answer(self.a, self.game_id, "A")
        self.clock.t += 45                        # 15s left of the original 30
        self.e.submit_answer(self.b, self.game_id, "A")
        self.e.reveal(self.game_id)
        self.assertEqual(self._totals(), (10, 8))

    def test_answer_while_paused_after_buzzer_scores_floor(self):
        self._mc()
        self.e.start_game(self.game_id)
        self.clock.t += 31                        # ran out
        self.e.pause_clock(self.game_id)          # nothing left to keep
        self.e.submit_answer(self.a, self.game_id, "A")
        self.e.reveal(self.game_id)
        self.assertEqual(self._totals(), (5, 0))

    def test_explicit_duration_sets_new_length(self):
        self._mc()
        self.e.start_game(self.game_id)
        self.e.start_clock(self.game_id, 60)
        self.clock.t += 30                        # 30 of 60 left
        self.e.submit_answer(self.a, self.game_id, "A")
        self.e.reveal(self.game_id)
        self.assertEqual(self._totals(), (8, 0))

    def test_toggle_off_is_flat_and_undoable(self):
        self._mc(2)
        self.e.set_speed_scoring(self.game_id, False)
        self.assertFalse(self.e.snapshot(self.game_id, "host", self.host)["speed_scoring"])
        self.e.start_game(self.game_id)
        self.clock.t += 29
        self.e.submit_answer(self.a, self.game_id, "A")
        self.e.reveal(self.game_id)
        self.assertEqual(self._totals(), (10, 0))
        # Undo the reveal, then the start, then the toggle: back on.
        self.e.undo(self.game_id)
        self.e.undo(self.game_id)
        self.e.undo(self.game_id)
        self.assertTrue(self.e.snapshot(self.game_id, "host", self.host)["speed_scoring"])

    def test_undo_reveal_removes_speed_points(self):
        self._mc()
        self.e.start_game(self.game_id)
        self.clock.t += 15
        self.e.submit_answer(self.a, self.game_id, "A")
        self.e.reveal(self.game_id)
        self.assertEqual(self._totals(), (8, 0))
        self.e.undo(self.game_id)
        self.assertEqual(self._totals(), (0, 0))

    def test_undo_start_clock_restores_length(self):
        self._mc()
        self.e.start_game(self.game_id)
        self.e.start_clock(self.game_id, 60)
        self.e.undo(self.game_id)
        self.clock.t += 15                        # 15 of the original 30 left
        self.e.submit_answer(self.a, self.game_id, "A")
        self.e.reveal(self.game_id)
        self.assertEqual(self._totals(), (8, 0))

    def test_numeric_and_text_unchanged(self):
        self.e.add_questions(self.game_id, [
            {"stem": "Year?", "answer": "1969", "type": "numeric", "points": 10},
            {"stem": "Band?", "answer": "X", "type": "text", "points": 10}])
        self.e.start_game(self.game_id)
        self.clock.t += 29
        self.e.submit_answer(self.a, self.game_id, "1970")
        self.e.reveal(self.game_id)
        self.assertEqual(self._totals(), (10, 0))   # closest wins, flat
        self.e.next_question(self.game_id)
        self.e.submit_answer(self.a, self.game_id, "X")
        self.e.reveal(self.game_id)
        self.assertEqual(self._totals(), (10, 0))   # text still host-judged

    def test_reveal_results_show_speed_points(self):
        self._mc()
        self.e.start_game(self.game_id)
        self.clock.t += 15
        self.e.submit_answer(self.a, self.game_id, "A")
        self.e.reveal(self.game_id)
        snap = self.e.snapshot(self.game_id, "host", self.host)
        res = {r["team_id"]: r["delta"] for r in snap["reveal_results"]}
        self.assertEqual(res[self.a], 8)


class MigrationTest(unittest.TestCase):
    def test_existing_db_gains_columns_and_keeps_flat_scoring(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "old.db")
            conn = sqlite3.connect(path)
            conn.executescript("""
                CREATE TABLE games (id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL, code TEXT NOT NULL UNIQUE,
                    host_token_hash TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'lobby', current_round_id INTEGER,
                    current_question_id INTEGER, clock_ends_at REAL,
                    clock_duration INTEGER NOT NULL DEFAULT 30,
                    created_at REAL NOT NULL);
                CREATE TABLE answers (id INTEGER PRIMARY KEY AUTOINCREMENT,
                    question_id INTEGER NOT NULL, team_id INTEGER NOT NULL,
                    answer_text TEXT NOT NULL, is_late INTEGER NOT NULL DEFAULT 0,
                    submitted_at REAL NOT NULL, UNIQUE(question_id, team_id));
                INSERT INTO games(name, code, host_token_hash, created_at)
                    VALUES ('Old', 'ABCD', 'x', 0);
            """)
            conn.commit()
            conn.close()
            db.init_db(path)
            db.init_db(path)   # idempotent
            conn = db.connect(path)
            try:
                g = conn.execute("SELECT speed_scoring FROM games").fetchone()
                self.assertEqual(g["speed_scoring"], 0)
                cols = {r["name"] for r in conn.execute("PRAGMA table_info(answers)")}
                self.assertIn("speed", cols)
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""Theme picker: one server-wide setting, chosen by a host, that reaches every
page (served HTML) and every open client (/api/state)."""
import http.client
import json
import os
import re
import sys
import tempfile
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import db
import server
import settings


def _static(name):
    with open(os.path.join(ROOT, "static", name), encoding="utf-8") as f:
        return f.read()


class ThemeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "trivia.db")
        db.init_db(self.db_path)
        self.app = server.App(self.db_path)
        self.httpd = server.make_server(self.app, "127.0.0.1", 0)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.game = self.app.engine.create_game("Theme Night")
        self.team = self.app.engine.join_team(self.game["game_id"], "Alpha")

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()

    def _req(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=5)
        try:
            conn.request(method, path, json.dumps(body) if body else None, headers or {})
            r = conn.getresponse()
            return r.status, r.read().decode()
        finally:
            conn.close()

    def _pick(self, theme, token=None):
        return self._req("POST", "/api/action", {
            "game_id": self.game["game_id"], "token": token or self.game["host_token"],
            "action": "set_theme", "params": {"theme": theme}})[0]

    def _state_theme(self, role, token):
        _, body = self._req("GET", f"/api/state?game_id={self.game['game_id']}&role={role}",
                            headers={"X-Token": token})
        return json.loads(body)["theme"]

    def test_switch_and_back_reaches_pages_and_clients(self):
        for theme in ("army", "classic", "army"):
            if theme != settings.get_theme(self.db_path):
                self.assertEqual(self._pick(theme), 200)
            for page in ("/console", "/stage", "/join", "/play"):
                self.assertIn(f'<html lang="en" data-theme="{theme}">', self._req("GET", page)[1])
            self.assertEqual(self._state_theme("stage", self.game["host_token"]), theme)
            self.assertEqual(self._state_theme("host", self.game["host_token"]), theme)
            self.assertEqual(self._state_theme("team", self.team["join_token"]), theme)

    def test_only_a_host_can_switch_and_only_to_a_known_theme(self):
        self.assertEqual(self._pick("classic", token="wrong"), 401)
        for bad in ("medieval", "", None, ["classic"], '"><script>'):
            self.assertEqual(self._pick(bad), 400)
        self.assertEqual(settings.get_theme(self.db_path), "army")

    def test_theme_does_not_disturb_ai_settings(self):
        before = settings.resolve(self.db_path)
        self.assertEqual(self._pick("classic"), 200)
        self.assertEqual(settings.resolve(self.db_path), before)

    def test_browser_and_server_agree_on_themes_and_words(self):
        js = _static("theme.js")
        ids = re.findall(r"(\w+):", re.search(r"const THEMES = \{(.*?)\}", js).group(1))
        self.assertEqual(tuple(ids), settings.THEMES)
        words = {}
        for theme in ids:
            block = re.search(rf"\n  {theme}: \{{\n(.*?)\n  \}},", js, re.S).group(1)
            words[theme] = set(re.findall(r'(\w+): "', block))
        self.assertEqual(words["army"], words["classic"])
        used = set()
        for page in ("console.html", "stage.html", "join.html", "play.html"):
            html = _static(page)
            used |= set(re.findall(r'data-w(?:-placeholder)?="(\w+)"', html))
            used |= set(re.findall(r'word\("(\w+)"\)', html))
        self.assertLessEqual(used, words["army"])


if __name__ == "__main__":
    unittest.main()

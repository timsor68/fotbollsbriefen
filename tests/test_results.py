import datetime as dt
import unittest
from unittest.mock import patch
import matches


class Results(unittest.TestCase):
    def result(self, *rows):
        payload = {"aggregates": {"numberOfMatches": 10, "homeTeam": {"wins": 0},
                                  "awayTeam": {"wins": 0}}, "matches": list(rows)}
        with patch.object(matches, "fetch_football_data", return_value=payload):
            return matches.get_head_to_head(100, 1, 2)

    def test_results(self):
        row = dict(id=5, status="FINISHED", utcDate="2024-08-31T14:00:00Z",
                   homeTeam={"id": 2}, awayTeam={"id": 1},
                   score={"fullTime": {"home": 2, "away": 0}})
        self.assertIsNone(self.result())
        for change in [dict(id=100), dict(status="LIVE"), dict(awayTeam={"id": 3}),
                       dict(score=None), dict(score={"fullTime":{"home": True,"away": 1}}),
                       dict(utcDate="2099-01-01T00:00:00Z")]:
            self.assertIsNone(self.result(dict(row, **change)))
        draw = dict(row, id=6, score={"fullTime": {"home": 0, "away": 0}})
        self.assertEqual(self.result(row,row,draw), dict(matches=2,home_wins=0,
                         away_wins=1,draws=1,verified_scores=True))
        self.assertIsNone(self.result(row,dict(draw,id=5)))

    def test_window(self):
        date = (dt.datetime.now(dt.timezone.utc)+dt.timedelta(days=2)).isoformat()
        rows = [dict(id=i, utcDate=date, status="TIMED") for i in range(1,24)]
        with patch.object(matches, "fetch_football_data", return_value={"matches": rows}):
            self.assertEqual(matches.get_league_fixtures("PL")[0],rows)

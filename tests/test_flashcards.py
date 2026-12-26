from datetime import datetime, timedelta
from unittest import TestCase
from unittest.mock import patch

from aiohttp import web

from autoparser.flashcards import DAY, Reviews
from autoparser.model import SourceError
from autoparser.store import Database
from autoparser.study_digest import source_version


class ReviewTests(TestCase):
    def setUp(self):
        self.database = Database(':memory:')
        self.addCleanup(self.database.close)
        self.reviews = Reviews(self.database, 9)
        self.now = datetime.fromisoformat('2027-01-03T23:59:30+03:00')
        clock = patch('autoparser.flashcards.now_moscow', side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.key = self.database.academic.save_material(9, 'Определения', 'C++', 'Стек — структура данных.', 1, None)
        self.payload = {'notes': [dict(source_kind='material', source_id=self.key,
                                       source_version=source_version(self.database, 9, 'material', self.key),
                                       cards=[dict(id=str(n)) for n in range(1, 5)])]}
        self.current = self.reviews.decorate(self.payload)

    def test_intervals_and_resume(self):
        for i, minutes in enumerate([1, 10, DAY, 4 * DAY], 1):
            grade = dict(id=str(i), rating=i, version=0)
            response = self.reviews.grade(grade)
            self.assertEqual(datetime.fromisoformat(response['due']), self.now + timedelta(minutes=minutes))
            self.assertEqual(response['version'], 1)
            with self.assertRaises(web.HTTPConflict):
                self.reviews.grade(grade)
            with self.assertRaises(web.HTTPConflict):
                self.reviews.grade(dict(grade, version=1))
        resumed = Reviews(self.database, 9)
        card = resumed.decorate(self.payload)['notes'][0]['cards'][-1]
        self.assertEqual(card['intervals'], [10, 5 * DAY, 10 * DAY, 14 * DAY])
        self.assertEqual(card['version'], 1)
        self.now += timedelta(days=4)
        after = resumed.grade(dict(id='4', rating=1, version=1))
        self.assertEqual(after['intervals'], [10, 30, DAY, 4 * DAY])
        self.assertNotIn('due', self.payload['notes'][0]['cards'][0])

    def test_reject_foreign_stale_and_invalid(self):
        grade = dict(id='1', rating=3, version=0)
        with self.assertRaises(web.HTTPConflict):
            Reviews(self.database, 7).grade(grade)
        for data in [dict(id=[]), dict(rating=False), dict(rating=5), dict(version=True)]:
            with self.assertRaises(SourceError):
                self.reviews.grade(grade | data)
        with self.database.connection as db:
            db.execute("UPDATE academic_materials SET body='Новый текст' WHERE id=?", (self.key,))
        with self.assertRaises(web.HTTPConflict):
            self.reviews.grade(grade)
        self.assertEqual(self.database.connection.execute('SELECT COUNT(*) FROM learning_reviews').fetchone()[0], 0)

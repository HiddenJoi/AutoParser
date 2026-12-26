"""Daily owner-only snapshots. Call inside the same transaction as the source update."""

import json

from .sheets import numeric_score


SCHEMA = """
CREATE TABLE IF NOT EXISTS performance_marks (
    user_id INTEGER NOT NULL, source TEXT NOT NULL, day TEXT NOT NULL,
    signature TEXT NOT NULL, marks TEXT NOT NULL,
    PRIMARY KEY (user_id, source, day)
);
CREATE TABLE IF NOT EXISTS performance_ranks (
    user_id INTEGER NOT NULL, day TEXT NOT NULL, scope TEXT NOT NULL,
    place INTEGER NOT NULL, participants INTEGER NOT NULL, sources TEXT NOT NULL,
    PRIMARY KEY (user_id, day, scope)
);
"""


def clear(db, user_id, source=None):
    """The overall rankings may depend on any of the revoked sheets."""
    db.execute('DELETE FROM performance_ranks WHERE user_id = ?', (user_id,))
    if source is None:
        db.execute('DELETE FROM performance_marks WHERE user_id = ?', (user_id,))
    else:
        db.execute('DELETE FROM performance_marks WHERE user_id = ? AND source = ?', (user_id, source))


def record_grades(db, user_id, source, signature, grades, day):
    if db.execute('SELECT 1 FROM performance_marks WHERE user_id = ? AND source = ? '
                  'AND signature <> ? LIMIT 1', (user_id, source, signature)).fetchone():
        clear(db, user_id, source)
    # No row keys, titles, comments, credentials or other students' results.
    marks = {g.key: [g.value, g.maximum] for g in grades
             if numeric_score(g.value or '') and (not g.maximum or numeric_score(g.maximum))}
    db.execute('INSERT OR REPLACE INTO performance_marks (user_id, source, day, signature, marks) '
               'VALUES (?, ?, ?, ?, ?)', (user_id, source, day.isoformat(), signature, json.dumps(marks)))


def record_ranking(db, user_id, result, day):
    db.execute('DELETE FROM performance_ranks WHERE user_id = ? AND day = ?', (user_id, day.isoformat()))
    for scope in ('group', 'cohort'):
        rank = result.get(scope)
        if not rank or not rank.get('sources'):
            continue
        place, count = rank.get('place'), rank.get('count')
        if type(place) is int and type(count) is int and 1 <= place <= count and count > 1:
            db.execute('INSERT INTO performance_ranks (user_id, day, scope, place, participants, sources) '
                       'VALUES (?, ?, ?, ?, ?, ?)',
                       (user_id, day.isoformat(), scope, place, count, json.dumps(rank['sources'])))

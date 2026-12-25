from dataclasses import dataclass
from fractions import Fraction


@dataclass
class CourseFinals:
    source: str
    owner_group: str
    owner_score: Fraction
    # Names and scores are used during one sync and only the resulting ranks are stored.
    peers: dict[tuple[str, ...], tuple[tuple[str, ...], Fraction] | None]


def overall_rank(finals: dict[str, CourseFinals], owner_group: str) -> dict:
    finals = {course: final for course, final in finals.items() if final.owner_group == owner_group}
    peers = {}
    full_names = {}
    for course, final in finals.items():
        for key, entry in final.peers.items():
            if entry is None:
                continue
            name, score = entry
            peers.setdefault(key, {})[course] = score
            if len(name) > 2:
                full_names.setdefault(key, set()).add(name)

    peers = {key: scores for key, scores in peers.items() if len(full_names.get(key, ())) <= 1}
    result = {}
    for scope in ('group', 'cohort'):
        pool = {key: scores for key, scores in peers.items() if scope == 'cohort' or key[0] == owner_group}
        candidates = {tuple(sorted(scores)) for key, scores in pool.items()
                      if len(scores) >= 2 and (scope == 'group' or key[0] != owner_group)}
        if not candidates:
            continue
        coverage = {courses: [key for key, scores in pool.items() if scores.keys() >= set(courses)]
                    for courses in candidates}
        courses = min(candidates, key=lambda courses: (-len(courses), -len(coverage[courses]), courses))
        participants = coverage[courses]
        total = sum(finals[course].owner_score for course in courses)
        place = 1 + sum(sum(pool[key][course] for course in courses) > total for key in participants)
        result[scope] = {
            'place': place,
            'count': len(participants) + 1,
            'audience': owner_group,
            'groups': len({owner_group, *(key[0] for key in participants)}),
            'average': f'{float(total / len(courses)):.2f}',
            'courses': courses,
            'sources': [finals[course].source for course in courses],
        }
    return result

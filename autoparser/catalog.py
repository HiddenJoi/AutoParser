from urllib.parse import quote

GROUPS = tuple(str(i) for i in range(261, 268))
AUDIENCES = ('*', *GROUPS, *(f'{group}-{i}' for group in GROUPS for i in (1, 2)))
WIKI_ORIGIN = 'https://wiki.cs.hse.ru'
WIKI_MIRROR = 'https://wikics.site'
CATALOG = {
    'calculus': ('Calculus 1', 'Calculus_1_DSBA_2026/2027', '1–4'),
    'cpp': ('C++ Programming Language', 'C++_Programming_Language_DSBA_2026/2027', '1–2'),
    'english': ('English Language', 'English_DSBA_2026/2027', '1–4'),
    'linear': ('Linear Algebra and Geometry', 'LAaG_DSBA_2026/2027', '1–4'),
    'discrete': ('Discrete Mathematics 1', 'Discrete_Mathematics_1_DSBA_2026/2027', '1–3'),
    'history': ('Russian History', 'Russian_History_DSBA_2026/2027', '1–4'),
    'economics': ('Economics', 'Economics_DSBA_2026/2027', '2–3'),
    'statehood': ('Foundations of Russian Statehood', 'Foundations_of_Russian_Statehood_DSBA_2026/2027', '3'),
    'python': ('Python for Data Science', 'Python_for_Data_Science_DSBA_2026/2027', '3'),
    'algebra': ('Algebra', 'Algebra_DSBA_2026/2027', '4'),
    'algorithms': ('Algorithms and Data Structures 1', 'Algorithms_and_Data_Structures_1_DSBA_2026/2027', '4'),
    'software': ('Fundamentals of Software Engineering', 'Fundamentals_of_Software_Engineering_DSBA_2026/2027', '4'),
}


def wiki_url(course: str, base: str = WIKI_ORIGIN) -> str:
    return f'{base}/{quote(CATALOG[course][1])}'


def applies(audience: str, group: str) -> bool:
    return audience in ('*', group, group.split('-')[0])

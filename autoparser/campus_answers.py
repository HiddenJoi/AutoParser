"""Public student services, programme tracks and administrative facts."""
import re
from urllib.parse import urljoin

from .hse_answers import cite, evidence, insufficient
from .pad import BASE, PAGES
from .study_data import recent


LINKS = (
    (r'расписани\w* онлайн|онлайн.расписани', 'timetabledsba1'),
    (r'расписани', 'timetable'),
    (r'график учебн|календар', 'academiccalendar'),
    (r'учебн\w* курс|каталог курс|список курс|программ[ыау] дисциплин', 'courses'),
    (r'документ\w* (?:образовательной программы|программы|пад)|учебн\w* план', 'documents'),
    (r'преподавател', 'tutors'), (r'где .*рейтинг|ссылк\w* на рейтинг|страниц\w* рейтинг', 'ratings'),
    (r'доск\w* объявлени|новости (?:программы|пад)', 'students'),
    (r'скидк\w* на обучени', 'discounts'),
    (r'входн\w* тестировани|тестировани\w* первокурсник', 'tests'),
    (r'оплат\w* обучени', 'paymentdsba'), (r'дипломн\w* работ|каталог вкр', 'diplomas'),
    (r'вкр|выпускн\w* квалификационн', 'vkr'),
    (r'итогов\w* аттестац', 'assessment'), (r'преддипломн\w* практик', 'graduationinternship'),
    (r'учебн\w* практик', 'internships'), (r'учебн\w* офис', 'studyoffice'),
    (r'первокурсник', '1year'),
)
FIND = re.compile(r'ссылк|сайт|страниц|откр(?:ой|ыть)|где .*?(?:посмотреть|найти|искать|опубликован|скачать)|'
                  r'куда зайти|доск\w* объявлений|каталог (?:учебных |выпускных )?(?:курсов|вкр)')
TRACKS = {'business': r'бизнес', 'finance': r'финанс', 'research': r'исследован'}
TRACK_SECTIONS = (
    (r'услови|требовани|как .*попасть|перейти|поступить|нужно знать|пререквизит', r'условия перехода|требования'),
    (r'дисциплин|предмет|курс|изуча|препода', r'^дисциплины специализации'),
    (r'проект', r'пример\w* проект'), (r'литератур|читать|книг', r'литератур'),
    (r'кем|работать|выпускник|професси|позици', r'позиции и задачи'),
    (r'компетенц|навык|научу', r'компетенции'), (r'преимуществ|почему', r'преимущества|почему'),
    (r'суть|описани|о ч[её]м|расскажи|что за|что такое|чему посвящ', r'^описание$'),
)
COURSE_NO = re.compile(r'\b(\d+|перв\w*|втор\w*|трет\w*|четв[её]рт\w*)(?:-?(?:го|й|ого|м|ом))?\s+курс')
FORM = (
    (r'(?:выход|выйти|верну)\w* из академ', 'выход'),
    (r'академическ\w* отпуск|академотпуск|в академ\b', 'уход'),
    (r'отчислени', 'отчисление'), (r'объяснительн', 'объяснительн'),
    (r'на имя|академическ\w* руководител', 'на имя академического'),
)


def course_number(q):
    match = COURSE_NO.search(q)
    if not match:
        return None
    if match[1].isdigit():
        return int(match[1])
    return 1 + ('перв', 'втор', 'трет', 'четв').index(match[1][:4])


def _category(q):
    if re.search(r'бланк|образец заявлени|шаблон заявлени|заявлени\w* (?:на|об|о|для)', q):
        return 'forms'
    if re.search(r'онлайн.сервис|электронн\w* сервис студент|справк\w* о болезн|куда .*справк\w* .*болезн', q):
        return 'services'
    if (re.search(r'стоимост|стоит|цена|срок\w* оплат|до (?:какого|какой|когда).*оплат|когда (?:нужно )?платить', q)
            and re.search(r'обучен|учит|семестр|курс\w* (?:на )?пад|(?:стоит|цена|стоимость) (?:на )?пад\b', q)
            and not re.search(r'стоит ли|стоит .*(?:брать|выбирать)', q)):
        return 'tuition'
    if re.search(r'пилотн\w* групп|в пилот\b|pilot group', q) and not re.search(r'файл|задани|pdf|лекци\w* \d', q):
        return 'pilot'
    if re.search(r'академическ\w* мобильност|международн\w* мобильност|обмен\w* (?:в|по) вуз', q):
        return 'mobility'
    if re.search(r'онлайн[- ]?курс|mooc|coursera|курс\w* (?:на )?курсер', q):
        return 'online'
    if re.search(r'специализац|\bтрек\w*\b|траектори', q):
        tracks = [key for key, pattern in TRACKS.items() if re.search(pattern, q)]
        if len(tracks) == 1:
            return 'track_' + tracks[0]
    if FIND.search(q):
        return next((name for pattern, name in LINKS if re.search(pattern, q)), None)
    return None


def campus_answer(reader, q):
    if reader.focus or re.search(r'\b(?:wiki|вики)\b', q):
        return None
    key = _category(q)
    if not key:
        return None
    if re.search(r'петербург|питер|нижн\w* новгород|перм[ьи]', q):
        return insufficient('Проверена только московская программа ПАД.', [cite('ПАД · Москва', BASE)])
    navigation = key not in PAGES
    source = 'student_links' if navigation else key
    snap = reader.db.study.snapshot('pad:' + source)
    if not snap or snap['error'] or not recent(snap['checked'], 24 * 7) or not snap['body']:
        return insufficient('Нет свежей копии страницы ПАД.', [cite('ПАД', urljoin(BASE, PAGES[source]), snap)])
    data = snap['body']
    ref = cite(data['title'], data['url'], snap)
    rows = data['sections']
    if navigation:
        entry = next((s for s in rows if s['title'] == key), None)
        if not entry:
            return insufficient('Ссылка на этот раздел не найдена в каталоге ПАД.', [ref])
        return evidence(entry['text'] + ' · раздел сайта ПАД', [*entry['links'], ref])
    if key == 'tuition':
        if (re.search(r'скидк|должен|мне заплатить|кредит|компенсац|возврат|плат[её]ж прош[её]л|проживани|общежити', q)
                or re.search(r'\b20(?!26\b|27\b)\d\d\b|\b2027\s*[-/]\s*(?:20)?28\b', q)):
            return insufficient('Могу проверить только опубликованную стоимость и сроки на 2026/27 учебный год.', [ref])
        if re.search(r'когда|дат[ауые]|до как|срок|до скольки', q):
            term = re.search(r'\b(перв\w*|втор\w*|\d+)(?:-й)? семестр', q)
            if term and term[1].isdigit() and term[1] not in ('1', '2'):
                return insufficient('Уточни первый или второй семестр.', [ref])
            prefix = ('перв' if term[1].startswith(('перв', '1')) else 'втор') if term else ''
            rows = [s for s in rows if 'семестр' in s['title'] and s['title'].startswith(prefix)]
        else:
            number = course_number(q)
            rows = [s for s in rows if 'курс' in s['title'] and (number is None or s['title'] == f'{number} курс')]
    elif key == 'forms':
        pattern = next((label for intent, label in FORM if re.search(intent, q)), None)
        if pattern:
            rows = [s for s in rows if pattern in s['title'].casefold()]
        elif re.search(r'заявлени\w* (?:на|о|об|для) ', q):
            return insufficient('Проверь список доступных бланков ПАД. Точный шаблон не найден.', [ref])
    elif key == 'online':
        n = course_number(q)
        if n is not None:
            rows = [s for s in rows if str(n) in re.findall(r'\d+', s['title'])]
    elif key.startswith('track_'):
        pattern = next((heading for intent, heading in TRACK_SECTIONS if re.search(intent, q)), None)
        if not pattern and FIND.search(q):
            return evidence(data['title'], [ref])
        rows = [s for s in rows if pattern and re.search(pattern, s['title'], re.I)]
    elif key == 'mobility':
        if FIND.search(q):
            return evidence(data['title'], [ref])
        pattern = (r'зачем' if re.search('зачем|почему', q) else
                   r'выборе курсов' if re.search(r'курс|дисциплин', q) else
                   r'шаблоны' if re.search('шаблон|документ', q) else
                   r'международная' if re.search(r'что такое|как устроен|расскажи', q) else None)
        rows = [s for s in rows if pattern and re.search(pattern, s['title'], re.I)]
    elif key == 'pilot' and re.search(r'прош[её]л ли|попал ли|мои баллы|проходной|точн\w* дат|сколько мест|кто вед', q):
        return insufficient('В описании пилотной группы есть общие условия отбора. Эти данные не подтверждены.', [ref])
    if not rows:
        return insufficient('На странице программы нет подтверждения для этого вопроса.', [ref])
    heading = 'Стоимость и сроки оплаты на 2026/27 учебный год' if key == 'tuition' else data['title']
    text = '\n'.join([heading, *(s['text'] for s in rows)])
    links = [link for row in rows for link in row.get('links', [])]
    return evidence(text, [ref, *links[:8]])

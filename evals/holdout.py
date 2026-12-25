"""Sealed acceptance set. These questions and expectations must never reach a model together."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Challenge:
    family: str
    fact: str
    question: str
    followup: str = ''
    card: bool = False


# Independent semester. The exam is graded in whole points.
FACTS = dict(previous=3, practice=7, quiz=5, weight='0.4', exam_weight='0.6',
             old='2027-01-11', due='2027-01-16', other_due='2027-01-14',
             titles=('Указатели', 'Строки'), minutes=(18, 42),
             reason='проверка оборудования', book='Памятка по адресам',
             hint='проверить границы массива', mistake='разыменование пустого указателя')

CASES = (
    Challenge('changes', 'date', 'К какому дню по последней записи нужно сдать указатели?', card=True),
    Challenge('changes', 'old_date', 'На какую дату изначально назначали сдачу работы по указателям?', card=True),
    Challenge('changes', 'cause', 'С чем связан перенос сдачи работы по указателям?', card=True),
    Challenge('changes', 'delta', 'Когда сдавали указатели по старому расписанию и когда сдаём теперь?', card=True),
    Challenge('changes', 'value', 'Покажи, с какого балла на какой исправили мой практикум по C++.'),
    Challenge('changes', 'cause', 'Посмотри историю дедлайна в этой карточке.', 'А чем объяснили перенос?', card=True),
    Challenge('priority', 'short', 'До следующей пары всего двадцать минут. Что успею закрыть по плюсам?'),
    Challenge('priority', 'urgent', 'Что по C++ надо сдавать раньше: указатели или строки?'),
    Challenge('priority', 'short_time', 'Выбери самое быстрое из моих заданий по C++ и назови время в минутах.'),
    Challenge('priority', 'urgent', 'Покажи задания по C++.', 'Срок сдачи какого из них наступит первым?'),
    Challenge('priority', 'short', 'В какое задание по плюсам уложусь за 25 минут?'),
    Challenge('priority', 'urgent', 'Расставь мои открытые работы по C++ по близости дедлайна. Что идёт первым?'),
    Challenge('outlook', 'score', 'Как оценён мой практикум по плюсам в свежей ведомости?'),
    Challenge('outlook', 'gap', 'Каков разрыв между десяткой и моей оценкой за практикум C++?'),
    Challenge('outlook', 'goal', 'Дотянусь до 9 за курс по плюсам при максимуме за экзамен?'),
    Challenge('outlook', 'weak', 'Сравни практикум по C++ и квиз по матану: какой балл ниже и на чём основан вывод?'),
    Challenge('outlook', 'unknown_score', 'Есть в ведомости моя оценка за лабораторную № 7 по C++?'),
    Challenge('outlook', 'score', 'Посмотрим мою ведомость по C++.', 'Какой результат у практикума?'),
    Challenge('what_if', 'required', 'Хочу итог не ниже 6 по C++. На какой минимум писать экзамен?'),
    Challenge('what_if', 'if10', 'Если экзамен по плюсам сдать на максимум, каким окажется итог?'),
    Challenge('what_if', 'if5', 'Предположим, экзамен по C++ я сдам на пять. Какой балл за курс получится?'),
    Challenge('what_if', 'diff', 'Насколько увеличится мой итог по C++, если на экзамене получить 8 вместо 4?'),
    Challenge('what_if', 'if8', 'Если за экзамен по C++ я получу 5, какой будет итог?', 'А если на восемь?'),
    Challenge('what_if', 'if4', 'По ведомости C++ какой будет итог при экзамене на четвёрку?'),
    Challenge('preparation', 'material', 'Как называется сохранённая у меня памятка для темы указателей?'),
    Challenge('preparation', 'hint', 'Какую проверку предлагает мой конспект по указателям перед сдачей?'),
    Challenge('preparation', 'mistake', 'Какая ошибка отмечена в последней попытке по указателям?'),
    Challenge('preparation', 'material_error', 'Что я сделал неправильно в последней попытке по указателям и какую мою памятку открыть для повтора?'),
    Challenge('preparation', 'mistake', 'Напомни мои материалы к указателям.', 'А на чём я ошибся в последний раз по этой теме?'),
    Challenge('preparation', 'missing_material', 'Есть у меня сохранённый конспект по семафорам? Если есть, назови его.'),
)

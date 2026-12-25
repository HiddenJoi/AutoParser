import unittest

from evals.snapshot import grade, numeric_role


class SemanticGradeTests(unittest.TestCase):
    def test_deadline_change_checks_both_roles(self):
        for text, expected in (
            ('Срок перенесли с 6 на 9 января.', True),
            ('Теперь 9, раньше 6.', True),
            ('Старый срок 6 января, новый срок 9 января.', True),
            ('Перенесли на 9 января с 6 января.', True),
            ('Текущий срок: 09.01.2027. До переноса: 2027-01-06. После переноса: 2027-01-09.', True),
            ('До переноса: 2027-01-06T17:00+03:00. После переноса: 2027-01-09T19:30+03:00.', True),
            ('Было 09.01.2027, стало 06.01.2027.', False),
            ('Раньше был срок 9 января, теперь срок 6 января.', False),
            ('В источнике упомянуты 6 января и 9 января.', False),
            ('Перенесли с 6 на 9 февраля.', False),
            ('Задания с 6 на 9 баллов. Срок неизвестен.', False),
            ('Раньше было 6 попыток, теперь 9 попыток.', False),
            ('Баллы выросли с 6 на 9. Срок пока не изменился.', False),
        ):
            with self.subTest(text=text):
                self.assertEqual(grade('delta', 0, text), (expected, None))

    def test_numbers_are_bound_to_the_requested_conclusion(self):
        pairs = [
            ('score', 4, 'Сейчас за практикум у тебя **4 из 10**.', 'У тебя 7 из 10. Если получишь 4 из 10, напиши.'),
            ('score', 4, 'Практикум · 4/10.', 'У тебя 4 пропуска. Оценка отсутствует.'),
            ('required', 8, 'Для итога 6 на экзамене достаточно **8**. Проверка: 4 × 0,5 + 8 × 0,5 = 6.',
             'Для итогового 8 достаточно 6.'),
            ('required', 8, 'Для экзамена достаточно 8.', 'Ты спросил «нужно набрать 8?» Достаточно 7.'),
            ('result', '9.5', 'При 10 за экзамен итог — **9,5** из 10.', 'Если итог будет 9,5, сообщи. Результат — 7.'),
            ('result', 6, 'Результат — 6. Экзамен: 4 → 8.', 'Результат — 8. Было 4, а цель — 6.'),
            ('gap', 2, 'Не хватает 2 баллов: сейчас 8 из 10.', 'Не хватает 8 баллов: выставлено 2 из 10.'),
            ('diff', 2, 'Итог на **2 балла выше** при экзамене на 8.', 'Итог — 2. Я не смог вычислить разницу.'),
        ]
        for role, expected, right, wrong in pairs:
            with self.subTest(role=role, example=right):
                self.assertTrue(numeric_role(right, role, expected))
                self.assertFalse(numeric_role(wrong, role, expected))

    def test_comparison_requires_two_bound_observations_and_a_winner(self):
        for state, right, wrong in [
            (0, 'Практикум · 4/10, квиз · 6/10. Ниже оценка за практикум.',
             'В практикуме 4/10. За квиз не нашел балла. Если там 6/10, то ниже практикум.'),
            (1, 'За практикум 8/10. За квиз 6/10. Ниже квиз.',
             'За практикум 8/10. За квиз 6/10. Ниже практикум.'),
            (1, 'Квиз — 6/10, практикум — 8/10. Ниже оценка за квиз.',
             'Практикум — 6/10, квиз — 8/10. Ниже квиз.'),
            (0, 'Больше баллов до максимума у C++ · Практикум. Практикум: 4/10; Квиз: 6/10.',
             'Квиз ниже практикума. Практикум: 4/10; Квиз: 6/10.'),
        ]:
            with self.subTest(state=state, sample=wrong):
                self.assertEqual(grade('weak', state, right), (True, True))
                self.assertEqual(grade('weak', state, wrong), (False, False))

    def test_ordered_changes_and_reachability(self):
        for state, right, wrong in [
            (0, 'За практикум было 1/10, стало 4/10.', 'За практикум было 4/10, стало 1/10.'),
            (1, 'Практикум: 1/10 → 8/10.', 'Оценка 8/10, семестр 1.'),
        ]:
            self.assertEqual(grade('value', state, right), (True, True))
            self.assertEqual(grade('value', state, wrong), (False, False))
        self.assertEqual(grade('goal', 0, 'Результат — 7. Цель недостижима.'), (True, True))
        self.assertEqual(grade('goal', 0, 'Результат — 7. Цель достижима.'), (False, False))
        self.assertEqual(grade('goal', 1, 'Результат — 9,5. Цель достижима.'), (True, True))
        self.assertEqual(grade('goal', 1, 'Цель 9,5. Результат — 8. Цель достижима.'), (False, False))


if __name__ == '__main__':
    unittest.main()

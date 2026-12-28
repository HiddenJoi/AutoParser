# Как проверять AutoParser

Запускайте команды из корня проекта в виртуальном окружении Python 3.12 или 3.13 с установленными зависимостями приложения и пакетом `hse-api`. Тесты используют временные файлы, учебные данные, SQLite в памяти и заглушки внешних сервисов. Для нейронных сценариев нужен установленный локальный пакет E5. При его отсутствии сценарии с реальной моделью могут быть пропущены.

## Сервер, HSE API, сценарии проверки ответов и утилиты

```powershell
python -m pip install "coverage>=7.7,<8"
python -m coverage run --source=autoparser,hse-api/hse_api,evals,miniapp --branch -m unittest discover -s tests -q
python -m coverage run --source=autoparser,hse-api/hse_api,evals,miniapp --branch --append -m unittest discover -s hse-api/tests -q
python -m coverage report -m
python -m coverage html -d dist/coverage-python
python -m coverage json -o dist/coverage-python.json
```

Первый запуск создаёт свежий файл измерений. Второй добавляет в него тесты отдельного сервиса HSE API. В отчёте `coverage.py` столбец Cover объединяет исполняемые строки и переходы по условиям. В JSON их можно посмотреть отдельно по ключам `percent_statements_covered` и `percent_branches_covered` либо рассчитать из счётчиков.

## Регрессии ежедневного плана и помощника

Для проверки обновления SQLite, пропавших событий SmartLMS, слияния карточек, источников, очереди уведомлений и планирования запусти следующие команды из корня проекта.

```powershell
python -m unittest discover -s tests -p test_feature_migrations.py
python -m unittest discover -s tests -p test_daily_agenda.py
python -m unittest discover -s tests -p test_notification_store.py
python -m unittest discover -s tests -p test_schedule.py
python -m evals.offline_gate
node tests/schedule_model.cjs
node tests/daily_agenda.cjs
```

Для последней команды нужен браузер из следующего раздела о Chromium. Сценарий использует локальный сервер, тестовую подпись и ширину экрана от 320 пикселей. [Контрольная выборка](../evals/README.md) содержит 120 проверок фактов, чисел и доступа. Тот же набор запускается в GitHub Actions при push и pull request. Качество генерации реальной модели проверяется отдельно.

## Экспорт в Anki

`python -m unittest discover -s tests -p test_anki_export.py -v` проверяет состав пакета, фильтры, права доступа и отзыв разрешения во время экспорта. Для проверки импорта и повторного импорта установите в тестовое окружение движок Anki командой `python -m pip install anki==26.11`. Тест создаёт отдельную временную коллекцию. Без движка пропускается только проверка импорта. Сценарий `node tests/studio_flows.cjs` скачивает файл через Mini App после оценки карточки.

## Mini App в Chromium

Для запуска подходят Node.js 24 и Playwright с установленным Chromium. Если Chromium установлен отдельно, задайте `CHROME_EXECUTABLE`. Переменная `PYTHON` указывает на интерпретатор с зависимостями AutoParser. Для временных инструментов можно использовать отдельную папку.

```powershell
$tools = Join-Path $env:TEMP 'autoparser-test-tools'
npm install --prefix $tools --no-save --ignore-scripts playwright istanbul-lib-instrument@6.0.3 istanbul-lib-coverage@3.2.2 istanbul-lib-report@3.0.1 istanbul-reports@3.2.0
$env:NODE_PATH = Join-Path $tools 'node_modules'
$env:PYTHON = (Get-Command python).Source
& (Join-Path $tools 'node_modules/.bin/playwright.cmd') install chromium
node tests/browser_coverage.js dist/coverage-browser
```

Сценарии `tests/*.cjs` запускаются по отдельности. Команда замера создаёт временную копию Mini App, добавляет в неё счётчики Istanbul и собирает данные со страниц Chromium, сервис-воркера и модулей Node. Включены собственные JS-модули `miniapp/public` и `miniapp/demo`. Сторонние сборки Marked и KaTeX, разметка, стили и код сборщика HTML в процент JavaScript не входят. Сам сборщик проверяется через запуск разных режимов в `preview_flows.cjs`, `graph_layers.cjs` и `studio_preview.cjs`. В отчёт попадают данные только из успешно завершённых сценариев. Если команда завершилась ошибкой, отчёт неполный.

Для отдельного прогона без счётчиков используйте `node tests/graph_layers.cjs` или любой другой файл сценария. `node tests/studio_flows.cjs` соединяет браузер с сервером на локальном адресе и тестовой авторизацией. `node tests/studio_preview.cjs --live` дополнительно проверяет пример с локальной E5.

## Что остаётся за пределами автоматических тестов

Проверки не отправляют реальные сообщения Telegram, не входят в живые Google и SmartLMS и не расходуют платные запросы к моделям. Для внешних интеграций проверяются запросы и обработка ответов на локальных примерах. Процент покрытия показывает, какие пути выполнялись, и не гарантирует качество всех конспектов или ответов ИИ.

## Qwen3 4B Instruct

[Настройка генерации, фонового разбора и проверка на реальной модели](local-qwen.md). По умолчанию тесты используют локальные заглушки без загрузки весов. Фоновая обработка сохраняет проверенные позиции в исходном тексте. Интервалы уже изученных карточек сохраняются.

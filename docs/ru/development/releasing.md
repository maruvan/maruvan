# Выпуск релиза

Это перевод английской страницы [Releasing](../../development/releasing.md), она —
источник. Ссылки на другие страницы документации ведут на их переводы.

Как версия Maruvan готовится и публикуется на PyPI. Сопровождающие готовят релиз
в пул-реквесте; владелец проектов на PyPI публикует его своим токеном и отправляет тег
в репозиторий. Агенты, которые пишут код, готовят релизы, но никогда не публикуют их, не
ставят теги и не работают с токенами.

## Что выпускается

Пять пакетов выпускаются вместе, с одной версией:

| Пакет | Папка | Содержимое |
|---|---|---|
| `maruvan-schemas` | `schemas/` | JSON Schema форматов |
| `maruvan-core` | `packages/maruvan-core/` | модель данных, формат проекта, API плагинов |
| `maruvan-strategies` | `packages/maruvan-strategies/` | встроенные стратегии, детекторы, спецификации инструментов |
| `maruvan-replay` | `packages/maruvan-replay/` | ReplayWeb.page без изменений, под AGPL-3.0-or-later; его ставит дополнение `view` ([ADR-0038](../../adr/0038-local-view.md)) |
| `maruvan` | `packages/maruvan-cli/` | инструмент командной строки; дополнения `browser`, `telegram`, `mcp` и `view` |

Корневой проект `maruvan-workspace` — рабочее пространство для разработки, он никогда не
публикуется; `uv build --all-packages` его пропускает.

Версия записана в восьми местах, и `tests/test_packaging.py` падает, если они расходятся:

- `version` в пяти файлах `pyproject.toml`;
- `__version__` в `packages/maruvan-core/src/maruvan_core/__init__.py`;
- `metadata.version` скилла агента в `integrations/agent/skill/SKILL.md` (затем скопируйте
  скилл в плагин командой `uv run python scripts/sync_plugin_skill.py`);
- `version` плагина Claude Code в `integrations/agent/plugin/.claude-plugin/plugin.json`.

Пакеты закрепляют друг друга через `==` на этой версии, поэтому установка никогда не
смешивает пакеты разных релизов. Закрепления меняются вместе с версией; `uv.lock` тоже
записывает версию, поэтому после повышения версии запустите `uv lock`.

Каждый пакет, кроме `maruvan-replay`, поставляет `LICENSE-MIT` и `LICENSE-APACHE` (копии
файлов из корня репозитория) как записи `License-File`; `maruvan-strategies` поставляет ещё и лицензию
наборов игнорирования grab-site, а `maruvan` — `THIRD_PARTY_LICENSES`, список своих
зависимостей времени выполнения и их лицензий (NFR-LIC-02). В нём же пакеты npm, вошедшие в
страницы интерфейса, а тексты их лицензий — в `serve/ui/licenses.txt`. `maruvan-replay` поставляет
лицензию ReplayWeb.page и ссылки на исходный код точных версий. Чтобы взять более новый
ReplayWeb.page, человек скачивает его архив npm и запускает `scripts/vendor_replay.py`, где
описано, как это сделать; затем обновите версии в README пакета и запустите тесты
`tests/test_view.py` с браузером (AC-21).

## Решения владельца

- **Репозиторий остаётся публичным.** `[project.urls]` каждого пакета указывают на
  `https://github.com/maruvan/maruvan`, а README пакета `maruvan`, то есть страница
  проекта на PyPI, ссылается на документацию там. Если репозиторий когда-нибудь станет
  закрытым, сначала поменяйте эти URL.
- **Проекты на PyPI.** Имена `maruvan`, `maruvan-core`, `maruvan-strategies`
  и `maruvan-schemas` зарегистрированы 2026-12-06 загрузкой версии 0.1.1. Загружайте
  с отдельным токеном на каждый проект, а не с токеном на весь аккаунт. Проект
  `maruvan-replay` зарегистрирован 2026-12-25 загрузкой версии 0.3.0. Новый пакет регистрирует
  его первая загрузка, и токен другого проекта для неё не подходит. Доверенная
  публикация (trusted publishing) из GitHub Actions невозможна, пока Actions выключены для
  аккаунта.

## Подготовка релиза

Выполните эти шаги в одном пул-реквесте от `main`.

1. Задайте новую версию, например `0.1.1`, в восьми местах, перечисленных выше, затем
   обновите lock-файл:

   ```bash
   uv lock
   ```

2. Создайте раздел версии в [`CHANGELOG.md`](../../../CHANGELOG.md):

   ```bash
   uv run python scripts/changelog.py --release 0.1.1
   ```

   Скрипт берёт записи из `Unreleased` и файлы из [`changes/`](../../../changes/README.md),
   удаляет эти файлы, оставляет `Unreleased` пустым и обновляет определения ссылок в конце.
   Записи идут по именам файлов: поставьте важные первыми, объедините записи об одном и том же
   и напишите под заголовком одно-два предложения о том, зачем этот релиз.

   Если релиз сделан из другой ветки, например `release-0.5`, его раздел нужен и в `main`:
   скопируйте его туда и удалите файлы его изменений, иначе следующий релиз назовёт их снова.

3. Обновите документацию, как велит строка о релизе в
   [контрольном списке документации](documentation.md#когда-вы-меняете-код): дорожную
   карту, строку версии в `docs/README.md`, пометки **Planned**, которые уже выполнены,
   и страницу [установки](../getting-started/installation.md).

4. Запустите проверки:

   ```bash
   uv sync --locked
   ```

   ```bash
   uv run python scripts/run_tests.py
   ```

   ```bash
   uv run ruff check . && uv run ruff format --check . && uv run mypy
   ```

   `run_tests.py` запускает [все тесты](testing.md#запуск-тестов). Он называет тесты, которые
   упали только в первый раз: выясните причину до релиза. Проверка лицензий входит в тесты.
   После изменения зависимости запустите её отдельно; с `--write` она обновляет `THIRD_PARTY_LICENSES`:

   ```bash
   uv run python scripts/check_licenses.py
   ```

   Измерьте память обхода на миллион URL (NFR-PERF-06), на macOS или Linux. Замер занимает
   около двух минут и 6 ГБ временного места и завершается ошибкой, если пик выше 500 МБ:

   ```bash
   uv run python scripts/measure_crawl_memory.py
   ```

   Измерьте поиск в пяти миллионах документов (NFR-PERF-08). Замер занимает около пяти минут
   и 5 ГБ временного места и завершается ошибкой, если 5% запросов дольше секунды. Ничего другого
   в это время не запускайте:

   ```bash
   uv run python scripts/measure_search.py --documents 5000000
   ```

   Измерьте распознавание эталонных ссылок (AC-02, NFR-PERF-03). Замер две минуты обращается примерно к 230
   настоящим сайтам и завершается ошибкой, если тип верен меньше чем у 95% ссылок или если 10% ссылок
   распознаются дольше 10 секунд. Посмотрите каждую ссылку с пометкой `WRONG` и замените исчезнувшие в
   `tests/fixtures/reference-links.yaml`:

   ```bash
   uv run python scripts/measure_detection.py
   ```

5. Проверьте зависимости времени выполнения на известные уязвимости (NFR-SEC-04).
   Выгрузите их с хешами из lock-файла, вместе с дополнениями, и проверьте список:

   ```bash
   uv export --package maruvan --all-extras --no-dev --no-emit-workspace --format requirements.txt -q -o /tmp/maruvan-requirements.txt
   ```

   ```bash
   uvx pip-audit --requirement /tmp/maruvan-requirements.txt --require-hashes --disable-pip
   ```

   У страниц интерфейса свои пакеты npm:

   ```bash
   (cd ui && npm audit)
   ```

   Обе проверки не должны найти известных уязвимостей. Уязвимую зависимость обновляют (затем
   снова запустите `uv lock` и проверку лицензий) или, если исправления нет, в примечаниях
   к релизу объясняют, почему она не затрагивает Maruvan.

6. Прогоните тестовые запросы скилла агента (FR-AGT-06, AC-18), как описывает
   [`integrations/agent/README.md`](../../../integrations/agent/README.md): агент со
   скиллом и CLI этого релиза, локальные фикстуры из `tests/`, оценщик для `expect`
   и `global_checks`. Релизу нужно достичь порогов из блока `acceptance` в
   `integrations/agent/evals/evals.yaml`. Запишите в пул-реквест дату, версию, агента
   и результат по каждому случаю.

   Проверьте плагин Claude Code вручную (AC-20): `claude --plugin-dir integrations/agent/plugin`
   с Maruvan этого релиза первым на `PATH`, `/maruvan:archive` на локальной фикстуре из
   `tests/`, на вопрос сервера отвечает человек; снимок должен закончиться сводкой и путём
   к пакету. `claude plugin validate integrations/agent/plugin` должна проходить без
   ошибок. Каталог (marketplace) раздаёт плагин прошлого релиза, пока шаг 5 раздела
   «Публикация» не переведёт его на этот.

7. Соберите пакеты в пустую папку:

   ```bash
   rm -rf dist && uv build --all-packages -o dist
   ```

   В папке десять файлов: wheel и архив исходного кода каждого пакета. Проверьте, что
   PyPI примет метаданные и отрисует README:

   ```bash
   uvx twine check dist/*
   ```

8. Установите wheel-файлы в чистое виртуальное окружение вне рабочей копии, чтобы ничего
   не импортировалось из дерева исходников, и проверьте, что команда работает:

   ```bash
   uv venv /tmp/maruvan-release
   ```

   ```bash
   uv pip install --python /tmp/maruvan-release dist/*.whl
   ```

   ```bash
   (cd /tmp && /tmp/maruvan-release/bin/maruvan describe --json)
   ```

   `describe` должна перечислить все встроенные стратегии. Чтобы проверить, что
   дополнения разрешаются, но не устанавливать их:

   ```bash
   uv pip install --dry-run --python /tmp/maruvan-release "maruvan[browser,telegram,mcp,view] @ file://$PWD/dist/maruvan-0.1.1-py3-none-any.whl" dist/maruvan_*.whl
   ```

9. Влейте пул-реквест.

## Публикация

Владелец публикует из влитого коммита `main` с токеном, который хранится вне репозитория,
например в переменной `UV_PUBLISH_TOKEN` своей оболочки или в связке ключей (keyring).
Никогда не помещайте токен в файл проекта, скрипт или коммит.

1. Соберите пакеты заново из влитого коммита, как в шаге 7, и повторите проверку из
   шага 8. Запишите SBOM релиза в формате CycloneDX (NFR-SEC-04) вне `dist/`, чтобы он не
   загрузился вместе с пакетами:

   ```bash
   uv export --package maruvan --all-extras --no-dev --format cyclonedx1.5 --preview-features sbom-export -q -o /tmp/maruvan-0.1.1.cdx.json
   ```

   Так же соберите архив скилла агента для Claude.ai и Claude API (FR-AGT-31):

   ```bash
   uv run python scripts/build_skill_archive.py -o /tmp/maruvan-skill-0.1.1.zip
   ```

   После шага 3 приложите оба файла к релизу GitHub для этого тега.

2. Загрузите пакеты в порядке их зависимостей, чтобы каждое закрепление разрешалось, как
   только появится его пакет:

   ```bash
   uv publish dist/maruvan_schemas-*
   ```

   ```bash
   uv publish dist/maruvan_core-*
   ```

   ```bash
   uv publish dist/maruvan_strategies-*
   ```

   ```bash
   uv publish dist/maruvan_replay-*
   ```

   ```bash
   uv publish dist/maruvan-[0-9]*
   ```

3. Поставьте тег на влитой коммит и отправьте тег в репозиторий:

   ```bash
   git tag -a v0.1.1 -m "Maruvan 0.1.1"
   ```

   ```bash
   git push origin v0.1.1
   ```

4. Проверьте релиз из PyPI на чистой машине или под чистой учётной записью:

   ```bash
   uv tool install maruvan
   ```

   ```bash
   maruvan describe --json
   ```

   Проверьте архив скилла этого релиза на Claude.ai (AC-18, FR-AGT-31): загрузите его
   с включёнными выполнением кода и доступом в сеть и попросите сохранить небольшую
   общедоступную страницу. Claude должен поставить в песочницу эту версию из PyPI,
   спросить перед загрузкой и отдать файл для скачивания.

5. Начните следующую версию разработки, например `0.2.0.dev0`, в новом пул-реквесте
   (шаг 1 подготовки). В том же пул-реквесте укажите новый тег в поле `ref` файла
   `.claude-plugin/marketplace.json`, чтобы каталог раздавал плагин этого релиза
   (ADR-0029); это проверяет `tests/test_claude_plugin.py`. После слияния проверьте, что
   `/plugin install maruvan@maruvan` ставит эту версию.

Опубликованную версию нельзя заменить. Если релиз сломан, отзовите его (yank) на PyPI
и опубликуйте исправленную версию с новым номером.

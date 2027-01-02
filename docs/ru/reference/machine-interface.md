# Машинный интерфейс

Это перевод английской страницы [Machine interface](../../reference/machine-interface.md),
она — источник. Ссылки на другие страницы документации ведут на их переводы.

Maruvan рассчитан на то, чтобы им управляли скрипты, задания CI и ИИ-агенты не меньше, чем
люди. Эта страница — контракт, на который они могут полагаться: вывод JSON, поток событий,
коды выхода, самоописание и схемы JSON Schema. Любое из них меняется только вместе со
схемами и этой документацией (см. [CONTRIBUTING.md](../../../CONTRIBUTING.md)).

Как применять его на практике: [Автоматизация и ИИ-агенты](../guides/automation-and-agents.md).

## Потоки вывода

- **stdout** — для результатов: с `--json` ровно один документ JSON; без него результат
  простым текстом (черновик YAML, список снимков, путь сохранённого снимка).
- **stderr** — для всего, что предназначено человеку: ход работы, предупреждения, ошибки,
  журналы. С `--progress json` в нём вместо этого идёт поток событий (см. [События](#события)).

Поэтому `maruvan run project.yaml --json > result.json` даёт чистый файл JSON, а ход работы
всё равно виден в терминале, если попросить его через `--progress text`.

## Вывод JSON

Каждая команда принимает `--json`. Основные документы:

| Команда | Документ |
|---|---|
| `maruvan version --json` | `maruvan`, `project_formats`, `plugin_api`, `python` |
| `maruvan describe --json` | Самоописание, схема `describe` (см. [describe](#describe)) |
| `maruvan detect URL --json` | Результат распознавания, схема `detection`; список — для нескольких ссылок или `--from-file` |
| `maruvan project new URL --json` | `path`, `text` (YAML), `strategy`, `candidate`, `problems`, а с `--template` ещё его имя в `template` (с версии 0.5) |
| `maruvan project new --from-file FILE -o DIR --json` | `exit_code`, `created`, `ambiguous` (с кандидатами для выбора), `failed` |
| `maruvan project validate PATH --json` | Проблемы по каждому файлу: сообщение, путь к полю, строка, столбец, серьёзность |
| `maruvan run FILE\|NAME --json` | `exit_code`, `message`, `capture`, `project_dir`, `manifest` (схема `manifest`), `changes` (с версии 0.5): сколько объектов `new`, `changed`, `gone`, `returned` и `missing` по сравнению с [предыдущими снимками](storage-and-environment.md#история-проекта), `null` у первого снимка и если сравнить не удалось; `plan` (с `--dry-run`; с `--incremental` ещё `mode`, `parent_capture_id` и `mode_note`), `problems` |
| `maruvan run DIR --json` | `exit_code` и `runs`: по одному результату `run FILE` на проект, с его `path`. Выше порогов подтверждения без `--yes`: код выхода 2 с `message`, `projects`, `estimate`, `plans` |
| `maruvan captures show CAPTURE --json` | Манифест снимка, схема `manifest` |
| `maruvan captures diff PROJECT [FROM] [TO] --json` | С версии 0.5: `project`, `from`, `to`, `counts`, `kinds`, `total`, `items` (`change`, `kind`, `native_id`, `title`, `before`, `after` и другие), `next_cursor`, `screenshots` (с версии 0.7), `errors`; см. [captures diff](cli.md#maruvan-captures-diff) |
| `maruvan captures state PROJECT [CAPTURE\|DAY] --json` | С версии 0.5: `project`, `at`, `counts`, `kinds`, `total`, `items` (`state`, `kind`, `native_id`, `title`, `changed_at`, `version` и другие), `next_cursor`, `errors`; см. [captures state](cli.md#maruvan-captures-state) |
| `maruvan captures timeline PROJECT --json` | С версии 0.7: `project`, `captures` (`capture_id`, `started_at`, `checked`, `counts`, `changes`, `kinds`), `errors`; см. [captures timeline](cli.md#maruvan-captures-timeline) |
| `maruvan captures history PROJECT OBJECT --json` | С версии 0.5: `project`, `object`, `events` (`event`, `capture_id`, `started_at`, `version`, `fields`), `errors`; см. [captures history](cli.md#maruvan-captures-history) |
| `maruvan verify TARGET --json` | `valid` и для каждого снимка `path`, `capture_id`, `valid`, `files`, `bytes`, `problems`; с `--due` ещё `job_id` |
| `maruvan normalize TARGET --json` | `dry_run` и для каждого снимка `capture_id`, `path`, `strategy`, `normalizer`, `status`, `entities`, `added`, `removed`, `changed`, `message` |
| `maruvan project upgrade TARGET --json` | С версии 0.5: `exit_code`, `dry_run` и для каждого файла в `files` `path`, `from`, `to`, `changed`, `backup`, `problems` или `error` |
| `maruvan templates list --json` | С версии 0.5: `folder` и `templates` (`name`, `title`, `description`, `for`, `scope`, `project`, `builtin`, `path`, `valid`, `problems`) |
| `maruvan project export NAME --json` | `path`, `name`, `collection`, `id` и `text` без `--output` |
| `maruvan project import PATH --json` | `storage` и для каждого файла `path`, `valid`, `problems`, `conflict`, `project` |
| `maruvan export TARGET --json` | `path`, `format`, `bytes`, `capture`, `warnings` (предупреждения о персональных данных) |
| `maruvan view TARGET --json` | Одна строка, когда просмотр готов: `url`, `capture`, `mode` (`replay` или `static`), `opened`, `pid`. Дальше команда работает до SIGINT или SIGTERM |
| `maruvan serve --json` | Одна строка, когда сервер готов: `url`, `storage`, `opened`, `pid`. Дальше команда работает до SIGINT или SIGTERM. Её API внутренний до версии 1.0 и может измениться в любой версии |
| `maruvan search QUERY --json` | `query`, `total`, `results` (`entity_id`, `capture_id`, `kind`, `url`, `title`, `snippet`, `page` и другие), `next_cursor`, `index`; с `--facets` (с версии 0.4) — `facets`: у каждого имени `total` и `values` (`value`, `count`) |
| `maruvan annotations list --json` | `annotations`: `id`, `target`, `text`, `tags`, `author`, `created_at`, `updated_at`, `in_storage`. Файл `annotations export` следует схеме `annotations` |
| `maruvan reindex --json` | `exit_code`, `search`: `path`, `captures`, `added`, `removed`, `entities`, `busy`, `errors`, `documents` (с версии 0.4); без `--search-only` также `catalog` и `history` (с версии 0.5): `projects`, `captures`, `errors` |
| `maruvan tools status --json` | Внешние инструменты с их статусом, версией и стратегиями, которые их используют |

С `--json` команда `maruvan run` ничего не пишет в stderr, если не задан `--progress` или
`--debug`.

## События

`maruvan run --progress json` пишет в stderr по одному объекту JSON на строку. Каждая
строка следует схеме `event`. Инструмент `job_status` [MCP-сервера](mcp.md#задания) возвращает
те же события; server-sent events запланированного сервера тоже будут следовать этой схеме.

```json
{"ts": "2026-11-28T10:00:05Z", "event": "progress", "phase": "files", "done": 340, "total": 1240, "bytes": 52428800, "current": "https://example.org/a.pdf", "level": "info", "message": null}
{"ts": "2026-11-28T10:00:06Z", "event": "wait", "seconds": 120, "level": "info", "message": "429 Too Many Requests"}
{"ts": "2026-11-28T11:00:00Z", "event": "finished", "exit_code": 0, "state": "completed"}
```

Общие поля: `ts` (время UTC), `event` (тип), `level` (`debug`, `info`, `warning`, `error`),
`message`, `project`, `job_id` и `data` с подробностями, свойственными событию. Могут
появиться новые поля; пропускайте те, которых не знаете.

| Событие | Значение | Важные поля |
|---|---|---|
| `progress` | Работа продвинулась. Идущий снимок присылает его не реже раза в 2 секунды: если стратегия молчит дольше, последний прогресс приходит снова с `data.repeat` (но не во время `wait` и состояния `waiting`) (FR-STR-17) | `phase`, `done`, `total`, `bytes`, `current` |
| `warning` | Есть на что посмотреть; запуск продолжается | `message` |
| `error` | Не удался элемент или весь запуск | `message` |
| `wait` | Пауза: `Retry-After`, отстающая база данных вики, переподключение, мало памяти, диск ниже запаса (тогда ещё `state` `waiting`, а затем `running`, когда снимок продолжается) | `seconds` (обязательно) |
| `blocked` | Источник блокирует запросы или жёстко их ограничивает. Зарезервировано: текущие стратегии вместо этого завершают такой запуск с кодом выхода 7 и классом `blocked` или `quota` | `message` |
| `awaiting_input` | Нужен ввод пользователя. Зарезервировано для интерактивного входа | `message` |
| `state` | Задание сменило состояние | `state` (обязательно): `queued`, `running`, `paused`, `waiting`, `awaiting_input`, `completed`, `partial`, `failed`, `cancelled` |
| `log` | Запись журнала: вехи на уровне `info`, подробности на уровне `debug`. Закрытый сегмент WARC приходит как событие `log` с `data.warc_segment` (путь, размер, sha256) | `level`, `message`, `data` |
| `finished` | Запуск закончился. После ошибки `data.error_class` называет её [класс](#классы-ошибок) (с версии 0.2) | `exit_code` (обязательно), `state` |

### Журнал задания в пакете

Каждый снимок хранит события своих запусков в `data/logs/maruvan.jsonl`, по одному
событию на строку в той же схеме (FR-JOB-10). В журнале события от начала запуска, ещё до
открытия пакета, до запечатывания пакета, поэтому манифесты BagIt его покрывают:

- сообщения `debug` не попадают в журнал: они идут на каждый запрос;
- `progress` сохраняется раз в 10 секунд для каждой фазы, плюс последнее событие фазы;
- секретные параметры и пароли в URL маскируются, папка снимка становится `<capture>`,
  а домашняя папка — `~`, как в журналах внешних инструментов;
- последнее событие `finished` идёт после запечатывания и в журнал не попадает; статус
  есть в манифесте. Частичный снимок, сохранённый для продолжения, получает события
  `error` и `finished` остановленного запуска, а следующий запуск дописывает тот же файл.

Манифест перечисляет файл с ролью `log`.

## Коды выхода

| Код | Имя | Значение | Что делать |
|---|---|---|---|
| 0 | `ok` | Успех | — |
| 1 | `error` | Ошибка во время работы | Прочитайте сообщение; `--debug` показывает трассировку. Если соединение оборвалось или истекло время ожидания, а повторы кончились (`error_class` — `network`), стратегия, которая умеет продолжать, сохраняет свой снимок `.partial`, если уже что-то сохранено: чтобы продолжить, запустите ту же команду снова (для сайта, который перестал отвечать, — когда он снова отвечает). Если файл снимка нельзя записать (`cannot write …`: диск полон, [путь слишком длинный](storage-and-environment.md#длинные-пути-в-windows)), сначала устраните причину из сообщения |
| 2 | `usage` | Нужен выбор или аргументы неверны, например подходят несколько стратегий, а не задан ни `--strategy`, ни `--policy` | Выберите и запустите снова |
| 3 | `partial` | Частичный результат: снимок остановился раньше или заведомо не содержит части элементов, например достигнуто ограничение; см. `coverage` в манифесте. Для `maruvan reindex`: некоторые снимки не удалось прочитать, и их нет в поисковом индексе, каталоге или истории проекта (`errors`). Для `maruvan cite --collection`: у некоторых проектов ещё нет завершённого снимка (`missing`) | Проверьте. Снимок закончен: чтобы получить больше, поднимите ограничения и запустите снова — начнётся новый снимок с самого начала. Обход `web.site.http` с `continue_partial: true` берёт сохранённое из этого снимка и не загружает его повторно. Для `reindex` исправьте или удалите перечисленные снимки и запустите его снова |
| 4 | `needs_access` | Нужна авторизация или ввод пользователя: HTTP 401, отказ при входе, право, которого, по словам источника, не хватает. Или нет обязательного внешнего инструмента | Добавьте учётные данные или установите инструмент (`maruvan tools status`), затем запустите снова |
| 5 | `invalid` | Проверка не прошла: файл проекта; `verify` нашёл пропавший, изменённый или неучтённый файл; `captures diff` или `captures state` назвали повреждённый снимок | Исправьте файл; восстановите повреждённый снимок из копии |
| 6 | `conflict` | Проект уже выполняется, сохранённая копия отличается от внешнего файла, `credentials` не те, с которыми начат прерванный снимок, выходной файл уже существует, другой процесс меняет поисковый индекс (`maruvan reindex`), или хранилище переносят | Подождите или используйте `--force`; для `reindex` запустите его позже; при других учётных данных верните прежние или используйте [`--fresh`](../guides/large-captures.md#остановка-и-продолжение) |
| 7 | `blocked` | Источник блокирует запросы или жёстко ограничивает их скорость: HTTP 403 без названной причины, 451 (закрыто по требованию закона, часто для страны), 429 после повторов, проверка на бота. Или исчерпана квота API. Стратегия, которая умеет продолжать, сохраняет свой снимок `.partial`, если уже что-то сохранено; остальные стратегии ничего не сохраняют | Подождите и запустите ту же команду снова: снимок, который умеет продолжаться, продолжится с места остановки. При 403 и 451 попробуйте [прокси](../guides/websites.md#сайты-которые-блокируют-вашу-сеть), которым вы вправе пользоваться |
| 8 | `unavailable` | Ресурс недоступен: удалён, не найден, закрыт или не отвечает. Или нет на месте хранилища: не подключён его диск | Для хранилища: подключите диск и запустите ту же команду снова. Если сервер пропал посреди снимка (`error_class` — `unreachable`), снимок `.partial` стратегии, которая умеет продолжать, остаётся: чтобы продолжить, запустите ту же команду позже |
| 130 | — | Прервано через Ctrl+C | Запустите ту же команду снова, чтобы продолжить |

Список (без 130) есть и в `maruvan describe --json`, в `exit_codes`. Значения кодов
определены в `maruvan_core.exitcodes.ExitCode`.

### Классы ошибок

Запуск, который закончился ошибкой, называет ещё и её класс, потому что один код выхода
объединяет несколько причин (с версии 0.2, FR-JOB-15). Это `error_class`
в результате `maruvan run --json`, `data.error_class` в событии `finished` и `error.class`
задания в `maruvan jobs show --json`:

| Класс | Код выхода | Значение |
|---|---|---|
| `usage` | 2 | Нужен выбор, или параметр неверен |
| `access` | 4 | Не хватает входа, права или инструмента |
| `conflict` | 6 | Проект уже выполняется, его сохранённая копия отличается, или прерванный снимок начат с другими учётными данными |
| `blocked` | 7 | Источник отказывает этой сети или ограничивает её запросы |
| `quota` | 7 | Исчерпана квота ключа API. Она вернётся со временем; прокси не поможет |
| `unavailable` | 8 | Ресурс удалён, не найден или закрыт |
| `unreachable` | 8 | Источник не отвечает: DNS, соединение, сертификат |
| `storage` | 8 | Хранилища нет на месте |
| `network` | 1 | Соединение оборвалось или истекло время ожидания, в том числе после повторов |
| `error` | 1 | Всё остальное |

В результате запуска без ошибки `error_class` равен `null`. Могут появиться новые классы;
для незнакомых ориентируйтесь на код выхода.

## describe

`maruvan describe --json` сообщает скрипту или агенту, что умеет эта установка, чтобы им не
приходилось угадывать:

| Ключ | Содержимое |
|---|---|
| `schema` | `maruvan.describe/1` |
| `maruvan_version` | Версия Maruvan |
| `project_formats` | Версии файла проекта, которые читает этот релиз: `["1.0", "1.1", "1.2"]` |
| `plugin_api` | Версия API плагинов |
| `plugin_api_oldest` | Самая старая версия API плагинов, чьи плагины загружает этот релиз (FR-PLG-02) |
| `strategies` | Каждая установленная стратегия: `id`, `version`, `title` и `description` (`ru`, `en`), `resource_types`, `capabilities`, `experimental`, `requires` и `optional_requires` (`browser`, `tool:NAME`), `options_schema` (JSON Schema для `strategy.options`), `available` с `unavailable_reason`, когда обязательного инструмента нет на этом компьютере, `plugin` (дистрибутив), `produces` (см. ниже), `plugin_api` (версия API, для которой она написана), `permissions` (`network`, `browser`, `docker`, `credentials:KIND`), `adjustable_options` (параметры, новое значение которых принимает прерванный снимок при продолжении) и `distribution` (`name`, `version`, `author`, `license`, `url`) |
| `disabled_plugins` | Отключённые плагины с `group`, `name`, `distribution` и `reason`: написанные для другой версии API плагинов или не загружающиеся (FR-PLG-02) |
| `tools` | Внешние инструменты: статус на этом компьютере, версия, лицензия, подсказка по установке, `installable` (его может установить `maruvan tools install`), у инструмента в контейнере `image` и `engine`, который его запускает, и `used_by` (стратегия, обязателен инструмент или нет); те же данные, что в `maruvan tools status --json` |
| `exit_codes` | `code`, `name`, `meaning` |
| `events` | Типы событий |
| `defaults` | Сетевые настройки по умолчанию: `robots_policy`, `per_host_rps`, `per_host_connections`, `mask_cookies`, `timeouts`; пороги подтверждения пакетного запуска |
| `schemas` | Имена и `$id` схем JSON Schema |

`produces` стратегии говорит, что содержат её снимки, чтобы программа просмотра или скрипт
знали, как их читать (стратегия из плагина может его не указывать):

| Ключ | Содержимое |
|---|---|
| `kinds` | Виды нормализованных сущностей, например `["channel", "media", "message"]` |
| `platform` | `platform` сущностей; `null` для открытого веба |
| `entity_schema` | `$id` схемы сущности |
| `extra_schema` | `$id` схемы JSON Schema для `extra`, с одним определением на вид в `$defs` |
| `formats` | Необработанные файлы, структуру которых не выдаёт тип MIME: `pattern` (путь под `data/`, `*` совпадает и с `/`), `schema` (идентификатор формата), `description` |

Манифест каждого снимка называет те же схемы для своих файлов; см.
[схемы данных](../concepts/capture-package.md#схемы-данных).

Описание стратегий для человека — [справка по стратегиям](strategies.md), созданная из тех
же данных.

## Схемы JSON

Форматы описаны схемами JSON Schema (draft 2020-12) в пакете `maruvan-schemas`. Это
контракты: несовместимое изменение получает новую старшую версию и новый файл; младшая
версия только добавляет необязательные поля.

| Имя | `$id` | Что описывает |
|---|---|---|
| `project` | `urn:maruvan:schema:project:1.0` | Файл проекта `project.yaml` — см. [Файл проекта](project-file.md) |
| `template` | `urn:maruvan:schema:template:1.0` | Что шаблон проектов говорит о себе (с версии 0.5); остальные его разделы следуют `project` — см. [Шаблоны](project-file.md#шаблоны) |
| `manifest` | `urn:maruvan:schema:manifest:1.0` | Манифест снимка `maruvan.json` — см. [Пакет снимка](../concepts/capture-package.md) |
| `entity` | `urn:maruvan:schema:entity:1.0` | Нормализованная сущность в `entities.jsonl.gz` |
| `checked` | `urn:maruvan:schema:checked:1.0` | Объект, который снимок проверил и не сохранил, в `checked.jsonl.gz` (с версии 0.5); у состояния `same` поле `capture` называет снимок, где лежит его содержимое, у `gone` — снимок, который не нашёл его первым |
| `detection` | `urn:maruvan:schema:detection:1.0` | Результат распознавания с кандидатами и оценками стратегий |
| `event` | `urn:maruvan:schema:event:1.0` | Одно событие `--progress json` |
| `describe` | `urn:maruvan:schema:describe:1.0` | Вывод `maruvan describe --json` |
| `extra/<strategy id>` | `urn:maruvan:schema:extra:<strategy id>:1.0` | `extra` сущностей одной встроенной стратегии: по одному определению на вид в `$defs` |

Версия манифеста — 1.2: 1.1 добавила к 1.0 `schema` и `extra_schema` у артефактов, 1.2
(с версии 0.5) — `mode` и `coverage.checked`. Файл схемы и его `$id` остаются `1.0`, потому что младшая версия только добавляет необязательные поля.

Загружайте схемы из Python по имени или по `$id`:

```python
import maruvan_schemas

schema = maruvan_schemas.load("project")
extra = maruvan_schemas.by_id("urn:maruvan:schema:extra:telegram.channel.preview:1.0")
```

Файлы лежат в [`schemas/src/maruvan_schemas/json/`](../../../schemas/src/maruvan_schemas/json/);
корректные примеры — в [`tests/fixtures/`](../../../tests/fixtures/).

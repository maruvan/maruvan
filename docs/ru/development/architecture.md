# Архитектура

Это перевод английской страницы [Architecture](../../development/architecture.md), она —
источник. Ссылки на другие страницы документации ведут на их переводы.

Maruvan — монорепозиторий на Python, устроенный как
[рабочее пространство uv](https://docs.astral.sh/uv/concepts/projects/workspaces/).
Одна библиотека ядра обслуживает все формы продукта. Сегодня эта форма — командная строка;
сервер, интеграции с агентами и графический интерфейс будут тонкими слоями над тем же
ядром ([ADR-0010](../../adr/0010-cli-and-repository.md), [ADR-0015](../../adr/0015-cli-first.md)).

## Пакеты

```mermaid
flowchart TB
    CLI["maruvan<br/>(packages/maruvan-cli)"] --> CORE["maruvan-core<br/>(packages/maruvan-core)"]
    CLI --> STR["maruvan-strategies<br/>(packages/maruvan-strategies)"]
    STR --> CORE
    CORE --> SCH["maruvan-schemas<br/>(schemas)"]
    CORE -. файлы для браузера .-> RPL["maruvan-replay<br/>(packages/maruvan-replay)"]
    PLG["third-party plugins"] -. entry points .-> CORE
    STR -. entry points .-> CORE
```

| Пакет | Папка | Ответственность |
|---|---|---|
| `maruvan-schemas` | `schemas/` | JSON Schema публичных форматов: проект, манифест, сущность, распознавание, событие, describe. `maruvan_schemas.load(name)` возвращает схему. |
| `maruvan-core` | `packages/maruvan-core/` | Модель данных, формат проекта, распознавание, модуль запуска, хранилище, пакет снимка, запись WARC и WACZ, HTTP-слой, учётные данные, события, API плагинов. Без стратегий и без CLI. |
| `maruvan-strategies` | `packages/maruvan-strategies/` | Встроенные стратегии и детекторы, зарегистрированные через точки входа, как любой плагин. Необязательное дополнение `browser` добавляет Playwright для `web.page.browser`. |
| `maruvan` | `packages/maruvan-cli/` | Команда `maruvan` (Typer). Тонкий слой над ядром: разбирает аргументы, печатает результаты и события, переводит ошибки в коды выхода. Модуль `mcp` этого пакета — MCP-сервер `maruvan mcp` с необязательным дополнением `mcp` ([ADR-0028](../../adr/0028-mcp-server.md)); он запускает снимки процессами `maruvan run`. |
| `maruvan-replay` | `packages/maruvan-replay/` | ReplayWeb.page и его сервис-воркер без изменений, под AGPL-3.0-or-later. Кода на Python нет: `maruvan_core.viewer` находит папку и отдаёт файлы браузеру, никто её не импортирует. Пакет ставит дополнение `view` пакета `maruvan` ([ADR-0038](../../adr/0038-local-view.md)). |

Корень рабочего пространства (`pyproject.toml`) не публикуется. `pip install .` из рабочей
копии ставит все пять пакетов.

Вне пакетов, в `integrations/agent/`, лежат скилл агента (`skill/`: `SKILL.md`, заметки по
видам ресурсов, примеры) и его тестовые запросы (`evals/evals.yaml`). Скилл управляет CLI
и берёт стратегии из `maruvan describe --json`; `tests/test_agent_skill.py` следит, чтобы
скилл не расходился с CLI.

**Planned:** `packages/maruvan-server` (локальный сервер интерфейса) и `ui/` (0.3),
`desktop/` (0.7). См. [дорожную карту](../roadmap.md).

## Модули ядра

Все — в `packages/maruvan-core/src/maruvan_core/`:

| Модуль | Что делает |
|---|---|
| `project.py` | Безопасный разбор YAML файла `project.yaml` с позициями строк, проверка по схеме проекта и по схеме параметров стратегии, подстановка `${VAR}` |
| `detect.py` | Распознавание: нормализация URL, детекторы с общим бюджетом запросов (`ProbeContext`), кандидаты и оценки стратегий |
| `drafts.py` | Выбор стратегии по результату распознавания (`choose`) и черновик `project.yaml` для `maruvan project new` |
| `runner.py` | `run_project`: весь ход `maruvan run` (см. ниже) |
| `storage.py` | Устройство хранилища (коллекции, проекты, снимки), регистрация проектов и блокировка на каждый проект |
| `package.py` | `PackageWriter`: пакет BagIt, который пишется в `.partial` и завершается атомарным переименованием |
| `warc.py` | `WarcRecorder` (WARC 1.1, ротация, записи revisit), маскирование секретов в заголовках и URL, `repair_warc` |
| `web.py` | Раскладка WACZ внутри `data/web/`: SURT, индекс CDXJ, `pages.jsonl`, `datapackage.json` |
| `http.py` | `HttpSession` поверх httpx: повторы, `Retry-After`, перенаправления, ограничения размера, прокси, клиентские сертификаты, cookies, переопределение хостов, запись каждого обмена в WARC |
| `context.py` | `JobContext` — объект, который получает стратегия |
| `credentials.py` | Профили браузера, клиентские сертификаты, импортированные cookies, пароли и ключи с их сайтами на этом компьютере; `Credentials` раскрывает только те ссылки, которые перечислены в проекте |
| `cookies.py` | Файлы `cookies.txt` и `LoginCookieJar`, который не выпускает cookies входа за пределы их сайтов ([ADR-0035](../../adr/0035-cookies-import.md)) |
| `secretstore.py` | Секреты учётных данных в хранилище секретов операционной системы, через библиотеку `keyring` ([ADR-0034](../../adr/0034-os-keyring.md)) |
| `events.py` | `Emitter` событий хода работы и событий задания (схема `event`) |
| `describe.py` | Документ `maruvan describe --json` |
| `registry.py` | Поиск стратегий, детекторов, нормализаторов и хуков обхода по точкам входа |
| `plugin_api.py` | API плагинов: `Strategy`, `Detector`, `ResourceCandidate`, `Assessment`, `RunOutput`, `Normalizer`, `CrawlHook` |
| `package_import.py` | `maruvan import`: пакеты с другого компьютера проверяются и попадают в проект с их идентификатором |
| `export.py` | Поиск снимков и их экспорт в WACZ, BagIt ZIP, JSON Lines или CSV; предупреждения о персональных данных |
| `normalize.py`, `rebuilt.py` | `maruvan normalize`: нормализатор строит сущности заново из исходного слоя (`CaptureReader`), они лежат рядом с пакетом с прежними идентификаторами; все читают их через `rebuilt.entities_path` ([ADR-0036](../../adr/0036-normalizers.md)) |
| `warcindex.py` | `WarcIndex`: записи WARC законченного снимка по адресу, для нормализаторов |
| `view.py` | Статический HTML-просмотр снимка (`maruvan export --format html`): страницы, собранные из сущностей, медиафайлы, скопированные с путями пакета, без скриптов |
| `tools.py` | Внешние инструменты: `ToolSpec` из точек входа `maruvan.tools`, `find_tool` (управляемая папка, затем `PATH`, проверка версии), `Tool.run` без оболочки, с журналами, ходом работы и переводом кодов выхода; `maruvan tools status` |
| `crawlstate.py` | Чтение очереди обхода идущего или прерванного снимка (`maruvan captures queue`) |
| `exitcodes.py`, `errors.py` | `ExitCode` и исключения, которые в него переводятся (`UsageError`, `AccessDenied`, `ConflictError`, `Blocked`, `Unavailable`) |
| `ids.py`, `units.py`, `system.py` | ULID с префиксами, размеры и длительности, свободная память машины |

## Ход запуска

`maruvan run project.yaml` вызывает `run_project` из `runner.py`:

1. **Чтение и проверка.** Разбирает файл проекта, проверяет его по схеме проекта и по
   схеме параметров его стратегии, подставляет `${VAR}`. При ошибках возвращает код
   выхода 5 (`invalid`) со строкой и полем.
2. **Выбор стратегии**, если в проекте её нет: запускает распознавание и `choose`.
   Несколько подходящих стратегий без `--policy` дают код выхода 2. Выбор записывается
   в сохранённую копию проекта.
3. **Подготовка.** Проверяет параметры стратегии, раскрывает перечисленные учётные данные,
   решает, какие заголовки маскировать ([ADR-0016](../../adr/0016-cookie-masking.md)),
   собирает `HttpSession` из раздела `network`.
4. **Пробный запуск.** С `--dry-run` вызывает `strategy.estimate` и возвращает план.
   Ничего не пишется.
5. **Регистрация.** Копирует проект в хранилище (`storage.py`), назначает идентификатор
   проекта, находит конфликты с изменённой сохранённой копией. `--no-register --output DIR`
   пропускает этот шаг.
6. **Блокировка и открытие снимка.** Берёт блокировку проекта. Продолжает последний снимок
   `.partial`, если он принадлежит стратегии, которая умеет продолжать, и параметры те же;
   иначе начинает новый `PackageWriter` с `maruvan-resume.json`.
7. **Запуск стратегии.** Собирает `JobContext` (HTTP-сессия, поля WARC `warcinfo`,
   события, учётные данные, флаг `resume`) и ждёт `strategy.run`. Стратегия пишет
   содержимое в пакет и возвращает `RunOutput`.
8. **При прерывании** (Ctrl+C, SIGTERM, непредвиденная ошибка) стратегия, которая умеет
   продолжать, оставляет снимок `.partial` для следующего запуска; иначе снимок
   выбрасывается. После Ctrl+C CLI завершается с кодом 130.
9. **Завершение.** Закрывает объект записи WARC, пишет `data/normalized/entities.jsonl.gz`
   из `RunOutput.entities` (списка или генератора), а остальное из `RunOutput` сохраняет
   в `maruvan-resume.json`. Затем собирает `maruvan.json`, пишет служебные файлы (tag files)
   и контрольные суммы, переименовывает `.partial` в окончательную папку и удаляет
   состояние. Если запуск находит снимок `.partial` с сохранённым `RunOutput`, он не
   запускает стратегию снова, а только завершает пакет.
10. **Отчёт.** Отправляет событие `finished` с кодом выхода: 0, 3 для частичного снимка
    или код, который задала стратегия.

Что попадает в пакет: [пакет снимка](../concepts/capture-package.md).

## Ход распознавания

`maruvan detect URL` и `maruvan project new URL` вызывают `detect` из `detect.py`:

1. Нормализует ввод.
2. Проверяет доступность одним GET (для ссылок HTTP и HTTPS).
3. Вызывает у каждого детектора `match_url` (без сети); затем опрашивает сначала
   специальные детекторы, в порядке оценки и приоритета, а потом общие, как запасной
   вариант.
4. Убирает повторы среди кандидатов и просит каждую стратегию, которая объявляет
   подходящий тип ресурса, оценить (`assess`) каждого кандидата; упорядочивает их по
   баллу, рекомендует лучшую, добавляет время к оценке объёма, а плюсы и минусы даёт на
   языке вызывающего (`language`).

Результат — документ по схеме `detection`.

## Точки расширения

Плагины — это дистрибутивы Python с точками входа. Ядро находит их через
`importlib.metadata`; плагин, который не загрузился, пропускается с предупреждением и не
ломает CLI.

| Группа точек входа | Что даёт | Встроенные примеры |
|---|---|---|
| `maruvan.strategies` | Классы стратегий | `file.http`, `web.site.http`, `wiki.mediawiki.api`, … |
| `maruvan.detectors` | Классы детекторов | `file`, `wordpress`, `wiki`, `telegram`, `web`, … |
| `maruvan.normalizers` | Классы нормализаторов, которые строят сущности из исходного слоя (`maruvan normalize`) | `web_site`, `wiki`, `telegram_preview`, `telegram_mtproto`, `wordpress`, `file_http`, `ftp`, `s3`, `nextcloud`, `yandex_disk`, `gdrive`, `web_page`, `takeout`, `mail` |
| `maruvan.ignore_sets` | Именованные наборы шаблонов URL для `web.site.http` (параметр `ignore_sets`) | Встроены как файлы YAML в `maruvan_strategies/ignore_sets/` |
| `maruvan.crawl_hooks` | Подклассы `CrawlHook` для `web.site.http` (параметр `hooks`) | — |
| `maruvan.tools` | Объекты `ToolSpec` внешних инструментов, которые стратегии запускают отдельными программами | `readpst`, `wparc`, `ydiskarc` в `maruvan_strategies/external_tools.py` |

Версия API плагинов — `0.2` (`PLUGIN_API_VERSION`); плагины, написанные для версий от `0.1`
(`OLDEST_PLUGIN_API`) до `0.2`, загружаются, остальные отключаются с причиной
(`registry.py`, FR-PLG-02). До 1.0 API не стабилен.
Как написать стратегию: [написание стратегии](writing-a-strategy.md).

## Вывод и события

Ядро никогда ничего не печатает. Оно сообщает через события:

- `Emitter` из `events.py` создаёт события (`progress`, `warning`, `error`, `wait`,
  `blocked`, `awaiting_input`, `state`, `log`, `finished`) и передаёт их приёмнику.
- Код ядра и стратегии отправляют сообщения событиями `log`: `info` для ключевых этапов,
  `debug` для подробностей.
- Приёмник выбирает CLI. `console.py` показывает события людям в **stderr**: строку хода
  работы, предупреждения, путь к хранилищу и результат; `-v`, `-q` и `--debug` меняют
  подробность. `--progress json` вместо этого пишет события строками JSON.
- **stdout** несёт только результаты: документы `--json`, планы `--dry-run`, YAML проекта
  от `maruvan project new` без `-o`.

Поля событий и коды выхода: [машинный интерфейс](../reference/machine-interface.md).

## Проектные документы

Целевая архитектура, включая то, что ещё не построено, описана в
[техническом задании](../../02-technical-specification.md) (разделы 4 и 16) и в
[ADR](../../adr/README.md).

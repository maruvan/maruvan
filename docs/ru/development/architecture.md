# Архитектура

Это перевод английской страницы [Architecture](../../development/architecture.md), она —
источник. Ссылки на другие страницы документации ведут на их переводы.

Maruvan — монорепозиторий на Python, устроенный как
[рабочее пространство uv](https://docs.astral.sh/uv/concepts/projects/workspaces/).
Одна библиотека ядра обслуживает все формы продукта: командная строка, интеграции с
агентами и локальный сервер интерфейса — тонкие слои над одним ядром ([ADR-0010](../../adr/0010-cli-and-repository.md), [ADR-0015](../../adr/0015-cli-first.md)).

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
| `maruvan` | `packages/maruvan-cli/` | Команда `maruvan` (Typer). Тонкий слой над ядром: разбирает аргументы, печатает результаты и события, переводит ошибки в коды выхода. Модуль `mcp` этого пакета — MCP-сервер `maruvan mcp` с необязательным дополнением `mcp` ([ADR-0028](../../adr/0028-mcp-server.md)); он запускает снимки процессами `maruvan run`. Модуль `serve` — сервер интерфейса (см. ниже). |
| `maruvan-replay` | `packages/maruvan-replay/` | ReplayWeb.page и его сервис-воркер без изменений, под AGPL-3.0-or-later. Кода на Python нет: `maruvan_core.viewer` находит папку и отдаёт файлы браузеру, никто её не импортирует. Пакет ставит дополнение `view` пакета `maruvan` ([ADR-0038](../../adr/0038-local-view.md)). |

Корень рабочего пространства (`pyproject.toml`) не публикуется. `pip install .` из рабочей
копии ставит все пять пакетов.

Вне пакетов, в `integrations/agent/`, лежат скилл агента (`skill/`: `SKILL.md`, заметки по
видам ресурсов, примеры) и его тестовые запросы (`evals/evals.yaml`). Скилл управляет CLI
и берёт стратегии из `maruvan describe --json`; `tests/test_agent_skill.py` следит, чтобы
скилл не расходился с CLI.

В `ui/` — исходники страниц интерфейса (ниже). **Planned:** `desktop/` (0.7), см.
[дорожную карту](../roadmap.md).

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
| `languages.py`, `locales/` | Языки интерфейса, язык локали и переводы текстов, которые у ядра и стратегий есть на английском и русском ([ADR-0048](../../adr/0048-interface-languages.md)) |
| `package_import.py` | `maruvan import`: пакеты с другого компьютера проверяются и попадают в проект с их идентификатором |
| `export.py` | Поиск снимков и их экспорт в WACZ, BagIt ZIP, JSON Lines или CSV; предупреждения о персональных данных |
| `normalize.py`, `rebuilt.py` | `maruvan normalize`: нормализатор строит сущности заново из исходного слоя (`CaptureReader`), они лежат рядом с пакетом с прежними идентификаторами; все читают их через `rebuilt.entities_path` ([ADR-0036](../../adr/0036-normalizers.md)) |
| `warcindex.py` | `WarcIndex`: записи WARC законченного снимка по адресу, для нормализаторов |
| `search.py`, `query.py` | Поисковый индекс `<хранилище>/search/index.sqlite` (SQLite FTS5): смысл запроса, фильтры, фасеты, результаты ([ADR-0030](../../adr/0030-search-index-fts5.md), [ADR-0045](../../adr/0045-search-everywhere.md)). `file_types.py` говорит, что такое файл для человека |
| `doctext.py` | Текст сохранённых документов для поиска: PDF через `pypdf`, DOCX, ODT и простой текст, в отдельном процессе с пределами времени и памяти ([ADR-0046](../../adr/0046-text-of-documents.md)) |
| `recorded.py` | Содержимое сохранённого файла, где бы оно ни лежало в пакете: файлом или только записью WARC (`place_of`, `Contents`), для поиска и просмотрщика файлов ([ADR-0047](../../adr/0047-documents-of-websites.md)) |
| `view.py` | Статический HTML-просмотр снимка (`maruvan export --format html`): страницы, собранные из сущностей, медиафайлы, скопированные с путями пакета, без скриптов |
| `tools.py` | Внешние инструменты: `ToolSpec` из точек входа `maruvan.tools`, `find_tool` (управляемая папка, затем `PATH`, проверка версии), `Tool.run` без оболочки, с журналами, ходом работы и переводом кодов выхода; `maruvan tools status` |
| `crawlstate.py` | Чтение очереди обхода идущего или прерванного снимка (`maruvan captures queue`) |
| `exitcodes.py`, `errors.py` | `ExitCode` и исключения, которые в него переводятся (`UsageError`, `AccessDenied`, `ConflictError`, `Blocked`, `Unavailable`) |
| `ids.py`, `units.py`, `system.py`, `wal.py` | ULID с префиксами, размеры и длительности, память машины и процесса, журнал упреждающей записи общих файлов SQLite |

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

## Сервер интерфейса

`maruvan serve` ([ADR-0039](../../adr/0039-local-server.md)) — это
`packages/maruvan-cli/src/maruvan_cli/serve/`, на стандартной библиотеке:

| Модуль | Что делает |
|---|---|
| `__init__.py` | `Interface`: собирает части, выполняет очередь в отдельном потоке и запускает её снова после ошибки |
| `server.py` | HTTP: кто может спрашивать (`Host`, `Origin`, токен), файлы страниц, страница вокруг снимка |
| `routes.py` | Таблица путей и документ OpenAPI 3.1, построенный из неё |
| `api.py` | Что делают пути, без HTTP: те же функции ядра, что у команд |
| `models.py`, `failures.py` | Модели Pydantic для запросов и ответов; ошибки с кодом и сообщением |
| `detections.py` | Распознавание в фоне, с отменой |
| `events.py` | Server-Sent Events: смотрит на каталог и сообщает страницам, что изменилось |
| `views.py` | Открытые снимки, у каждого свой origin ([ADR-0038](../../adr/0038-local-view.md)) |
| `opened.py` | Снимки, открытые в просмотрщике, и сервер их файлов со своим origin ([ADR-0041](../../adr/0041-feed-viewer.md)) |
| `feeds.py` | Каналы, открытые лентой. Сама лента — в `maruvan_core/feed.py` |
| `trees.py` | Папки и файлы в файловом менеджере ([ADR-0042](../../adr/0042-file-viewer.md)). Само дерево — в `maruvan_core/files.py`, документ Markdown данными — в `maruvan_core/document.py` |
| `blogs.py` | Записи и страницы сайта из CMS ([ADR-0043](../../adr/0043-post-viewer.md)). Сами записи — в `maruvan_core/posts.py`, медиатека — в `trees.py` |
| `packages.py` | Файлы пакета, журнал задания и записи файлов WARC ([ADR-0044](../../adr/0044-package-inspector.md)). Файлы — в `maruvan_core/package_files.py`, записи — в `maruvan_core/records.py` |
| `searches.py` | Поиск по всему хранилищу и поток, который обновляет его индекс и читает документы ([ADR-0045](../../adr/0045-search-everywhere.md), [ADR-0046](../../adr/0046-text-of-documents.md)) |

Чтобы добавить путь, добавьте его модели, метод `Api` и строку в `ROUTES`. Описание и его
тесты подхватят его сами. Затем запустите `scripts/gen_api_types.py`: он записывает типы для
страниц.

### Страницы

Страницы — это React и TypeScript в `ui/` ([ADR-0040](../../adr/0040-interface-pages.md)).
Собранные файлы лежат в репозитории, в `serve/ui/`, поэтому для установки Maruvan Node.js никому
не нужен.

| Путь в `ui/src/` | Что там |
|---|---|
| `screens/` | Пять экранов: `Save.tsx` и `Choice.tsx`, `Jobs.tsx`, `Library.tsx`, `Search.tsx`, `Project.tsx`; и просмотрщики: `Feed.tsx` для канала, `Files.tsx` для папок и файлов, `Posts.tsx` для сайта из CMS, `Package.tsx` для журнала задания и записей WARC |
| `components/` | Общее для экранов: вкладки, диалоги, сообщения, форма параметров, задание; для просмотрщиков — длинный список (`stream.tsx`), поля фильтра, предпросмотр файла, календарь и медиа; быстрая команда (`quick.tsx`) |
| `api/` | `schema.ts` (генерируется), запросы, поток событий и то, что устаревает после события |
| `locales/` | Все тексты, по файлу на язык: `en.json`, `ru.json`, `hy.json`, `fr.json`, `de.json` |
| `session.ts`, `router.tsx`, `i18n.ts`, `format.ts` | Токен, адреса, язык, числа и даты |

Чтобы менять их, нужен Node.js 24 или новее:

```bash
cd ui && npm ci --ignore-scripts
```

```bash
cd ui && npm run check && npm test && npm run build
```

Коммитьте результат сборки вместе с исходниками: тест их сравнивает. `npm run watch` собирает
страницы после каждой правки; чтобы её увидеть, обновите страницу работающего `maruvan serve`.
Новый пакет npm уходит со страницами каждому пользователю, поэтому ему нужны лицензия
из разрешённого списка и веская причина.

Простой просмотр снимка, который тоже показывает интерфейс, делает `view.py` ядра; его русские
тексты — в `view_texts.py`.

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

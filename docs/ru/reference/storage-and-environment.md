# Хранилище и окружение

Это перевод английской страницы [Storage and environment](../../reference/storage-and-environment.md),
она — источник. Ссылки на другие страницы документации ведут на их переводы.

Где Maruvan хранит проекты, снимки и учётные данные, и какие переменные окружения он
читает.

## Корень хранилища

Все зарегистрированные проекты и их снимки лежат в одном корне хранилища:

| ОС | Корень хранилища по умолчанию |
|---|---|
| macOS | `~/Library/Application Support/maruvan/storage` |
| Linux | `~/.local/share/maruvan/storage` (или `$XDG_DATA_HOME/maruvan/storage`) |
| Windows | `%LOCALAPPDATA%\maruvan\storage` |

Чтобы использовать другую папку, например на внешнем диске, передайте `--storage DIR`
командам `run`, `export` и `captures` или задайте `MARUVAN_STORAGE`. `maruvan run` при
старте печатает папку проекта и папку снимка.

## Устройство

```text
<storage-root>/
├── maruvan.db                             catalog: projects, captures, jobs (SQLite)
├── search/                                search index, built again when deleted
└── collections/
    └── <collection>/                      default: "default"
        └── projects/
            └── <project-name>/
                ├── project.yaml           stored copy of the project file, with its id
                ├── .maruvan-sync.json     checksum of the external file at the last run
                ├── .lock                  present while a run is active
                └── captures/
                    ├── 20261203T073108Z-cap_01M8XD0VM8EYA7FJSX008WZ8Q4/            finished
                    └── 20261204T090000Z-cap_01M8YA2B3C4D5E6F7G8H9J0KMN.partial/    running or interrupted
```

- **Коллекция** объединяет проекты; она берётся из поля `collection` файла проекта.
- **Папка проекта** называется по `name` проекта.
- **Папка снимка** называется `<UTC start time>-<capture id>`. Пока снимок идёт или после
  того, как его прервали, имя заканчивается на `.partial`; в папке лежат
  `maruvan-resume.json` и рабочее состояние стратегии в `.tmp/`. Когда снимок
  заканчивается, папка завершается и атомарно переименовывается. Прерванный снимок,
  который нельзя продолжить (другие параметры или `--fresh`), переименовывается
  в `.abandoned` и сохраняется.
- Одновременно может идти только один запуск проекта. Второй запуск завершается с кодом 6.
  Если запуск умер и оставил `.lock`, Maruvan удаляет устаревшую блокировку, когда
  процесса, который её держал, больше нет.

Содержимое законченного снимка описано на странице
[Пакет снимка](../concepts/capture-package.md).

`search/` хранит индекс [`maruvan search`](cli.md#maruvan-search) (разрабатываемая версия
0.2): `index.sqlite`, базу данных SQLite с полнотекстовым поиском. Индекс строится из
снимков, поэтому, удалив его, вы ничего не теряете: следующий поиск построит его снова.
Каждый поиск добавляет снимки, законченные после прошлого поиска, и убирает удалённые.
Повреждённый индекс тоже строится заново, как и индекс, полнотекстовую таблицу которого эта
версия SQLite не может открыть (её создала более новая SQLite), а
[`maruvan reindex`](cli.md#maruvan-reindex) строит его заново по запросу. Если в хранилище
нельзя писать (архив на диске или сетевой папке только для чтения), индекс, который уже в
нём есть, продолжает обслуживать поиск как есть; как только его пришлось бы изменить, или
если индекса нет, индекс вместо этого лежит в кэше пользователя: `search/<key>/index.sqlite`
в папке кэша Maruvan (`~/Library/Caches/maruvan` в macOS, `~/.cache/maruvan` в Linux,
`%LOCALAPPDATA%\maruvan\Cache` в Windows), с ключом, построенным из пути к хранилищу.
Maruvan узнаёт об этом по ошибкам самой SQLite, а не по правам, о которых сообщает сетевая
папка. Пока эта копия есть, поиск использует её; как только SQLite снова может изменить
индекс в хранилище (Maruvan начинает изменение и откатывает его, ничего не записывая),
работу снова берёт на себя хранилище, а копия удаляется. Папку кэша можно удалить в любой
момент.

`maruvan.db` — каталог хранилища (версия 0.2 в разработке,
[ADR-0032](../../adr/0032-catalog-and-jobs.md)): база SQLite в режиме WAL, рядом с которой,
пока она открыта, лежат `maruvan.db-wal` и `maruvan.db-shm`. Она перечисляет проекты
и снимки, составленные по папкам, и хранит задания: каждый зарегистрированный
`maruvan run` с его состоянием и событиями (см. [`maruvan jobs`](cli.md#maruvan-jobs-list)).
Проекты и снимки строятся заново командой [`maruvan reindex`](cli.md#maruvan-reindex);
задания — история, которой нет в папках, поэтому удаление файла теряет их и ничего больше.
Повреждённый каталог переносится в `maruvan.db.damaged-<time>` и создаётся заново. Если
в хранилище нельзя писать, каталог живёт в кэше пользователя, как и поисковый индекс:
`catalog/<key>/maruvan.db` в папке кэша Maruvan. Каталог, созданный более новой версией
Maruvan, не открывается: команды, которым он нужен, завершаются с кодом 8, а запуск
предупреждает и делает снимок, не записывая своё задание.

**Planned (0.2):** полное устройство из [спецификации](../../02-technical-specification.md)
(раздел 9.1) добавляет резервные копии каталога, общие `blobs/` для дедупликации между
снимками и `trash/`. См. [дорожную карту](../roadmap.md).

`exports/` хранит файлы экспорта, сделанные инструментом `export_capture`
[MCP-сервера](mcp.md); `maruvan export` пишет туда, куда указывает `-o`, или в текущую
папку.

## Запись вне хранилища

`maruvan run project.yaml --no-register --output DIR` пишет пакет в `DIR` и не трогает
хранилище. Используйте это для разовых снимков или когда файлами управляет другая система.

## Папка учётных данных

Браузерные профили и клиентские сертификаты хранятся рядом с хранилищем, в папках, которые
может открыть только ваш пользователь ОС (режим `0700`):

| ОС | Папка учётных данных по умолчанию |
|---|---|
| macOS | `~/Library/Application Support/maruvan/credentials` |
| Linux | `~/.local/share/maruvan/credentials` |
| Windows | `%LOCALAPPDATA%\maruvan\credentials` |

```text
credentials/
├── browser_profiles/<name>/     browser profile with a login (browser_profile:<name>)
├── client_certs/<name>/         PEM certificate and key (client_cert:<name>)
└── telegram/<name>/             Telegram session and API keys (telegram:<name>)
```

Управляйте ими только через `maruvan auth`: см.
[Вход в аккаунты и клиентские сертификаты](../guides/logins-and-certificates.md).

## Папка инструментов

Внешние инструменты, которые стратегии запускают как отдельные программы, ищутся сначала
в управляемой папке инструментов, затем в `PATH`:

| ОС | Папка инструментов по умолчанию |
|---|---|
| macOS | `~/Library/Application Support/maruvan/tools` |
| Linux | `~/.local/share/maruvan/tools` |
| Windows | `%LOCALAPPDATA%\maruvan\tools` |

```text
tools/
└── <tool>/
    └── <version>/          a uv or venv environment (bin/ or Scripts\) or the binary itself
```

Берётся самая новая поддерживаемая версия. Maruvan сам не устанавливает туда инструменты;
положите инструмент туда или в `PATH`. `maruvan tools status` показывает, где найден каждый
инструмент.

## Переменные окружения

| Переменная | Значение |
|---|---|
| `MARUVAN_STORAGE` | Корень хранилища; то же, что `--storage` |
| `MARUVAN_CREDENTIALS_DIR` | Папка учётных данных. Для тестов и изолированных установок; тесты никогда не используют настоящую |
| `MARUVAN_TOOLS_DIR` | Управляемая папка инструментов, для тестов и переносных установок |
| `MARUVAN_CRED_<NAME>` | Секрет учётных данных: парольная фраза зашифрованного ключа `client_cert:<name>`, `LOGIN:PASSWORD` для `app_password:<name>` или ключ `api_key:<name>`. Имя переводится в верхний регистр, а символы, кроме `A–Z` и `0–9`, заменяются на `_`: `client_cert:portal-2` читает `MARUVAN_CRED_PORTAL_2` |
| `MARUVAN_CRED_<NAME>_FILE` | Путь к файлу с секретом `app_password:<name>` или `api_key:<name>`; используется, когда `MARUVAN_CRED_<NAME>` не задана |
| `MARUVAN_TG_API_ID`, `MARUVAN_TG_API_HASH` | Ключи приложения Telegram, которые `maruvan auth login telegram` использует вместо того, чтобы спрашивать их |
| `MARUVAN_JOB_ID`, `MARUVAN_JOB_OWNER` | Внутренние: их задают [MCP-сервер](mcp.md) и [`maruvan worker`](cli.md#maruvan-worker) для запусков, которые они начинают, чтобы запуск записал в каталог выбранное ими задание. Не задавайте их сами |
| `MARUVAN_STOP_ON_STDIN_EOF` | Внутренняя: значение `1` задаёт [MCP-сервер](mcp.md) для снимков, которые он запускает. Тогда `maruvan run` останавливается, как при отмене, когда закрывается его stdin, то есть когда сервера больше нет. Не задавайте её сами |
| Любая `VAR` в `${VAR}` | Подставляется в строковые значения файла проекта во время запуска; см. [Файл проекта](project-file.md#переменные-окружения) |

Стандартные переменные прокси (`HTTP_PROXY`, `HTTPS_PROXY`, `NO_PROXY`) действуют на
запросы HTTP, если проект не задаёт `network.proxy` или `network.host_overrides`.

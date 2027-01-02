# Документация Maruvan

Это перевод английской страницы [Maruvan documentation](../README.md), она — источник.
Ссылки на другие страницы документации ведут на их переводы.

Maruvan сохраняет сайты, Telegram-каналы, вики, файловые хранилища, почту и выгрузки
аккаунтов в открытые форматы (WARC/WACZ, BagIt, JSON). Это главная страница его
документации.

Документация соответствует релизу `0.6.0`. Ещё не выпущенные возможности помечены
**Planned** с номером релиза, к которому они относятся; все они перечислены
в [дорожной карте](roadmap.md).

## С чего начать

| Я хочу… | Что читать |
|---|---|
| Установить Maruvan и сохранить первый ресурс | [Установка](getting-started/installation.md), затем [Быстрый старт](getting-started/quickstart.md) |
| Сохранить ресурс определённого вида | [Руководства](guides/README.md) |
| Найти команду, параметр или поле | [Справка](reference/README.md) |
| Понять, как Maruvan смотрит на ресурсы и архивы | [Концепции](#концепции) |
| Подключить Maruvan к Claude, Codex, Kimi, MiniMax, ZCode или другому ИИ-агенту | [Подключение Maruvan к ИИ-агентам](guides/ai-agents.md) |
| Управлять Maruvan из скрипта, CI или ИИ-агента | [Автоматизация и ИИ-агенты](guides/automation-and-agents.md), [Машинный интерфейс](reference/machine-interface.md) |
| Исправить ошибку, добавить стратегию или написать плагин | [Разработка](development/README.md) |
| Узнать, что будет дальше | [Дорожная карта](roadmap.md) |

## Разделы

### Начало работы

- [Установка](getting-started/installation.md) — Python, `pip`, `uv`, необязательная
  поддержка браузера, внешние инструменты, скилл агента.
- [Быстрый старт](getting-started/quickstart.md) — от ссылки до архивного пакета и файла
  WACZ за пять шагов.

### Руководства

Страницы под задачи, по одной на каждый вид источника. Каждое руководство говорит, какую
стратегию выбрать, и показывает файл проекта, важные параметры и то, что попадает в пакет.

- [Интерфейс в браузере](guides/interface.md) — `maruvan serve`: от ссылки до снимка, который
  можно открыть, без команд (новое в 0.3)
- [Сайты и веб-страницы](guides/websites.md) — `web.site.http`, `web.site.browser`, `web.site.browsertrix`, `web.page.browser`,
  `cms.wordpress.api`, `cms.wordpress.hybrid`
- [Ленты RSS и Atom, подкасты](guides/feeds.md) — `feed.rss` (новое в 0.7)
- [Видео, каналы и плейлисты](guides/video.md) — `video.ytdlp` (новое в 0.7)
- [Telegram-каналы](guides/telegram.md) — `telegram.channel.preview`
- [Вики](guides/wikis.md) — MediaWiki, DokuWiki, Confluence, XWiki, Wiki.js
- [Файлы, FTP, S3 и облачные диски](guides/files-and-storage.md) — `file.http`, `storage.ftp`,
  `storage.s3.public`, `cloud.nextcloud.public`, `cloud.yandex_disk.public`,
  `cloud.gdrive.public`
- [Локальный импорт: Google Takeout, почта, веб-архивы, зеркала, Telegram, wparc и ydiskarc](guides/local-imports.md) —
  `import.google.takeout`, `import.mail`, а также новые в 0.7 `import.warc`, `import.mirror`, `import.telegram_desktop`, `import.wparc` и `import.ydiskarc`
- [Вход в аккаунты и клиентские сертификаты](guides/logins-and-certificates.md) — браузерные
  профили, клиентские сертификаты TLS, пароли приложений WordPress, API-ключи
- [Прерванные и большие снимки](guides/large-captures.md) — продолжение, ограничения,
  очередь обхода, куда попадают большие файлы
- [Просмотр и экспорт](guides/export.md) — `maruvan view`, WACZ, BagIt ZIP, JSON Lines, CSV, статический просмотр в HTML
- [Автоматизация и ИИ-агенты](guides/automation-and-agents.md) — cron, CI, вывод JSON,
  коды выхода, скилл агента
- [Подключение Maruvan к ИИ-агентам](guides/ai-agents.md) — скилл, MCP-сервер и плагин
  в Claude Code, Claude Desktop, Codex, Kimi Code, MiniMax Code, ZCode, Gemini CLI
  и других агентах

### Концепции

- [Как работает Maruvan](concepts/how-it-works.md) — ресурсы, распознавание, стратегии,
  проекты, снимки, хранилище.
- [Пакет снимка](concepts/capture-package.md) — BagIt, структура WACZ, манифест
  происхождения, сущности.
- [Безопасность и этика](concepts/safety-and-ethics.md) — вежливость к источникам,
  `robots.txt`, секреты, от чего Maruvan отказывается.

### Справка

- [Командная строка](reference/cli.md) — все команды `maruvan` и их параметры.
- [Файл проекта](reference/project-file.md) — поля `project.yaml`.
- [Стратегии](reference/strategies.md) — все стратегии и их параметры (генерируется).
- [Машинный интерфейс](reference/machine-interface.md) — вывод JSON, события, коды выхода,
  `describe`, JSON Schemas.
- [Хранилище и окружение](reference/storage-and-environment.md) — устройство хранилища,
  папки по умолчанию, переменные окружения.

### Разработка

- [Участие в разработке](development/README.md) — настройка, проверки, как вносятся
  изменения.
- [Архитектура](development/architecture.md) — пакеты, ход запуска, точки расширения.
- [Как написать стратегию](development/writing-a-strategy.md) — API плагинов на примере.
- [Тестирование](development/testing.md) — локальные серверы, фикстуры, правила для тестов.
- [Документация](development/documentation.md) — как устроены эти страницы и как их
  поддерживают в актуальном состоянии.
- [Выпуск релиза](development/releasing.md) — повышение версии, проверки, публикация на PyPI.
- [Проверка Telegram на настоящем аккаунте](development/telegram-live-check.md) — ручная
  проверка `telegram.channel.mtproto` (AC-08).

### Проектные документы

Проектная документация продукта написана на русском языке. Эти документы описывают
целевой продукт, а не только то, что сделано сегодня.

| Документ | Содержание |
|---|---|
| [Концепция](../01-concept.md) | Проблема, аудитория, ключевая идея, принципы, формы продукта, риски, дорожная карта |
| [Техническое задание](../02-technical-specification.md) | Архитектура, модель данных, требования с идентификаторами (`FR-…`, `NFR-…`), приоритеты и релизы, API, CLI, плагины, приёмка |
| [Каталог стратегий](../03-strategies.md) | Подробные спецификации стратегий архивации и профилей обхода CMS |
| [Архитектурные решения](../adr/README.md) | ADR: лицензия, обход, `robots.txt`, формат проекта, учётные данные, агенты и другое |
| [Инструменты Ruarxive](../tools/README.md) | Общий контракт и спецификации ljarc, oaiarc, waybackarc, iiifarc |
| [Исследования](../research/wpull-grab-site.md) | Возможности обхода в wpull и grab-site |
| [Исследования: лёгкие браузеры](../research/light-browsers.md) | Obscura и Lightpanda вместо Chrome: две пробы |

## Устройство этой папки

```
docs/
├── README.md              this page
├── getting-started/       installation and the first capture
├── guides/                how-to pages by kind of source and by task
├── concepts/              explanations: model, package format, safety
├── reference/             exact facts: CLI, project file, strategies, machine interface
├── development/           for contributors and plugin authors
├── roadmap.md             what is built and what is planned
├── ru/                    Russian translation of this documentation, same paths
├── 01-concept.md          design documents (Russian)
├── 02-technical-specification.md
├── 03-strategies.md
├── adr/                   architecture decision records (Russian)
├── tools/                 specifications of Ruarxive tools (Russian)
└── research/              background research (Russian)
```

Как добавить или изменить страницу: [Документация](development/documentation.md).

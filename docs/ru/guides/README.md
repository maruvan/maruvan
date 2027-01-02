# Руководства

Это перевод английской страницы [Guides](../../guides/README.md), она — источник. Ссылки на другие страницы документации ведут на их переводы.

Страницы под задачи: по одной на каждый вид источника, плюс страницы о входе на сайты,
долгих снимках, экспорте и автоматизации. Каждое руководство говорит, какую стратегию
выбрать, и показывает файл проекта, важные параметры и то, что попадает в пакет снимка.

Впервые с Maruvan? Начните с [быстрого старта](../getting-started/quickstart.md).

## Выбор руководства

| Я хочу сохранить… | Руководство | Стратегия |
|---|---|---|
| Весь сайт, его раздел или несколько страниц без JavaScript | [Сайты и веб-страницы](websites.md) | `web.site.http` |
| Сайт, который строит JavaScript | [Сайты и веб-страницы](websites.md#обход-сайта-в-браузере-websitebrowser) | `web.site.browser` |
| Большой сайт на JavaScript, с Docker или Podman | [Сайты и веб-страницы](websites.md#обход-большого-сайта-через-browsertrix-crawler-websitebrowsertrix) | `web.site.browsertrix` |
| Страницу, которой нужны JavaScript, прокрутка или вход | [Сайты и веб-страницы](websites.md) | `web.page.browser` |
| Записи, страницы, комментарии и медиафайлы сайта на WordPress как данные | [Сайты и веб-страницы](websites.md#сайт-wordpress-как-данные-cmswordpressapi) | `cms.wordpress.api` |
| Сайт WordPress и как данные, и в его настоящем виде | [Сайты и веб-страницы](websites.md#данные-и-веб-копия-cmswordpresshybrid) | `cms.wordpress.hybrid` |
| Ленту RSS или Atom, подкаст с выпусками | [Ленты RSS и Atom, подкасты](feeds.md) | `feed.rss` |
| Ролик, все ролики канала, плейлист: YouTube, VK Видео, RuTube | [Видео, каналы и плейлисты](video.md) | `video.ytdlp` |
| Публичный Telegram-канал | [Telegram](telegram.md) | `telegram.channel.preview` |
| Telegram-канал, группу или чат через ваш аккаунт, с комментариями | [Telegram](telegram.md#через-ваш-аккаунт-telegramchannelmtproto) | `telegram.channel.mtproto` |
| Вики на MediaWiki, DokuWiki, Confluence, XWiki или Wiki.js | [Вики](wikis.md) | `wiki.mediawiki.api`, `wiki.dokuwiki.api`, `wiki.confluence.api`, `wiki.xwiki.api`, `wiki.wikijs.graphql` |
| Файл по прямой ссылке | [Файлы, FTP, S3 и облачные диски](files-and-storage.md) | `file.http` |
| Папку на анонимном FTP-сервере | [Файлы, FTP, S3 и облачные диски](files-and-storage.md) | `storage.ftp` |
| Публичный бакет S3, MinIO или Yandex Object Storage | [Файлы, FTP, S3 и облачные диски](files-and-storage.md) | `storage.s3.public` |
| Публичную общую папку Nextcloud или ownCloud | [Файлы, FTP, S3 и облачные диски](files-and-storage.md) | `cloud.nextcloud.public` |
| Публичный файл или папку на Яндекс Диске | [Файлы, FTP, S3 и облачные диски](files-and-storage.md) | `cloud.yandex_disk.public` |
| Папку, файл или документ Google Drive, открытые по ссылке | [Файлы, FTP, S3 и облачные диски](files-and-storage.md) | `cloud.gdrive.public` |
| Файл WARC или WACZ другой программы | [Локальный импорт](local-imports.md#веб-архивы-importwarc) | `import.warc` |
| Сайт, который HTTrack или wget сохранили как файлы | [Локальный импорт](local-imports.md#зеркала-httrack-и-wget-importmirror) | `import.mirror` |
| Чат или аккаунт, выгруженный из Telegram Desktop | [Локальный импорт](local-imports.md#telegram-importtelegram_desktop) | `import.telegram_desktop` |
| То, что wparc или ydiskarc сохранили без Maruvan | [Локальный импорт](local-imports.md#вывод-wparc-и-ydiskarc-importwparc-importydiskarc) | `import.wparc`, `import.ydiskarc` |
| Выгрузку Google Takeout | [Локальный импорт](local-imports.md) | `import.google.takeout` |
| Почтовые ящики: mbox, EML, EMLX, Maildir, PST | [Локальный импорт](local-imports.md) | `import.mail` |

Страницы для любого вида источника:

- [Интерфейс в браузере](interface.md) — `maruvan serve`: сохранить ссылку, следить за снимком
  и открыть его без команд.
- [Вход в аккаунты и клиентские сертификаты](logins-and-certificates.md) — браузерные
  профили со входом, клиентские сертификаты TLS, пароли приложений WordPress, API-ключи
  и то, как секреты не попадают в архивы.
- [Прерванные и большие снимки](large-captures.md) — продолжение, ограничения, очередь
  обхода, куда попадают большие файлы.
- [Просмотр и экспорт](export.md) — `maruvan view`, WACZ, BagIt ZIP, JSON Lines, CSV, статический просмотр в HTML.
- [Автоматизация и ИИ-агенты](automation-and-agents.md) — cron, CI, вывод JSON, коды
  выхода, агенты.
- [Подключение Maruvan к ИИ-агентам](ai-agents.md) — скилл, MCP-сервер и плагин в Claude
  Code, Claude Desktop, Codex, Kimi Code, MiniMax Code, ZCode, Gemini CLI и других агентах.

Полный список стратегий и их параметров — в
[справке по стратегиям](../reference/strategies.md).

## Как Maruvan выбирает стратегию

Сначала Maruvan выясняет, что стоит за ссылкой, затем предлагает стратегии, которые могут
её сохранить. Можно дать ему выбрать или выбрать самому.

### 1. Посмотрите, что стоит за ссылкой

```bash
maruvan detect https://example.org/
```

`maruvan detect` делает несколько лёгких запросов и печатает кандидатов: тип ресурса
(`website`, `website.mediawiki`, `telegram.channel`, `storage.s3`…), охват (`site`,
`page`, `channel`, `folder`…), уверенность и подходящие стратегии; одна из них помечена
`recommended`. Команда принимает сразу несколько ссылок, имена доменов и `@telegram_names`.
Добавьте `--json`, чтобы получить машиночитаемый результат. См.
[`maruvan detect`](../reference/cli.md#maruvan-detect).

У некоторых кандидатов нет стратегии: отдельный пост Telegram распознаётся как пост и как
его канал, а сохранить можно только канал. Что появится дальше, см. в
[дорожной карте](../roadmap.md).

### 2. Составьте черновик файла проекта

```bash
maruvan project new https://example.org/ --policy recommended -o project.yaml
```

`maruvan project new` выполняет распознавание, выбирает стратегию и пишет черновик
`project.yaml`. Без `-o` команда печатает YAML в stdout. Перед первым запуском проверьте
`title` и `description`, которые она составила.

Если подходит только одна стратегия, выбирается она. Если подходят несколько, как для любого
сайта, команда в терминале спрашивает, а в скрипте останавливается с кодом выхода 2
и перечисляет их. Выбрать можно одним из двух способов:

```bash
maruvan project new https://wiki.example.org/ --strategy wiki.mediawiki.api -o project.yaml
```

```bash
maruvan project new https://wiki.example.org/ --policy recommended -o project.yaml
```

Другие полезные флаги:

- `--scope SCOPE` выбирает кандидата по охвату, когда стратегии есть у нескольких
  кандидатов, например `--scope page` для одной страницы сайта. С версии 0.6
  `--scope section` сохраняет [один раздел сайта](websites.md#один-раздел-сайта).
- `--set KEY=VALUE` задаёт параметр стратегии; для нескольких параметров повторите флаг.
  Значения читаются как YAML: `--set max_pages=500`, `--set history=false`.
- `--name`, `--title`, `--description`, `--collection` заполняют поля проекта.

См. [`maruvan project new`](../reference/cli.md#maruvan-project-new).

### 3. Запустите проект

```bash
maruvan run project.yaml
```

Файл проекта без `strategy.id` тоже принимается: `maruvan run` распознаёт ресурс при старте
и записывает выбранную стратегию в сохранённую копию проекта. Передайте
`--policy recommended`, если могут подойти несколько стратегий.

Локальный импорт (Google Takeout, почта) не распознаётся: в его файлах проектов стратегия
указана явно. Для веб-архива, экспорта Telegram и вывода wparc или ydiskarc проект напишет сама команда `maruvan import PATH`. См. руководство [Локальный импорт](local-imports.md).

## См. также

- [How Maruvan works](../concepts/how-it-works.md)
- [Project file reference](../reference/project-file.md)
- [Каталог стратегий](../../03-strategies.md) (проектный документ)

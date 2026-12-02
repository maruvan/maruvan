# Maruvan

> *Sinome maruvan ar Hildinyar tenn' Ambar-metta* —
> «Здесь пребуду я и мои наследники до конца мира».

**Maruvan** («я пребуду», «останусь») — открытое приложение для офлайнового сохранения
и просмотра цифровых ресурсов: веб-сайтов, файлов и папок на облачных дисках
и файлообменниках, каналов и аккаунтов в соцсетях и мессенджерах.

Это современный аналог Offline Explorer. Maruvan понимает природу ссылки и предлагает
подходящую стратегию архивации. Пример: для сайта на WordPress он предлагает выбор
между веб-копией в WARC, выгрузкой через API WordPress (wparc) и их комбинацией.
Результат хранится в открытых форматах (WARC/WACZ, BagIt, JSON) и открывается
в удобных просмотрщиках: сайт — как сайт, канал — как лента, папка — как проводник.

Каждая выгрузка — проект в файле `project.yaml`. Его можно запустить из интерфейса
или из командной строки:

```bash
maruvan run project.yaml
```

Первый релиз — командная строка и скилл для ИИ-агентов (Claude и др.): агенту можно
поручить архивацию словами. MCP-сервер и плагин Claude Code — во втором релизе,
графический интерфейс — в третьем.

## Статус

Ранняя разработка. Работают:

- JSON Schema форматов и проверка `project.yaml` (`maruvan project validate`);
- `maruvan describe --json` для агентов и скриптов;
- `maruvan detect URL` — распознавание: файл, сайт на WordPress (с оценкой объёма через
  REST API), Telegram-канал и пост, публичная папка Яндекс.Диска, Google Drive, обычный сайт
  и страница;
- `maruvan project new URL` — черновик `project.yaml` по результатам распознавания;
- `maruvan run` для стратегии `web.site.http`: обход сайта без JavaScript в WARC с раскладкой
  WACZ (CDXJ, `pages.jsonl`, `datapackage.json`), с учётом `robots.txt` и `Crawl-delay`,
  защитой от ловушек, лимитами и дедупликацией (`revisit`); прерванный обход (Ctrl+C, SIGTERM,
  даже `kill -9`) продолжается тем же `maruvan run`, `--fresh` начинает заново;
- `maruvan export` — WACZ (проходит `wacz validate`), BagIt ZIP и JSON Lines сущностей;
  `maruvan captures list|show` — снимки проекта, в том числе прерванные;
- `maruvan run` показывает ход работы: папку проекта в хранилище, папку снимка, лимиты,
  строку прогресса, предупреждения и итог. `-v` добавляет каждый сохранённый URL, `--debug` —
  HTTP-запросы и трассировку ошибок, `-q` оставляет только ошибки. Хранилище по умолчанию:
  `~/Library/Application Support/maruvan/storage` (macOS), `~/.local/share/maruvan/storage`
  (Linux); другое задаётся `--storage DIR` или `MARUVAN_STORAGE`;
- `maruvan run` для стратегии `file.http`: файл по ссылке сохраняется в BagIt-пакет
  с WARC, манифестом `maruvan.json` и нормализованной сущностью; есть `--dry-run`.
  Если стратегия не указана, она выбирается по распознаванию (`--policy recommended`
  при нескольких вариантах) и записывается в сохранённую копию проекта.

## Разработка

Нужны [uv](https://docs.astral.sh/uv/) и Python 3.12+.

```bash
uv sync
```

```bash
uv run pytest
```

```bash
uv run maruvan project validate tests/fixtures/project-example.yaml
```

Правила для участников — в [CONTRIBUTING.md](CONTRIBUTING.md), для ИИ-агентов —
в [CLAUDE.md](CLAUDE.md). Лицензия — `MIT OR Apache-2.0`.

## Документы

| Документ | Содержание |
|---|---|
| [Концепция](docs/01-concept.md) | Проблема, аудитория, ключевая идея, принципы, форма продукта, риски, дорожная карта |
| [Техническое задание](docs/02-technical-specification.md) | Архитектура, модель данных, требования с приоритетами и релизами, API, CLI, плагины, нефункциональные требования, приёмка, этапы, открытые вопросы |
| [Каталог стратегий](docs/03-strategies.md) | Подробные спецификации стратегий архивации и профилей обхода CMS |
| [Инструменты Ruarxive](docs/tools/README.md) | Общий контракт и ТЗ на ljarc, oaiarc, waybackarc, iiifarc |
| [Архитектурные решения](docs/adr/README.md) | ADR: лицензия, оболочка, клиент Telegram, фронтенд, обход, robots.txt, поиск, БД, внешние инструменты, CLI, формат проекта, LLM (BYOK) |

# Быстрый старт

Это перевод английской страницы [Quickstart](../../getting-started/quickstart.md), она —
источник. Ссылки на другие страницы документации ведут на их переводы.

На этой странице вы сохраните небольшой сайт, проверите результат и выгрузите его в файл
WACZ. Это пять шагов. Maruvan должен быть установлен, см. [установку](installation.md).

В примерах используется `https://example.org/`. Берите сайт, который вам разрешено
архивировать, и начните с небольшого.

## 1. Распознайте ресурс

```bash
maruvan detect https://example.org/
```

Maruvan делает несколько лёгких запросов и печатает, что нашёл и какие стратегии могут это
сохранить:

```text
https://example.org/  [available]
  1. website (site) — Example Domain  confidence 0.50
     strategy: web.site.http (recommended)
     strategy: web.site.browser
```

Сайт можно сохранить двумя способами: по HTTP, это быстро, или в браузере, который выполняет
скрипты страниц ([что выбрать](../guides/websites.md#что-выбрать)).

Для вики, Telegram-канала, FTP-сервера или бакета S3 кандидаты и стратегии будут другими.
`maruvan detect` принимает сразу несколько ссылок, просто имена доменов и
`@telegram_names`.

## 2. Создайте проект

Проект описывает один экспорт. Составьте его черновик по ссылке, с рекомендованной
стратегией:

```bash
maruvan project new https://example.org/ --policy recommended --name example-org -o project.yaml
```

Без `--policy` команда показывает стратегии с их плюсами и минусами и спрашивает.

Файл выглядит так:

```yaml
# Created by `maruvan project new` on 2026-12-03 from https://example.org/.
# Check the title and description before the first run.
maruvan: '1.0'
kind: project
name: example-org
title: Example Domain
description: 'Website: https://example.org/. Draft description, please refine.'
target:
  url: https://example.org/
  type: website
  scope: site
strategy:
  id: web.site.http
```

Поправьте название и описание: они попадают в архивный пакет. Параметры стратегии
задаются в `strategy.options`, например меньшее ограничение числа страниц для первой
попытки:

```yaml
strategy:
  id: web.site.http
  options:
    max_pages: 200
```

То же можно задать при составлении черновика: `--set max_pages=200`. Проверьте файл:

```bash
maruvan project validate project.yaml
```

Все поля: [Файл проекта](../reference/project-file.md). Все параметры каждой стратегии:
[справка по стратегиям](../reference/strategies.md).

## 3. Посмотрите на план

```bash
maruvan run project.yaml --dry-run
```

Пробный запуск ничего не скачивает. Он печатает план в JSON: стратегию, действующие
параметры, ограничения и оценку размера, если стратегия может её дать.

## 4. Запустите снимок

```bash
maruvan run project.yaml
```

Первый снимок спрашивает, где держать хранилище — папку всех проектов и снимков (с версии 0.2).
Нажмите Enter, чтобы взять обычную папку.

Пока идёт обход, ход работы выводится в терминал (вывод сокращён; путь хранилища — путь
по умолчанию в Linux, см. [хранилище и окружение](../reference/storage-and-environment.md)):

```text
project example-org: ~/.local/share/maruvan/storage/collections/default/projects/example-org
capture cap_01M8XD0VM8EYA7FJSX008WZ8Q4: …/captures/20261203T073108Z-cap_01M8XD0VM8EYA7FJSX008WZ8Q4.partial
strategy web.site.http 0.1.0: https://example.org/
crawling https://example.org/ (scope host, robots pages; limits: 200 pages, 5.0 GB, 12h)
[1s] crawl: 1 pages, 777 B — https://example.org/
complete: 2 pages, 3 page resources, 857 B in 2s
saved: …/captures/20261203T073108Z-cap_01M8XD0VM8EYA7FJSX008WZ8Q4
```

Добавьте `-v`, чтобы видеть каждый сохранённый URL, `--debug` — чтобы видеть HTTP-запросы,
`-q` — чтобы видеть только ошибки.

Если запуск остановился — Ctrl+C, закрытый ноутбук, убитый процесс, — запустите ту же
команду снова, и она продолжит с места остановки. `--fresh` вместо этого начинает заново.
Подробнее — в руководстве [Прерванные и большие снимки](../guides/large-captures.md).

## 5. Проверьте и выгрузите

Выведите список снимков проекта:

```bash
maruvan captures list example-org
```

```text
cap_01M8XD0VM8EYA7FJSX008WZ8Q4  complete    2026-12-03T07:31:08Z web.site.http    0.0 MB
```

Покажите сводку по нему (добавьте `--json`, чтобы получить полный манифест
происхождения):

```bash
maruvan captures show example-org
```

Выгрузите последний снимок в WACZ:

```bash
maruvan export example-org --format wacz -o example-org.wacz
```

Откройте файл WACZ в [ReplayWeb.page](https://replayweb.page/), чтобы просмотреть
сохранённый сайт. С [дополнением `view`](installation.md#необязательно-просмотр-сохранённых-сайтов)
(с версии 0.3) снимок можно посмотреть и без экспорта:

```bash
maruvan view example-org
```

## Что у вас теперь есть

Снимок — это папка в хранилище: пакет BagIt, который понятен и без Maruvan.

```text
20261203T073108Z-cap_01M8XD0VM8EYA7FJSX008WZ8Q4/
├── bagit.txt, bag-info.txt         BagIt declaration, status and description
├── manifest-sha256.txt             checksums of every data file
├── tagmanifest-sha256.txt
├── maruvan.json                    provenance: what, when, how
├── project.yaml                    the project file as it was run
├── README.txt                      what this is and how to open it
└── data/
    ├── web/                        WACZ layout: WARC, CDXJ index, pages, datapackage
    └── normalized/entities.jsonl.gz
```

Подробнее см. [Пакет снимка](../concepts/capture-package.md).

## Что дальше

- Сделайте то же в окне браузера: [Интерфейс в браузере](../guides/interface.md).
- Сохраните другие виды ресурсов: [Руководства](../guides/README.md).
- Узнайте, как связаны распознавание, стратегии и проекты:
  [Как работает Maruvan](../concepts/how-it-works.md).
- Запускайте Maruvan из cron, CI или ИИ-агента:
  [Автоматизация и ИИ-агенты](../guides/automation-and-agents.md).

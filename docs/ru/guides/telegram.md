# Telegram

Это перевод английской страницы [Telegram](../../guides/telegram.md), она — источник.
Ссылки на другие страницы документации ведут на их переводы.

Telegram сохраняют две стратегии:

- `telegram.channel.preview` сохраняет публичный канал **без аккаунта Telegram**. Она
  читает веб-превью `https://t.me/s/<name>`: ленту сообщений, их фото, видео, голосовые
  сообщения и стикеры. Каждую страницу она записывает в WARC, поэтому снимок открывается
  и как веб-копия ленты.
- `telegram.channel.mtproto` сохраняет канал, группу или чат **через ваш собственный
  аккаунт Telegram** по API Telegram: всю историю, документы и медиафайлы любого размера,
  правки, реакции и, если хотите, комментарии под постами. См.
  [Через ваш аккаунт](#через-ваш-аккаунт-telegramchannelmtproto).

Обе пишут сообщения в одном виде, поэтому [HTML-просмотр](export.md)
и [интерфейс](interface.md#читать-канал) показывают их одинаково.

## Когда что выбирать

| | `telegram.channel.preview` | `telegram.channel.mtproto` |
|---|---|---|
| Аккаунт | не нужен | ваш собственный, вход один раз |
| Что | публичные каналы с веб-превью | публичные и закрытые каналы, группы и чаты, в которых вы состоите |
| Комментарии, документы, большие файлы | нет | да |
| Веб-копия (WARC) | да | нет: API Telegram — это не HTTP |
| Риск | для аккаунта — никакого | Telegram может ограничить или заблокировать аккаунт, который много читает |

Для публичного канала `maruvan detect` показывает обе стратегии и рекомендует веб-превью.
Ссылкам-приглашениям (`t.me/+…`, `t.me/joinchat/…`) и ссылкам вида `t.me/c/…` подходит
только стратегия через аккаунт.

## Без аккаунта: `telegram.channel.preview`

### Быстрый пример

```bash
maruvan detect @example_channel
```

```bash
maruvan project new https://t.me/example_channel -o project.yaml
```

```bash
maruvan run project.yaml
```

`maruvan detect` принимает `@name`, `t.me/name`, `t.me/s/name` и ссылки на посты. Ссылку на
пост, например `https://t.me/example_channel/123`, он распознаёт и как пост, и как его
канал. Стратегия есть только у канала, поэтому `maruvan project new` составляет проект для
канала.

### Файл проекта

```yaml
maruvan: "1.0"
kind: project
name: example-channel-2026
title: "Example channel: 2026"
description: Messages of the public channel @example_channel for 2026, with media.
language: en
target:
  url: https://t.me/example_channel
  type: telegram.channel
  scope: channel
strategy:
  id: telegram.channel.preview
  options:
    date_from: 2026-01-01
    date_to: 2026-12-31
    download_media: true
```

### Важные параметры

- `date_from` и `date_to`: самый старый и самый новый день, которые нужно сохранить,
  в виде `YYYY-MM-DD`. Лента читается от самого нового сообщения назад; чтение
  останавливается, как только страница оказывается старше `date_from`.
- `max_messages`: остановиться после стольких сообщений, начиная с самых новых.
- `download_media` (по умолчанию включён): сохранять фото, видео, голосовые сообщения
  и стикеры. Выключите его, чтобы сохранить только текст и веб-копию.
- `max_file_bytes` (по умолчанию 500 МБ): медиафайлы больше этого размера обрезаются.
- `page_delay` (по умолчанию 1,5 с): пауза между страницами ленты.

Все параметры: [справка по стратегиям](../reference/strategies.md#telegramchannelpreview).

`robots.txt` сайта `t.me` соблюдается при `network.robots_policy: pages` по умолчанию. Если
он запрещает ленту, запуск останавливается и сообщает об этом; с `robots_policy: ignore`
лента сохраняется всё равно ([ADR-0006](../../adr/0006-robots-policy.md)).

Снимок можно продолжить: прерванный запуск продолжается со страницы, на которой
остановился. См. [прерванные и большие снимки](large-captures.md).

### Что получится

```
data/
├── web/                                 WARC of the feed pages, styles, scripts, images
│   └── …                                and media, in the WACZ layout
├── raw/telegram_preview/channel.json    the channel: title, description, subscribers
├── raw/telegram_preview/messages.jsonl  one line per message
├── media/<message id>/                  media files of each message
└── normalized/entities.jsonl.gz         channel, message and media entities
```

Каждое сообщение хранит текст и HTML, дату, автора и подпись, просмотры, правки, источник
пересылки, сообщение, на которое оно отвечает, превью ссылок, опросы и ссылки на свои
медиафайлы. Медиафайлы, которых веб-превью не отдаёт, помечены как недоступные.

Веб-часть выгружается в WACZ и открывается в проигрывателе веб-архивов: см.
[экспорт](export.md).

### Ограничения

- Только то, что показывает веб-превью: без комментариев и без подробных реакций.
- Веб-превью не отдаёт большие файлы и документы, поэтому они не сохраняются.
- Каналам без веб-превью, закрытым каналам и группам нужна стратегия через аккаунт.

## Через ваш аккаунт: `telegram.channel.mtproto`

Ей нужна библиотека Telegram: `pip install "maruvan[telegram]"` (см.
[установку](../getting-started/installation.md#необязательно-telegram-через-аккаунт)).

**Перед началом.** Работа идёт через ваш аккаунт. Telegram может ограничить или
заблокировать аккаунт, который много читает, поэтому безопаснее завести аккаунт для
архивирования. Maruvan работает через API Telegram; действуют
[условия API Telegram](https://core.telegram.org/api/terms), а также условия Telegram
о лицензировании контента и о сборе данных для ИИ. Сохраняйте только те чаты, которые вам
можно хранить: снимок содержит то, что видит ваш аккаунт, в том числе сообщения других
людей.

### Войдите один раз

```bash
maruvan auth login telegram --label main
```

Запустите команду в своём терминале. Она сама спрашивает, в своих приглашениях ввода:

1. `api_id` и `api_hash` вашего приложения Telegram с
   [my.telegram.org](https://my.telegram.org) (или задайте `MARUVAN_TG_API_ID` и
   `MARUVAN_TG_API_HASH`);
2. номер вашего телефона;
3. код входа, который Telegram присылает в ваше приложение;
4. пароль двухэтапной проверки, если он у вас есть.

Код и пароль не отображаются при вводе. Никогда никому не отправляйте код, в том числе
ИИ-ассистенту: у кого код, у того и ваш аккаунт. Без терминала команда не работает. Эти
значения она никогда не принимает как аргументы или из файлов.

Сессия остаётся на этом компьютере в папке, которую может открыть только ваш пользователь
ОС; номер телефона не сохраняется. Проекты ссылаются на неё как `telegram:main`.
`maruvan auth list` её показывает; `maruvan auth logout telegram:main` завершает сессию на
стороне Telegram и удаляет её. См. [вход в аккаунты](logins-and-certificates.md#сессии-telegram).

### Файл проекта

```yaml
maruvan: "1.0"
kind: project
name: example-channel-comments
title: "Example channel with comments: 2026"
description: Messages and comments of @example_channel for 2026.
target:
  url: https://t.me/example_channel
  type: telegram.channel
  scope: channel
credentials: [telegram:main]
strategy:
  id: telegram.channel.mtproto
  options:
    date_from: 2026-01-01
    comments: true
    max_media_bytes: 50MB
```

`maruvan project new … --strategy telegram.channel.mtproto` составляет такой проект;
`credentials` добавьте сами.

### Важные параметры

- `date_from`, `date_to`, `max_messages`: история читается от самого нового сообщения
  назад.
- `comments`: сохранять также комментарии под постами канала (по одному запросу на каждый
  пост с комментариями, поэтому медленнее).
- `media_types` (по умолчанию photo, video, document, audio, voice, round; пустой список
  сохраняет только текст) и `max_media_bytes` (по умолчанию 100 МБ).
- `join_invite`: для ссылки-приглашения в чат, в котором вас нет. Аккаунт вступает в чат,
  и его участники могут это увидеть. Без этого параметра запуск останавливается с кодом
  выхода 4; пробный запуск показывает название чата, не вступая в него. Хеш приглашения —
  ключ к чату: он остаётся в вашем файле проекта и маскируется во всех остальных местах,
  в событиях и в пакете.
- `incremental`: следующий запуск сохраняет только сообщения новее последнего снимка.
- `batch_delay` (по умолчанию 1 с) и `max_flood_wait` (по умолчанию 3600 с), см. ниже.

Все параметры: [справка по стратегиям](../reference/strategies.md#telegramchannelmtproto).

### Ограничения скорости (FloodWait)

Тем, кто читает быстро, Telegram отвечает «подождите N секунд». Maruvan ждёт ровно
столько, показывает это в строке прогресса и продолжает; запросы истории никогда не идут
параллельно. Ожидание дольше `max_flood_wait` останавливает запуск с кодом выхода 7.
Частичный снимок сохраняется: запустите ту же команду, когда пройдёт названное время,
и снимок продолжится.

### Что получится

```
data/
├── raw/telegram/channel.json      the chat: title, description, members, linked group
├── raw/telegram/messages.jsonl    one line per message, with the full API object
├── raw/telegram/comments.jsonl    comments, with the post they belong to
├── raw/telegram/accounts.jsonl    authors of group messages and comments
├── media/<message id>/            media of each message
├── media/comments/<comment id>/   media of comments
├── logs/skipped.tsv               media skipped by type or size, or not downloaded
└── normalized/entities.jsonl.gz   channel, message, comment, media and account entities
```

Манифест называет клиент, его версию, слой API и аккаунт в виде `telegram:main`, но
никогда не номер телефона.

### Ограничения

- Пока проверено только на имитации Telegram. Проверка на настоящем тестовом аккаунте
  отложена, пока my.telegram.org снова не начнёт выдавать API-ключи
  ([ADR-0025](../../adr/0025-telegram-live-check-after-0-1-0.md)); её шаги описаны
  в [проверке Telegram на настоящем аккаунте](../development/telegram-live-check.md).
- Запуск с `incremental` не смотрит на старые сообщения, поэтому не находит среди них ни правок,
  ни удалений. Запуск без него находит: см. [ниже](#сохранить-канал-ещё-раз).
- Каналы, которые запрещают сохранять контент, могут не отдавать медиафайлы.

## Сохранить канал ещё раз

Запустите тот же проект снова: Maruvan сделает новый снимок, сравнит его с прежними и скажет, что
изменилось (с версии 0.5):

```text
since the last capture: 12 new, 3 changed, 2 gone
```

Перечислит их [`maruvan captures diff NAME`](../reference/cli.md#maruvan-captures-diff), а с `--text`
покажет, какие слова изменились. Все версии одного сообщения покажет
[`maruvan captures history NAME URL`](../reference/cli.md#maruvan-captures-history).

Если номера нет, это не значит, что сообщение удалили: веб-превью, например, показывает альбом под одним
номером. Поэтому Maruvan спрашивает Telegram о каждом сообщении, которое было в прежнем снимке и которого
нет в этом. Сообщение считается удалённым (*gone*), если Telegram говорит, что с таким номером ничего нет.
Удалёнными не считаются:

- сообщения, на которые этот снимок не смотрел: старше `max_messages`, `date_from` или начала запуска
  с `incremental`. О них спросит следующий полный снимок;
- сообщения, о которых Telegram не дал ясного ответа. Снимок предупреждает об этом, а следующий спросит
  снова;
- все сообщения, если в прежнем снимке имя канала принадлежало другому каналу.

Файл, который в этот раз не загружен, не делает новой версии сообщения.

- **Без аккаунта** каждый вопрос — отдельная страница с паузой `page_delay`, поэтому один снимок спрашивает
  не больше чем о 200 сообщениях, а следующий продолжает. Страницы лежат в файлах WARC.
- **Через аккаунт** в один запрос помещается до 99 сообщений. С `comments: true` Maruvan спрашивает
  и о комментариях. Он не спрашивает в обычных группах и личных чатах, где номера у каждого аккаунта
  свои, и об истории, которую группа скрывает от вступивших позже. Если Telegram показывает
  сообщение, которого не было в истории, в снимке его не хватает, и он частичный (код выхода 3).

Правила — в разделе [«История проекта»](../reference/storage-and-environment.md#история-проекта).

## См. также

- [Автоматизация и ИИ-агенты](automation-and-agents.md): сохранение канала
  [по расписанию](automation-and-agents.md#запуск-по-расписанию) (с версии 0.5)
- [Каталог стратегий, разделы 1.5 и 1.6](../../03-strategies.md)
- [ADR-0003: клиент Telegram](../../adr/0003-telegram-client.md)

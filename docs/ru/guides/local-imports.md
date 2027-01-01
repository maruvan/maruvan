# Локальный импорт: Google Takeout, почта, веб-архивы и Telegram

Это перевод английской страницы
[Local imports: Google Takeout, mail, web archives and Telegram](../../guides/local-imports.md), она — источник. Ссылки на другие страницы документации ведут на их переводы.

Четыре стратегии читают не ссылку, а файлы, которые у вас уже есть:

- `import.google.takeout` импортирует выгрузку аккаунта Google (Google Takeout).
- `import.mail` импортирует почтовые ящики: mbox, EML, EMLX из Apple Mail, Maildir и PST.
- `import.warc` импортирует веб-архивы других программ: файлы WARC и WACZ (новое в 0.7).
- `import.telegram_desktop` импортирует чаты, которые выгрузил Telegram Desktop (новое в 0.7).

Они ничего не отправляют по сети. Они копируют данные в пакет снимка с контрольными
суммами, сохраняют доказательство того, из чего сделан пакет, и строят сущности для
каждого файла, письма или страницы. Все умеют продолжать работу: прерванный импорт продолжается
с места остановки и не копирует уже сохранённые файлы повторно.

## Файлы проектов с `target.path`

Локальный импорт указывает файл или папку в `target.path` вместо `target.url`. Этому полю
нужен формат проекта 1.1 ([ADR-0020](../../adr/0020-local-import-target.md)):

- напишите `maruvan: "1.1"` в начале файла;
- относительный путь отсчитывается от папки файла проекта, поэтому папку проекта можно
  перенести на другой компьютер вместе с данными; `~` — домашняя папка;
- `strategy.id` обязателен: локальные файлы не распознаются, а `maruvan project new`
  принимает только ссылки. Напишите файл проекта вручную, а для
  [веб-архива](#веб-архивы-importwarc) или [чата Telegram](#telegram-importtelegram_desktop) его напишет `maruvan import`.

Проверьте файл перед первым запуском:

```bash
maruvan project validate project.yaml
```

`maruvan run project.yaml --dry-run` читает источник и выводит оценку, не записывая пакет.

См. [файл проекта: `target`](../reference/project-file.md#target).

## Google Takeout: `import.google.takeout`

Источник — один архив, любая часть выгрузки из нескольких частей, папка с частями или
распакованная выгрузка. Takeout делит большую выгрузку на `takeout-<time>-001.zip`,
`-002.zip` и так далее: укажите одну часть или их папку, и будут прочитаны все части.
Поддерживаются архивы ZIP и TGZ. Пути внутри архивов проверяются, поэтому ничего не
выходит за пределы пакета.

```yaml
maruvan: "1.1"
kind: project
name: my-google-2026
title: My Google account, December 2026
description: "Takeout export of my Google account: Photos, Drive and Keep."
target:
  path: takeout/            # next to project.yaml
strategy:
  id: import.google.takeout
  options:
    services: [photos, drive, keep]
    exclude: ["Google Photos/Trash/*"]
```

Важные параметры:

- `services`: какие сервисы импортировать. Известные имена: `photos`, `drive`, `mail`,
  `youtube`, `blogger`, `calendar`, `contacts`, `keep`, `chrome`, `maps`, `location`,
  `fit`, `tasks`. Папки узнаются по английским или русским названиям; неизвестные папки
  получают имя из слага своего названия. Пустой список импортирует всё.
- `exclude`: glob-шаблоны для путей внутри `Takeout/`.
- `photos_metadata` (включён по умолчанию): JSON рядом с каждым фото или видео — время
  съёмки, место, люди, описание — попадает в сущность медиафайла.
- `hash_archives` (включён по умолчанию): sha256 каждого архива попадает в манифест.
  Тогда большая выгрузка требует ещё одного чтения каждого архива.

Что получается:

```
data/
├── files/<service folder>/…     every file of the export with sha256, by its folder inside
│                                Takeout/ (such as files/Google Photos/…), without the
│                                Takeout/ prefix
├── raw/takeout/files.jsonl      the archive and the original path of each file
├── logs/skipped.tsv             skipped files and why: services, exclude, unsafe path
└── normalized/entities.jsonl.gz file and media entities
```

Исходные архивы не копируются: манифест перечисляет каждый архив с размером и sha256,
поэтому пакет доказывает, из чего он сделан.

Параметры: [справка](../reference/strategies.md#importgoogletakeout).

## Почта: `import.mail`

Источник — файл или папка с почтой: профиль Thunderbird, Maildir, папка Apple Mail, архив
Pipermail, отдельные файлы `.eml` или файл PST. Файлы распознаются по содержимому, а не по
именам; файлы gzip открываются прозрачно (архивы Pipermail — это `*.txt.gz`). Имена папок
берутся из путей: подпапки Thunderbird в `<name>.sbd/`, папки Maildir++ вида
`.Parent.Child`.

```yaml
maruvan: "1.1"
kind: project
name: old-mail
title: Old mailboxes
description: Thunderbird mailboxes of 2010–2020, without spam and trash.
target:
  path: ~/mail-archive/thunderbird-profile/Mail/
strategy:
  id: import.mail
  options:
    folders: ["Inbox", "Archive/*"]
    exclude: ["Trash*", "*/Junk"]
    extract_attachments: true
```

Важные параметры:

- `folders`: какие почтовые папки импортировать, в виде glob-шаблонов; шаблон захватывает
  и подпапки. Пустой список импортирует всё.
- `exclude`: glob-шаблоны для путей файлов внутри папки источника.
- `keep_source` (включён по умолчанию): хранить файлы mbox и PST целиком в `source/`
  вдобавок к EML каждого письма. Если его выключить, пакет станет вдвое меньше; sha256
  исходных файлов остаётся в манифесте.
- `extract_attachments`: сохранять вложения отдельными файлами рядом с каждым письмом,
  с сущностями файлов. Внутри EML они остаются в любом случае.

### Файлы PST и OST

Файлы PST и OST преобразует `readpst` из libpst. Maruvan ищет его в
[папке управляемых инструментов](../reference/storage-and-environment.md#папка-инструментов),
затем на `PATH`. `readpst` распространяется по лицензии GPL, поэтому Maruvan запускает его
как отдельную программу и никогда не включает в свой состав и не устанавливает. Установите
его одной из команд:

```bash
brew install libpst
```

```bash
apt install pst-utils
```

```bash
dnf install libpst
```

Или сами преобразуйте файл в mbox. Проверьте, что Maruvan находит `readpst`:

```bash
maruvan tools status readpst
```

`readpst` — необязательный инструмент `import.mail`: для mbox, EML, EMLX и Maildir больше
ничего не нужно. Без `readpst` источник только из файлов PST останавливает запуск с кодом
выхода 4 и этими инструкциями. В папке с другой почтой файлы PST пропускаются
с предупреждением и перечисляются в `logs/skipped.tsv`, а снимок получается частичным
(код выхода 3).

Что получается:

```
data/
├── mail/<folder>/000001.eml     each message as it was, one EML file per message
├── mail/<folder>/000001/…       its attachments, with extract_attachments: true
├── source/…                     mbox and PST files whole, with keep_source: true
├── raw/mail/*.jsonl             where each folder and message was in the source
└── normalized/entities.jsonl.gz message entities: sender, recipients, subject, date,
                                 text, thread and the list of attachments
```

Параметры: [справка](../reference/strategies.md#importmail).

## Веб-архивы: `import.warc`

Новое в 0.7. wget, grab-site, Heritrix, Browsertrix, ArchiveWeb.page и другие программы пишут сохранённое
в файлы WARC или в файлы WACZ, внутри которых лежат файлы WARC и список страниц. Одна команда делает проект
со снимком такого файла:

```bash
maruvan import old-site.wacz
```

Она принимает файлы `.warc`, `.warc.gz` и `.wacz`. Папка с ними на любой глубине становится одним снимком, потому
что программы вроде grab-site делят один обход на много файлов:

```bash
maruvan import ~/crawls/example.org-2019/
```

Дальше архив ничем не отличается от сайта, который обошёл сам Maruvan: его можно открыть через `maruvan view`, искать
его страницы через `maruvan search`, выгружать, цитировать, проверять.

Имя проекта берётся из имени файла, а название и адрес — из архива, если они там есть. Чтобы задать что-то
самому, напишите файл проекта вручную или измените тот, что сделала команда, и запустите `maruvan run NAME`:

```yaml
maruvan: "1.1"
kind: project
name: example-2019
title: Example.org до редизайна
description: "Обход example.org программой grab-site, май 2019."
target:
  path: ~/crawls/example.org-2019/
  url: https://example.org/
strategy:
  id: import.warc
```

Что происходит с файлами:

- **Записи не меняются.** Файл копируется как есть. Только файл, который не сжат или сжат целиком, сжимается
  заново, каждая запись отдельно: иначе просмотрщик не смог бы открыть из него страницу. Распакованное
  содержимое остаётся тем же до байта. SHA-256 исходного файла записан в `raw/warc/files.jsonl`.
- **Индекс строится по записям**, а не берётся из WACZ. Контрольные суммы из архива
  сверяются. Если сумма не сошлась, файл остаётся, а запуск заканчивается с кодом выхода 5.
- **Повреждённый файл читается до конца**, через повреждённые места. Снимок тогда `partial`, а места
  названы в `logs/damaged.tsv`.
- **Страницы** берутся из списка WACZ, с заголовком и текстом, которые показал браузер. В файле WARC такого списка
  нет: страницей считается каждая страница HTML, отданная без ошибки. Некоторые программы вносят в список WACZ
  лишь несколько страниц. Команда говорит, сколько осталось других, а параметр `detect_pages: true` добавляет их.
- Страницу или документ, которые записаны несколько раз, поиск находит в последнем виде. Более ранние тоже есть
  в снимке: просмотр открывает их по дате.

`maruvan cite` называет не только дату импорта, но и время, когда страницы были записаны.

```
data/
├── web/archive/…                the WARC files
├── web/indexes/, web/pages/     the index and the list of pages, made by Maruvan
├── raw/warc/files.jsonl         where each WARC file came from, its size and its sha256
├── raw/warc/<name>.wacz/…       what else the WACZ had: description, signature, lists, logs
├── logs/damaged.tsv             damaged places, wrong checksums and files that are not read
└── normalized/entities.jsonl.gz page and file entities
```

> [!WARNING]
> Другие программы записывают cookies и пароли браузера. Maruvan не меняет записи, поэтому они остаются
> в снимке. Команда говорит, в скольких запросах они есть. Просмотрите такой архив, прежде чем
> отдавать кому-то его или его выгрузку.

Не читаются файлы ARC и `.warc.zst`. В папке они делают снимок `partial`; сначала преобразуйте их в `.warc.gz`, например
ARC — командой `warcio recompress`. Страница, сохранённая со сжатием `br` или `zstd`, открывается в просмотре, но текста
для поиска у неё нет, если его нет в списке WACZ.

Параметры: [справка](../reference/strategies.md#importwarc).

## Telegram: `import.telegram_desktop`

Новое в 0.7. Telegram Desktop умеет выгрузить один чат («Экспорт истории чата» в меню чата) или весь аккаунт
(Настройки → Продвинутые настройки → Экспорт данных из Telegram). Для канала, который закрыли, или чата, из которого вы
вышли, такая папка часто единственная копия. Выберите там формат **JSON** («машиночитаемый»): экспорт только в HTML не читается.

Одна команда делает проект со снимком выгруженного чата:

```bash
maruvan import "~/Downloads/Telegram Desktop/ChatExport_2026-12-30"
```

Дальше чат ничем не отличается от канала, который сохранил сам Maruvan: его можно открыть через `maruvan view` или
в интерфейсе, искать сообщения через `maruvan search`, выгружать, проверять.

### Экспорт аккаунта

Каждый чат становится отдельным проектом. Без выбора команда ничего не импортирует и показывает список чатов:

```bash
maruvan import ~/Downloads/DataExport_2026-12-30
```

Назовите нужные по номеру или точному названию или возьмите все — это могут быть сотни проектов:

```bash
maruvan import ~/Downloads/DataExport_2026-12-30 --chat 1234567890 --chat "Открытые данные"
```

```bash
maruvan import ~/Downloads/DataExport_2026-12-30 --all-chats
```

В снимок попадает только выбранный чат. Контакты, сессии с их IP-адресами, истории и фотографии профиля
не импортируются.

### Файл проекта

```yaml
maruvan: "1.1"
kind: project
name: open-data-channel
title: Канал об открытых данных
description: "Мой экспорт канала, сделанный до его закрытия."
target:
  path: ~/Downloads/ChatExport_2026-12-30/
  url: https://t.me/opendata
strategy:
  id: import.telegram_desktop
```

- `target.url` необязателен. В экспорте нет публичного имени канала. Если указать его здесь, у сообщений появятся адреса,
  а история проекта сравнит экспорт с тем, что сохранили из канала [другие стратегии Telegram](telegram.md). Сам канал при этом значится изменённым: описания в экспорте нет.
- `chat`: номер или точное название чата в экспорте аккаунта.
- `timezone`: см. ниже.

Чтобы импортировать более новый экспорт того же чата, впишите его путь в файл проекта и запустите `maruvan run NAME`. История
покажет, что появилось и что исправлено. Она никогда не скажет, что сообщение удалено: экспорт бывает за период, и в файле это не указано.

### Что есть в снимке и чего нет

В экспорте меньше, чем в самом Telegram: нет просмотров, комментариев канала и признака, что несколько фото — один альбом.

**Файлы.** По умолчанию Telegram Desktop выгружает только фотографии до 8 МБ. Вместо любого другого файла он пишет, почему
его нет. Снимок всё равно полный: в нём есть всё, что есть в экспорте. Команда говорит, сколько таких файлов. Чтобы получить
их, выгрузите чат ещё раз со всеми видами файлов и большим пределом размера. Файл, который сообщение называет, а в папке его
нет, делает снимок `partial`.

**Время.** В экспортах Telegram Desktop до версии 4.0 (июнь 2022) есть только местное время компьютера, на котором их сделали. Оно
читается как время вашего компьютера, и команда об этом говорит. Если пояс был другой, укажите в параметрах
`timezone: Europe/Moscow` или `timezone: "+03:00"`.

**Повреждения.** Прерванный или повреждённый экспорт читается через повреждённые места. Снимок тогда `partial`.

```
data/
├── raw/telegram_desktop/result.json   the chat, byte for byte as Telegram Desktop wrote it
├── raw/telegram_desktop/files.jsonl   every file that a message names: where it is, or why it is not there
├── raw/telegram_desktop/import.json   the source, its size and sha256, the chat, the time zone
├── files/…                            photos, videos, documents and the rest, by their paths in the export
└── normalized/entities.jsonl.gz       channel, account, message and media entities
```

> [!WARNING]
> Чат — это слова других людей, а в пересланном контакте есть номер телефона, который остаётся в `result.json`. `maruvan export`
> предупреждает о снимке чата, который не открыт для всех. Просмотрите его, прежде чем кому-то отдавать.

Параметры: [справка](../reference/strategies.md#importtelegram_desktop).

## Ограничения

- Импорт читает только локальные файлы. Скачивание выгрузки из самого аккаунта не сделано.
- Выгрузки других аккаунтов (Facebook, VK и другие) описаны
  в [каталоге стратегий](../../03-strategies.md) и не сделаны, см. [дорожную карту](../roadmap.md).
- В выгрузке аккаунта есть персональные данные других людей: собеседников по переписке,
  людей на фото. Проверьте пакет, прежде чем делиться им.

## См. также

- [Прерванные и большие снимки](large-captures.md)
- [Пакет снимка](../concepts/capture-package.md)
- [ADR-0020: цель локального импорта](../../adr/0020-local-import-target.md)
- [ADR-0059: веб-архивы](../../adr/0059-web-archive-import.md)
- [ADR-0060: Telegram Desktop](../../adr/0060-telegram-desktop-import.md)
- [Каталог стратегий, разделы 1.14 и 1.15](../../03-strategies.md)

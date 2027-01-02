# Локальный импорт: Google Takeout, почта, веб-архивы, зеркала, Telegram, wparc и ydiskarc

Это перевод английской страницы
[Local imports: Google Takeout, mail, web archives, mirrors, Telegram, wparc and ydiskarc](../../guides/local-imports.md), она — источник. Ссылки на другие страницы документации ведут на их переводы.

Семь стратегий читают не ссылку, а файлы, которые у вас уже есть:

- `import.google.takeout` импортирует выгрузку аккаунта Google (Google Takeout).
- `import.mail` импортирует почтовые ящики: mbox, EML, EMLX из Apple Mail, Maildir и PST.
- `import.warc` импортирует веб-архивы других программ: файлы WARC и WACZ (новое в 0.7).
- `import.mirror` импортирует сайты, которые HTTrack или wget сохранили как файлы (новое в 0.7).
- `import.telegram_desktop` импортирует чаты, которые выгрузил Telegram Desktop (новое в 0.7).
- `import.wparc` и `import.ydiskarc` импортируют то, что инструменты wparc и ydiskarc сохранили без Maruvan (новое в 0.7).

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
  [веб-архива](#веб-архивы-importwarc), [зеркала сайта](#зеркала-httrack-и-wget-importmirror),
  [чата Telegram](#telegram-importtelegram_desktop) и
  [вывода wparc и ydiskarc](#вывод-wparc-и-ydiskarc-importwparc-importydiskarc) его напишет `maruvan import`.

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

Она принимает файлы `.warc`, `.warc.gz`, `.warc.xz` и `.wacz`. Папка с ними на любой глубине становится одним снимком, потому
что программы вроде grab-site делят один обход на много файлов:

```bash
maruvan import ~/crawls/example.org-2019/
```

В [интерфейсе](interface.md#импортировать-файлы) можно вместо этого перетащить файлы на страницу.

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
  Файл `.warc.xz` сжимается так всегда, поэтому его копия в снимке больше.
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

## Зеркала HTTrack и wget: `import.mirror`

Новое в 0.7. HTTrack и `wget --mirror` сохраняют сайт как папку с файлами, которую браузер открывает с диска. Если сайта больше
нет, такая папка часто единственная копия. Одна команда делает проект с её снимком:

```bash
maruvan import ~/mirrors/example.org
```

Нужна папка всего зеркала, а не одна из папок внутри: для HTTrack та, где лежат `hts-cache/` и `hts-log.txt`, для wget та,
где лежат папки с именами сайтов. Если в папке несколько зеркал HTTrack, у каждого будет свой проект. Зеркало в архиве
сначала распакуйте.

У зеркала wget нет своих признаков. Команда считает папку таким зеркалом, если все папки в ней названы как сайты и в них есть
страницы или если она сама названа как сайт и в ней есть страницы. Если рядом лежат файлы WARC (`wget --warc-file`), она [импортирует их](#веб-архивы-importwarc): в них есть и
ответы сервера.

### Файл проекта

Напишите его вручную для папки, которую команда не узнаёт, например для части зеркала:

```yaml
maruvan: "1.1"
kind: project
name: example-2012
title: Example.org in 2012
description: "The site as I saved it with wget in 2012."
target:
  path: ~/mirrors/old-site/
  url: https://example.org/
strategy:
  id: import.mirror
```

`target.url` нужен, только если ни HTTrack, ни имена папок не говорят, какой это сайт. Его `https` действует для файлов этого
сайта: в именах файлов его нет.

### Адреса файлов

В `raw/mirror/files.jsonl` у каждого файла есть адрес, а в `address_from` сказано, откуда он взят:

| `address_from` | Откуда адрес | Насколько он точен |
|---|---|---|
| `cache` | `hts-cache/` от HTTrack, где перечислен каждый запрошенный адрес | Сам адрес |
| `page` | комментарий, который HTTrack пишет в страницу | Сам адрес, часто без `https` |
| `path` | папка и имя файла | Догадка: `about.html` мог быть `/about` |

### Что есть в снимке

```
data/
├── files/…                       the files, in the folders of the mirror
├── raw/mirror/files.jsonl        every file: its path in the mirror, address, type, size and sha256
├── raw/mirror/mirror.json        the folder, the version of HTTrack, what was left out
├── raw/mirror/new.zip            the cache of HTTrack: the pages as the site sent them
└── normalized/entities.jsonl.gz  page and file entities
```

- **Страницы и документы** находит `maruvan search`, как у сайта, который обошёл Maruvan. Страницы, которые написал сам HTTrack, ответы
  с ошибкой и файлы `.orig` от wget остаются только файлами.
- **Это не веб-архив.** `maruvan view` показывает список страниц с их текстом и файлами, а не воспроизводит сайт. HTTrack
  изменил ссылки в страницах, чтобы они вели на файлы. Имя, которое годится не для каждой системы, например
  `index.html?p=2`, в снимке изменено, и ссылки на него там не открываются. Для чтения сохраните само зеркало.
- **Не копируются** `cookies.txt`, журналы с командной строкой, где может быть пароль, и остальной кэш.
  Их имена записаны в `mirror.json`.
- **О пробелах сказано.** Команда говорит, какие адреса HTTrack не смог сохранить, каких файлов в папке уже нет и не остановили ли
  HTTrack раньше конца. Снимок всё равно полный: в нём есть всё, что есть в папке.

Параметров нет, см. [справочник](../reference/strategies.md#importmirror).

## Telegram: `import.telegram_desktop`

Новое в 0.7. Telegram Desktop умеет выгрузить один чат («Экспорт истории чата» в меню чата) или весь аккаунт
(Настройки → Продвинутые настройки → Экспорт данных из Telegram). Для канала, который закрыли, или чата, из которого вы
вышли, такая папка часто единственная копия. Выберите там формат **JSON** («машиночитаемый»): экспорт только в HTML не читается.

Одна команда делает проект со снимком выгруженного чата:

```bash
maruvan import "~/Downloads/Telegram Desktop/ChatExport_2026-12-30"
```

ZIP с этой папкой тоже подходит, распаковывать его не нужно: `maruvan import ChatExport_2026-12-30.zip`.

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

## Вывод wparc и ydiskarc: `import.wparc`, `import.ydiskarc`

Новое в 0.7. [wparc](https://github.com/ruarxive/wparc) сохраняет сайты WordPress через их REST API, а
[ydiskarc](https://github.com/ruarxive/ydiskarc) — публичные папки Яндекс Диска. Maruvan сам запускает оба
инструмента для [WordPress](websites.md) и [Яндекс Диска](files-and-storage.md). Если вы запускали их отдельно, а сайта
или папки, возможно, уже нет, импортируйте папку, которую они сделали:

```bash
maruvan import ~/archive/blog.example.org
```

Если в папке лежат рядом несколько таких выводов, у каждого будет свой проект:

```bash
maruvan import ~/archive
```

Ни сеть, ни сами инструменты не нужны. В снимках те же сущности, что у `cms.wordpress.api` и
`cloud.yandex_disk.public`, поэтому просмотр и поиск работают так же.

### Файл проекта

```yaml
maruvan: "1.1"
kind: project
name: blog-2022
title: Example blog
description: "The blog as wparc saved it in 2022."
target:
  path: ~/archive/blog.example.org/
  url: https://blog.example.org/
strategy:
  id: import.wparc
```

`target.url` нужен, только если в выводе не сказано, откуда он. wparc сохраняет адрес в `data/wp-json.json`, а
ydiskarc — ссылку в `_metadata.json`. Для Яндекс Диска `target.url` проекта важнее сохранённой ссылки.

Если сайт или папка ещё существуют, в одном проекте может быть и то и другое: сначала импортируйте старый вывод, затем уберите `path`
из `target`, укажите стратегию `cms.wordpress.api` или `cloud.yandex_disk.public` и запустите проект ещё раз. История покажет, что
появилось и что изменилось с тех пор, как сделан вывод. Об удалённом она не скажет: стратегия сообщает о нём, только если
сама это видела. Для Яндекс Диска впишите ссылку на папку в `target.url` до импорта и не меняйте её.

Не импортируйте старый вывод в проект, где есть снимки новее. История идёт по времени снимков, поэтому старые тексты выглядели бы
как новая правка.

### Когда снимок неполный

Оба инструмента молчат о том, чего не смогли сохранить. Импорт сверяет файлы со списками, и снимок получает
статус `partial` (код выхода 3), если чего-то нет:

| Вывод | Чего нет |
|---|---|
| wparc | записей, страниц, комментариев или другого основного списка, который есть у сайта: wparc остановили или сайт ему отказал |
| wparc | медиафайла из списка; или на месте картинки лежит страница с ошибкой: wparc 2022 года сохранял и такие |
| ydiskarc | файла из списка |
| ydiskarc | элементов папки, где их больше 1000: ydiskarc читает только первую тысячу |
| ydiskarc | списка папки (`_metadata.json`), или он повреждён. Файлы, которые есть, сохраняются |

Каждый файл назван в `logs/skipped.tsv`. Вывод совсем без файлов считается полным, потому что файлы не просили: это `wparc dump` без
`wparc getfiles` или `ydiskarc sync --nofiles`. Команда об этом говорит.

ydiskarc не сверяет контрольные суммы, а Maruvan сверяет. Если файл не тот, который был в списке Яндекс Диска, например
скачивание оборвалось, он сохраняется, а запуск заканчивается с кодом выхода 5.

### Что есть в снимке

```
data/
├── raw/wparc/<host>/data/…        файлы из data/, какими их записал wparc
├── raw/ydiskarc/…/_metadata.json  ответы Яндекс Диска, какими их сохранил ydiskarc
├── raw/yadisk/inventory.jsonl     каждый файл Яндекс Диска: контрольные суммы и место
├── files/…                        медиа и файлы по их путям в источнике
├── logs/skipped.tsv               что есть в списках и чего нет в выводе
└── normalized/entities.jsonl.gz   сущности
```

- Файлы, которых нет ни в одном списке, тоже сохраняются: список мог измениться между двумя запусками инструмента. Только если
  ссылка вела на один файл Яндекс Диска, другие файлы из папки не импортируются, и команда об этом говорит.
- `index.sqlite3` и `dump.warc.gz` от wparc не копируются: wparc делает их из `data/`. Скрытые файлы тоже не
  копируются, поэтому ключ API из `.ydiskarc` никогда не попадёт в снимок.
- `ydiskarc full` сохраняет папку одним файлом ZIP. Он остаётся одним файлом: его содержимое не перечисляется.
- В выводе не сказано, когда он сделан. В поле `files_written` покрытия — время файлов на вашем диске;
  при копировании оно могло измениться.

> [!WARNING]
> wparc может работать с логином. Тогда в записях есть черновики и адреса почты авторов, и они остаются в `raw/wparc/`. Импорт говорит, сколько
> таких записей, а `maruvan export` предупреждает об этом снимке.

Параметров нет, см. справочник по [`import.wparc`](../reference/strategies.md#importwparc) и
[`import.ydiskarc`](../reference/strategies.md#importydiskarc).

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
- [ADR-0061: вывод wparc и ydiskarc](../../adr/0061-tool-output-import.md)
- [ADR-0065: зеркала HTTrack и wget](../../adr/0065-mirror-import.md)
- [Каталог стратегий, разделы 1.14 и 1.15](../../03-strategies.md)

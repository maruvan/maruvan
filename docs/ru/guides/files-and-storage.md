# Файлы, FTP, S3 и облачные диски

Это перевод английской страницы [Files, FTP, S3 and cloud drives](../../guides/files-and-storage.md),
она — источник. Ссылки на другие страницы документации ведут на их переводы.

Шесть стратегий сохраняют файлы и папки, которые сервер отдаёт без входа:

| Источник | Стратегия | Ссылка |
|---|---|---|
| Файл по прямой ссылке | `file.http` | `https://example.org/report.pdf` |
| Папка или файл на анонимном FTP-сервере | `storage.ftp` | `ftp://ftp.example.org/pub/` |
| Публичный бакет S3, MinIO или Yandex Object Storage | `storage.s3.public` | `https://example-bucket.s3.amazonaws.com/data/` |
| Публичная общая папка Nextcloud или ownCloud | `cloud.nextcloud.public` | `https://cloud.example.org/s/AbCdEf123` |
| Публичный файл или папка Яндекс Диска | `cloud.yandex_disk.public` | `https://disk.yandex.ru/d/AbCdEf123` |
| Папка, файл или документ Google Drive с доступом по ссылке | `cloud.gdrive.public` | `https://drive.google.com/drive/folders/AbCdEf123` |

Каждая записывает обмен с сервером в WARC (`data/api/*.warc.gz`) и кладёт файлы
в `data/files/` со структурой папок источника. Для каждого файла считаются контрольные
суммы. Если сервер сообщает свои суммы, они сверяются с ними.

## Короткий пример

```bash
maruvan detect https://example.org/report.pdf
```

```bash
maruvan project new https://example.org/report.pdf -o project.yaml
```

```bash
maruvan run project.yaml
```

Те же три команды работают со ссылкой `ftp://`, адресом бакета или ссылкой на общую
папку: распознавание узнаёт источник и предлагает его стратегию.

## Где лежит содержимое файлов

У `file.http`, `storage.ftp`, `storage.s3.public`, `cloud.nextcloud.public`,
`cloud.yandex_disk.public` и `cloud.gdrive.public` (и у вики-стратегий для загруженных
файлов) есть два общих параметра:

| `payload_policy` | Содержимое файла |
|---|---|
| `auto` (по умолчанию) | В `data/files/` и в WARC до `payload_threshold` (по умолчанию 100 МБ); файлы больше — только в `data/files/`. С версии 0.5 файл, который уже есть в прошлом снимке проекта, тоже лежит [только в `data/files/`](../reference/storage-and-environment.md#файлы-общие-для-снимков) |
| `both` | В `data/files/` и в WARC |
| `files-only` | Только в `data/files/`; WARC хранит запрос и запись `metadata` с заголовками ответа, размером, sha256 и местом, где лежит файл |
| `warc-only` | Только в WARC |

`both` хранит полную запись веб-архива для каждого файла; `files-only` вдвое сокращает
место на диске для больших файлов. См.
[прерванные и большие снимки](large-captures.md#куда-попадают-большие-файлы).

## Файл по ссылке: `file.http`

Скачивает один файл, записывает обмен в WARC и считает его sha256. Имя файла берётся
из `Content-Disposition` или из адреса и приводится к виду, безопасному для любой файловой
системы.

```yaml
maruvan: "1.0"
kind: project
name: example-annual-report
title: Example annual report 2026
description: The PDF of the annual report published on example.org.
target:
  url: https://example.org/files/annual-report-2026.pdf
  type: file
  scope: file
strategy:
  id: file.http
  options:
    expected_sha256: 3f5a9c0e1d2b4a6f8e7c9b0a1d2e3f4a5b6c7d8e9f0a1b2c3d4e5f6a7b8c9d0e
    max_bytes: 2GB
```

- `expected_sha256`: ожидаемая контрольная сумма (64 шестнадцатеричные цифры в нижнем
  регистре). При несовпадении файл всё равно сохраняется, предупреждение объясняет
  расхождение, а запуск завершается с кодом выхода 5.
- `max_bytes`: не скачивать файлы больше этого размера. Файл больше останавливает запуск
  с кодом выхода 2, и ничего не сохраняется.

Оборвавшаяся загрузка продолжается, а не начинается заново, если сервер это позволяет:
он прислал с файлом `Accept-Ranges: bytes` и `ETag` или `Last-Modified`. Maruvan
запрашивает остаток с `Range` и `If-Range` и принимает его, только если сервер отвечает
`206` для той же версии файла. Если файл изменился или сервер не умеет отдавать части,
загрузка начинается заново с байта 0. Повторы, которые не принесли новых байтов,
засчитываются как сетевые повторы.

Когда повторы кончаются, запуск завершается с кодом выхода 1, оставляет полученную часть
в снимке `.partial` и сообщает об этом:

```
the download of https://example.org/files/dump.zip broke off at byte 1073741824 of 2147483648: ...; the received part is kept, run the same command again to continue it
```

Запустите ту же команду снова, чтобы продолжить с этого байта, в том числе после Ctrl+C
или `kill -9`. `--fresh` начинает заново. См.
[остановку и продолжение](large-captures.md#остановка-и-продолжение).

Файл, собранный из нескольких ответов, всегда сохраняется в `data/files/`: это не один
HTTP-ответ. Поэтому WARC хранит для каждой части запись `request` и запись `metadata`
с её диапазоном байтов и статусом, а для файла — одну запись `metadata` с его sha256
и списком частей. При `payload_policy: warc-only` предупреждение сообщает, что файл
ушёл в `data/files/`.

Распознавание считает ссылку файлом, когда сервер отдаёт её как вложение или как что-то
кроме HTML. Известное расширение файла лишь повышает уверенность распознавания.

Параметры: [справка](../reference/strategies.md#filehttp).

## FTP-сервер: `storage.ftp`

Обходит папки анонимного FTP-сервера в ширину, начиная со стартовой папки. Каждый список
папки и каждый файл — запись WARC `resource` со своим адресом `ftp://`. Запись `metadata`
рядом с ней хранит диалог управляющего соединения FTP, как это делает Heritrix. Пароль
никогда не записывается.

```yaml
maruvan: "1.0"
kind: project
name: example-ftp-pub
title: ftp.example.org /pub
description: The public folder of the old FTP server of Example.
target:
  url: ftp://ftp.example.org/pub/
  type: ftp
  scope: folder
strategy:
  id: storage.ftp
  options:
    encoding: cp1251
    exclude: ["*.iso", "incoming/*"]
    max_total_bytes: 50GB
```

- `encoding` (по умолчанию `utf-8`): кодировка имён файлов на сервере. Старые русские
  серверы часто используют `cp1251`, `koi8-r` или `cp866`.
- `max_depth` (по умолчанию 30): сколько уровней папок ниже стартовой; `0` сохраняет
  только стартовую папку.
- `include` и `exclude`: glob-шаблоны для путей относительно стартовой папки, например
  `docs/*.pdf`. В исключённую папку обход не заходит.
- `max_files`, `max_total_bytes`, `max_file_bytes`: ограничения.
- `retries` (по умолчанию 3): сколько раз переподключаться после обрыва соединения.

Прерванный снимок продолжается с места остановки; файл продолжается командой `REST`, если
сервер её поддерживает. Так же продолжается снимок, сервер которого перестал отвечать (код
выхода 1) или пропал (код выхода 8), даже если в следующий раз его всё ещё нет: запустите ту же
команду позже.

Поддерживается только анонимный вход. Учётные записи FTP, FTPS и SFTP пока не сделаны.

Параметры: [справка](../reference/strategies.md#storageftp).

## Публичный бакет S3: `storage.s3.public`

Получает список публичного бакета страница за страницей без подписи (`ListObjectsV2` или
форма V1, если сервер отвечает в ней) и скачивает его объекты. Ключи одной страницы списка
скачиваются до запроса следующей страницы, поэтому очередь остаётся маленькой даже
в бакетах с миллионами ключей. ETag простой загрузки — это MD5 объекта, и он проверяется.

Стратегия работает с Amazon S3, Yandex Object Storage, DigitalOcean Spaces и другими
S3-совместимыми серверами, например MinIO и Ceph.

```yaml
maruvan: "1.0"
kind: project
name: example-open-data
title: Example open data bucket
description: Public datasets of Example in the bucket example-open-data.
target:
  url: https://example-open-data.s3.amazonaws.com/datasets/
  type: storage.s3
  scope: folder
strategy:
  id: storage.s3.public
  options:
    include: ["*.csv", "*.json"]
    max_total_bytes: 100GB
```

- Префикс в ссылке (выше это `datasets/`) ограничивает снимок ключами под ним.
- `style`: `virtual` (бакет в имени хоста), `path` (бакет — первый сегмент пути) или
  `auto`: для известных хостов стиль известен заранее, другие серверы сначала пробуются
  в стиле path.
- `include` и `exclude`: glob-шаблоны для ключей относительно префикса.
- `page_size` (по умолчанию 1000): сколько ключей в одном запросе списка.
- Объект, ответ с которым оборвался, запрашивается снова; тот, что так и не пришёл целиком,
  пропускается и попадает в `logs/skipped.tsv` (`failed:network`). Если не пришли пять подряд,
  запуск останавливается с кодом 1, и та же команда продолжает с них.

Адреса сайтов бакетов (`*.s3-website-*`) отдают индексные страницы, а не списки:
используйте REST-адрес бакета.

Параметры: [справка](../reference/strategies.md#storages3public).

## Общая папка Nextcloud или ownCloud: `cloud.nextcloud.public`

Обходит публичную общую папку по WebDAV без учётной записи: `PROPFIND` получает список
папки, `GET` скачивает файл. Каждый обмен вместе с телом запроса `PROPFIND` идёт в WARC.
Контрольные суммы, которые хранит сервер (SHA1, MD5), проверяются.

```yaml
maruvan: "1.0"
kind: project
name: example-share
title: Example project files
description: The public Nextcloud share with the files of the Example project.
target:
  url: https://cloud.example.org/s/AbCdEf123
  type: cloud.nextcloud
  scope: folder
strategy:
  id: cloud.nextcloud.public
```

- `endpoint`: `dav` (`/public.php/dav/files/<token>`, Nextcloud 29 и новее), `webdav`
  (`/public.php/webdav`, более старые Nextcloud и ownCloud) или `auto`: сначала `dav`,
  затем `webdav`.
- `max_depth`, `include`, `exclude` и ограничения работают так же, как для FTP.
- С файлами и папками, ответы с которыми обрываются, — то же, что с объектами бакета S3.

Общие папки с паролем пока не поддерживаются: распознавание отмечает их, а запуск
останавливается с объяснением.

Параметры: [справка](../reference/strategies.md#cloudnextcloudpublic).

## Файл или папка Яндекс Диска: `cloud.yandex_disk.public`

Сохраняет публичный файл или папку Яндекс Диска (`https://disk.yandex.ru/d/…`,
`https://disk.360.yandex.ru/d/…`, `yadi.sk/…`) без учётной записи, в три шага:

1. Maruvan получает список ресурса через публичный API Яндекс Диска. Ответы API идут
   в WARC (`data/api/yadisk-api-*.warc.gz`).
2. Внешний инструмент **ydiskarc** скачивает файлы.
3. Maruvan сверяет размер, MD5 и SHA-256 каждого файла с данными API и переносит файлы
   в `data/files/` со структурой папок ресурса.

```yaml
maruvan: "1.0"
kind: project
name: example-disk
title: Example public folder
description: The public Yandex Disk folder with the materials of the Example project.
target:
  url: https://disk.yandex.ru/d/AbCdEf123
  type: cloud.yandex_disk
  scope: folder
strategy:
  id: cloud.yandex_disk.public
```

ydiskarc — отдельная программа (лицензия MIT). Установите её и проверьте, что Maruvan её
находит:

```bash
maruvan tools install ydiskarc
```

(или сами: `uv tool install ydiskarc==1.1.0 --with tqdm`: ydiskarc 1.1.0 нужен `tqdm`, но сам
он его не ставит. Если запуск сообщает `No module named 'tqdm'`, выполните `maruvan tools
install ydiskarc` ещё раз)

```bash
maruvan tools status ydiskarc
```

Без ydiskarc стратегия отмечена как недоступная, и `maruvan run` завершается с кодом 4.

- Сохраняется весь публичный ресурс. Для папки внутри публичной папки (`/d/KEY/path`)
  используйте ссылку на саму публичную папку.
- `metadata_only`: сохранить структуру и метаданные (ответы API, опись и сущности) без
  файлов.
- `verify_checksums` (включён по умолчанию): файл, который не совпал с контрольными суммами
  API, сохраняется, а запуск завершается с кодом выхода 5.
- `parallel`: параллельные загрузки, с ydiskarc 1.2 и новее.
- `payload_policy` и `payload_threshold` работают, как описано в разделе
  [где лежит содержимое файлов](#где-лежит-содержимое-файлов). ydiskarc скачивает файлы
  в обход записи в WARC, поэтому WARC получает запись `resource` с содержимым файла или
  запись `metadata` с дайджестом и путём к файлу.

Кроме `data/files/`, снимок хранит необработанный вывод ydiskarc в `data/raw/ydiskarc/`
и результат проверки каждого файла в `data/raw/yadisk/inventory.jsonl`. Файлы, которые
ydiskarc не сохранил, перечислены в `data/logs/skipped.tsv`, и снимок получается частичным
(код выхода 3).

Параметры: [справка](../reference/strategies.md#cloudyandex_diskpublic).

## Папка, файл или документ Google Drive: `cloud.gdrive.public`

Сохраняет папку Google Drive с подпапками, файл или документ Google, открытые всем, у кого
есть ссылка. Ничто не просит вас войти, и проверки доступа никогда не обходятся.

```yaml
maruvan: "1.0"
kind: project
name: example-drive
title: Example shared folder
description: The Google Drive folder with the public materials of the Example project.
target:
  url: https://drive.google.com/drive/folders/AbCdEf123
  type: cloud.gdrive
  scope: folder
strategy:
  id: cloud.gdrive.public
```

Стратегия работает одним из двух способов, его выбирает `mode`:

- **`web`, без ключа** (по умолчанию, когда ключ не указан). Список папки берётся
  с веб-страницы Drive, файлы — по ссылкам на скачивание, которыми пользуется браузер.
  Размеры до запуска неизвестны, и контрольных сумм для проверки нет. Эти страницы — не
  API, поэтому Google может их изменить.
- **`api_key`, с API-ключом Google.** Drive API v3 даёт полные списки с размерами,
  а Maruvan проверяет MD5, SHA-1 и SHA-256, которые сообщает Drive. Создайте ключ в Google
  Cloud, добавьте его командой `maruvan auth add api_key` и укажите `api_key:NAME`
  в `credentials`; см. [руководство по входу](logins-and-certificates.md#api-ключи). В WARC ключ
  маскируется.

Документы Google выгружаются в файлы: Docs — в DOCX и PDF, Sheets — в XLSX и PDF, Slides —
в PPTX и PDF, Drawings — в SVG и PNG. `export_formats` заменяет форматы одного вида,
а `odf: true` добавляет ODT, ODS и ODP. У Google Forms и Sites нет файла для выгрузки.

- `include`, `exclude`, `skip_types`, `accept_types`, `max_depth` и ограничения работают
  так же, как для FTP; `metadata_only` получает списки папок и ничего не скачивает.
- Google ограничивает скачивание популярного файла на сутки. Такой файл пробуется снова
  в конце запуска (`quota_retries`); если он так и не скачался, снимок получается
  частичным (код выхода 3). Запустите ту же команду позже: сохранённые файлы не скачиваются
  повторно.
- Квота вашего ключа API — другая: когда она исчерпана, запуск останавливается с кодом выхода
  7, классом `quota` и причиной, которую назвал Google (с версии 0.2). Снимок
  сохраняет то, что уже есть, и та же команда продолжит с этого места, когда квота вернётся.
- Объекты, которые просят войти, файлы, владелец которых запретил скачивание, и объекты,
  которые нельзя выгрузить, не сохраняются. `logs/skipped.tsv` перечисляет их с причиной.
  Если стартовая ссылка просит войти, запуск завершается с кодом выхода 4.

Параметры: [справка](../reference/strategies.md#cloudgdrivepublic).

## Что получается

```
data/
├── api/<prefix>-*.warc.gz       every exchange: listings, PROPFIND, downloads; the prefix is
│                                file, ftp, s3, nextcloud, yadisk-api or gdrive
├── files/…                      the files in the folder structure of the source
├── logs/skipped.tsv             files that were not saved and why (when there are any)
└── normalized/entities.jsonl.gz folder and file entities with sizes and checksums
```

[Интерфейс](interface.md#смотреть-файлы) показывает их файловым менеджером,
[HTML-просмотр](export.md) — списками.

## Сохранить источник ещё раз

Запустите тот же проект снова: Maruvan сделает новый снимок, сравнит его с прежними и скажет, что
изменилось в источнике (с версии 0.5, все стратегии этой страницы, кроме `file.http`):

```text
since the last capture: 12 new, 3 changed, 2 gone
```

Перечислит их [`maruvan captures diff NAME`](../reference/cli.md#maruvan-captures-diff), а в `--json` покажет размер
и SHA-256 обеих версий файла.

Файл считается удалённым (*gone*), только если снимок прочитал список его папки до конца и файла там
не было. Удалёнными не считаются:

- файлы, которые проект пропускает (`max_file_bytes`, `skip_types`, `exclude`, `max_depth`) или которые
  не удалось скачать: в списке они есть;
- всё, что лежит в папке, которую не удалось прочитать или чей список неполон или непонятен;
- всё, если лимит остановил снимок раньше, чем были прочитаны все папки.

Список папки Google Drive без ключа API не доказывает удаления, если он пуст или в нём больше
100 элементов: Google не сообщает, полная ли это страница. Чтобы знать точно, добавьте
[ключ API](#папка-файл-или-документ-google-drive-cloudgdrivepublic). Правила — в описании
[истории проекта](../reference/storage-and-environment.md#история-проекта).

### Только то, что изменилось

С версии 0.5 запуск может пропустить файлы, которые не изменились (все стратегии этой страницы, кроме
`file.http`):

```bash
maruvan run NAME --incremental
```

Он снова читает все списки, сравнивает каждый файл с тем, что есть в прежних снимках, и скачивает
только новые и изменённые. В интерфейсе это кнопка **Сохранить только изменения**. Просмотр
по-прежнему показывает все файлы и говорит, в каком снимке лежит каждый.

| Источник | Файл считается прежним, если совпали |
|---|---|
| FTP | Размер и дата. Сервер без `MLSD` сообщает дату до минуты, а у старых файлов только день |
| S3 | ETag и размер |
| Nextcloud, ownCloud | Путь, ETag (без него дата) и размер |
| Яндекс Диск | Путь, SHA-256 (без него MD5) и размер |
| Google Drive с [ключом API](#папка-файл-или-документ-google-drive-cloudgdrivepublic) | Путь, контрольные суммы и размер; у документа Google — время последней правки и форматы из проекта |

- Перенесённый или переименованный файл скачивается снова. Исключение — ссылка Nextcloud на один
  файл: пути сервер не сообщает, и одно новое имя останется незамеченным.
- У FTP нет контрольных сумм: файл, который изменился, но сохранил размер и дату, останется
  незамеченным. Его найдёт полный снимок.
- Google Drive без ключа API не сообщает ни сумм, ни точного времени, поэтому всё скачивается снова.
- То, что прежний снимок не смог сохранить или сохранил повреждённым, скачивается снова.

Запуск делает полный снимок и объясняет почему, если опереться не на что: последний снимок сделан другой
стратегией, с другим входом или с другого адреса, нужный снимок повреждён или его здесь нет, либо
стратегия каждый раз сохраняет всё. Прерванный запуск продолжается в том режиме, в котором начат;
`--fresh` начинает заново.

Инкрементальному снимку нужны снимки до него, вплоть до последнего полного. `maruvan captures delete`
не удаляет их без него. См. [инкрементальные снимки](../concepts/capture-package.md#инкрементальные-снимки).

## Ограничения

- Без входа: только публичные файлы, анонимный FTP, запросы S3 без подписи, общие папки
  без пароля и объекты Drive, открытые всем, у кого есть ссылка.
- `file.http` сохраняет один файл. Чтобы сохранить много файлов по ссылкам со страницы,
  сделайте обход страницы стратегией `web.site.http` с `accept_types` или `goal: text`; см.
  [сайты](websites.md#сначала-содержимое-цель-и-приоритет).

## См. также

- [Прерванные и большие снимки](large-captures.md)
- [Экспорт](export.md)
- [Каталог стратегий, разделы 1.7–1.9, 1.11–1.13](../../03-strategies.md)

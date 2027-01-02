# Пакет снимка

Это перевод английской страницы [The capture package](../../concepts/capture-package.md),
она — источник. Ссылки на другие страницы документации ведут на их переводы.

Каждый запуск проекта создаёт один *снимок*. Снимок — это папка в формате
[BagIt 1.0](https://www.rfc-editor.org/rfc/rfc8493): файлы содержимого (payload) в `data/`,
контрольные суммы всех этих файлов и несколько служебных файлов (tag files), которые
описывают снимок. Пакет задуман так, чтобы его можно было понять и проверить без Maruvan.

Эта страница описывает, что внутри. Как выгрузить снимок из хранилища в файл — в
руководстве [Экспорт](../guides/export.md).

## Структура

```
20261203T073108Z-cap_01M8XD0VM8EYA7FJSX008WZ8Q4/
├── bagit.txt                BagIt version and tag file encoding
├── bag-info.txt             capture id, title, project id, status, payload size
├── manifest-sha256.txt      sha256 of every payload file
├── tagmanifest-sha256.txt   sha256 of the tag files
├── maruvan.json             provenance manifest
├── project.yaml             the project file used for this run
├── README.txt               a short description for people
└── data/                    payload: what was saved
```

Имя папки — время начала в UTC и идентификатор снимка. Идентификаторы снимков, проектов
и сущностей — это ULID с префиксом типа: `cap_…`, `prj_…`, `ent_…`.

## Служебные файлы

**`bag-info.txt`** содержит:

- `Bagging-Date`, `Bag-Software-Agent` (`Maruvan/<version>`) и `Payload-Oxum` (байты
  и число файлов содержимого);
- `External-Identifier` — идентификатор снимка;
- `External-Description` — название проекта;
- `Maruvan-Project-ID` — постоянный идентификатор проекта;
- `Maruvan-Status` — `complete` или `partial`;
- `Source-Organization` — `operator` проекта, если проект его задаёт.

**`maruvan.json`** — манифест происхождения. Он следует
[схеме `manifest`](../../../schemas/src/maruvan_schemas/json/manifest-1.0.schema.json)
и записывает:

- проект: идентификатор, имя, название, коллекцию, sha256 копии проекта, входной URL
  или путь, канонический URL, тип ресурса и охват;
- стратегию: идентификатор, версию и параметры в том виде, в каком они применялись;
- программы: Maruvan, Python, пакет стратегии и библиотеки, браузер и внешние
  инструменты, которые запускались, с их версиями;
- `started_at`, `finished_at` и `status`;
- `mode` (с версии 0.5): `full`, или `incremental`, если того, что не изменилось после
  `parent_capture_id`, в снимке нет (см. [инкрементальные снимки](#инкрементальные-снимки));
- `stats` (запросы, байты, сущности) и `coverage` (что сохранено полностью, почему снимок
  остановился раньше и, с версии 0.5, [что проверено](#что-снимок-проверил));
- окружение: ОС, использовался ли прокси, User-Agent, политику `robots.txt` (`n/a` для
  стратегий, где она неприменима), проверку TLS, маскированные заголовки, подмены адресов
  хостов и привязки клиентских сертификатов, если они использовались;
- `artifacts`: каждый файл содержимого с путём, ролью, размером, sha256 и MIME-типом,
  а также схему его формата, если MIME-тип её не сообщает (см.
  [схемы данных](#схемы-данных)).

URL в манифесте проходят маскирование секретов (см.
[Безопасность и этика](safety-and-ethics.md#секреты)).

**`project.yaml`** — копия сохранённого файла проекта на момент начала запуска. Секреты
в URL (секретные параметры запроса, пароль в `user:password@`) заменены на `<masked>`.
Ссылки на переменные окружения, например `${MARUVAN_PROXY}`, остаются как есть: копия
говорит, откуда взялось значение, но не раскрывает его.

**`README.txt`** простым текстом рассказывает, что это за снимок, откуда он, когда и какой
стратегией сделан и где что искать внутри.

## Папки содержимого

Какие папки появятся, зависит от стратегии. Все они лежат в `data/`.

| Папка | Содержимое | Кто пишет |
|---|---|---|
| `web/` | Веб-снимок в структуре WACZ (см. ниже) | `web.site.http`, `web.site.browser`, `web.site.browsertrix`, `web.page.browser`, `telegram.channel.preview`, `import.warc` |
| `api/` | Файлы WARC с запросами и ответами стратегий API и протоколов | `file.http`, `feed.rss`, `storage.ftp`, `storage.s3.public`, `cloud.nextcloud.public`, `cloud.yandex_disk.public`, `cloud.gdrive.public`, `wiki.*` |
| `files/` | Скачанные или импортированные файлы в структуре папок источника | `file.http`, `feed.rss`, `video.ytdlp`, `storage.ftp`, `storage.s3.public`, `cloud.nextcloud.public`, `cloud.yandex_disk.public`, `cloud.gdrive.public`, `cms.wordpress.*` (медиафайлы), `wiki.*` (загруженные файлы), `import.google.takeout` (по сервисам), `web.page.browser` (PDF и слепок DOM) |
| `screenshots/` | PNG всей страницы и миниатюра WebP каждой страницы | `web.page.browser` |
| `media/<message id>/` | Фото, видео, голосовые сообщения и стикеры | `telegram.channel.preview` |
| `raw/telegram_preview/` | Сведения о канале и сообщения в JSON | `telegram.channel.preview` |
| `wiki/` | `site.json`, `pages.jsonl`, `revisions.jsonl.gz`, `files.jsonl`; у MediaWiki также `dump.xml.gz` и `logs.jsonl.gz` | `wiki.*` |
| `mail/<folder>/` | Один файл EML на письмо, в структуре почтовых папок | `import.mail` |
| `source/` | Файлы mbox и PST целиком | `import.mail` (с `keep_source`) |
| `raw/<tool>/` | Собственный вывод внешнего инструмента | стратегии, которые запускают внешние инструменты |
| `raw/yadisk/`, `raw/gdrive/` | `inventory.jsonl`: каждый файл из списка с результатом проверки его контрольной суммы | `cloud.yandex_disk.public`, `import.ydiskarc`, `cloud.gdrive.public` |
| `raw/feed/` | `page-0001.xml`, …: страницы ленты, как они пришли; `pages.jsonl` и `media.jsonl`: по строке на страницу и на вложенный файл (с версии 0.7) | `feed.rss` |
| `raw/yt-dlp/` | `videos.jsonl` и `lists.jsonl`: по строке на ролик и на список; `videos/` и `lists/`: что о них сообщил yt-dlp, без cookies и временных адресов (с версии 0.7) | `video.ytdlp` |
| `raw/browser/` | `pages.jsonl`: что показал браузер, по страницам: заголовок, язык и текст с экрана | `web.page.browser`, `web.site.browser` |
| `raw/browsertrix-crawler/` | `pages.jsonl`, `extraPages.jsonl`, `skippedPages.jsonl`: страницы, которые открыл Browsertrix Crawler, и адреса, которые он пропустил; `settings.yaml`: что ему было задано (с версии 0.7) | `web.site.browsertrix` |
| `raw/warc/` | `files.jsonl`: откуда взят каждый файл WARC и его контрольная сумма там; остальные файлы WACZ (с 0.7) | `import.warc` |
| `raw/mirror/` | `files.jsonl`: каждый файл зеркала с его адресом; `mirror.json`: папка и что её сделало; `new.zip`: кэш HTTrack (с 0.7) | `import.mirror` |
| `raw/telegram_desktop/` | `result.json`: чат, каким его выгрузил Telegram Desktop; `files.jsonl`: файлы, которые называют сообщения; `import.json`: источник и его контрольная сумма (с 0.7) | `import.telegram_desktop` |
| `raw/takeout/` | `files.jsonl`: архив и исходный путь каждого импортированного файла | `import.google.takeout` |
| `raw/mail/` | `folders.jsonl` и `messages.jsonl`: где папка и письмо были в источнике | `import.mail` |
| `logs/` | `maruvan.jsonl`, журнал задания: события запусков с замаскированными секретами; журналы стратегий, например `skipped.tsv`, и `<tool>.log` каждого запуска внешнего инструмента | каждый снимок (`maruvan.jsonl`); `feed.rss`, `storage.ftp`, `storage.s3.public`, `cloud.nextcloud.public`, `cloud.yandex_disk.public`, `cloud.gdrive.public`, `import.mail`, `import.google.takeout`, `import.warc`, стратегии, которые запускают внешние инструменты |
| `normalized/` | `entities.jsonl.gz`: нормализованные сущности; `checked.jsonl.gz` (с версии 0.5): [что снимок проверил и не сохранил](#что-снимок-проверил) | все стратегии, которые создают сущности; `checked.jsonl.gz` — стратегии, которые об этом сообщают |

Что именно сохраняет каждая стратегия — в [руководствах](../guides/README.md).

### Веб-часть: структура WACZ

Папка `data/web/` устроена по [WACZ 1.1.1](https://specs.webrecorder.net/wacz/1.1.1/), поэтому
её можно упаковать в ZIP и воспроизвести без переупаковки:

```
data/web/
├── archive/*.warc.gz        WARC files
├── indexes/index.cdxj       CDXJ index of the WARC records
├── pages/pages.jsonl        list of pages
├── logs/                    crawl.log.tsv and skipped.tsv
├── datapackage.json         WACZ package descriptor with sha256 of every file
└── datapackage-digest.json  digest of datapackage.json
```

`maruvan export CAPTURE --format wacz` упаковывает эту папку в файл `.wacz`.

### Нормализованные сущности

Файл `data/normalized/entities.jsonl.gz` хранит по одному объекту JSON в строке и сжат
gzip. Каждая сущность следует
[схеме `entity`](../../../schemas/src/maruvan_schemas/json/entity-1.0.schema.json):
`id`, `kind` (`file`, `page`, `message`, …), `url`, `title`, даты, автор, сведения
о файле с sha256 и `raw_ref` — артефакт и запись исходного слоя, из которых построена
сущность.

В файле то, что прочитала из источника версия Maruvan, которая сделала снимок. Более новая
версия может построить сущности заново командой
[`maruvan normalize`](../reference/cli.md#maruvan-normalize) (с версии 0.2): они
лежат в хранилище, вне пакета, с теми же идентификаторами.

`maruvan export CAPTURE --format jsonl` записывает их в обычный файл `.jsonl`.

`kind` и общие поля одинаковы у всех стратегий. Поля, которые есть только у одной
платформы, например подписчики канала Telegram или заголовок `From` письма, лежат
в `extra`; их схема зависит от стратегии (см. ниже).

### Что снимок проверил

С версии 0.5 (версия манифеста 1.2) снимок может сказать, что он проверил в источнике, кроме того,
что сохранил. Без этого «не проверено» нельзя отличить от «удалено». Об этом сообщают стратегии,
которые читают списки папок (`storage.ftp`, `storage.s3.public`, `cloud.nextcloud.public`,
`cloud.yandex_disk.public` и `cloud.gdrive.public`), стратегии для вики (`wiki.*`),
`cms.wordpress.*`, стратегии для Telegram (`telegram.*`), `web.site.http` и `feed.rss`. Две части:

- `data/normalized/checked.jsonl.gz` — по строке на каждый объект, который источник назвал или про
  который ответил, а снимок его не сохранил. В строке `kind`, `native_id`, `state` (`same` —
  не изменился после более раннего снимка `capture`, где лежит его содержимое, `present` — есть, но
  не сохранён, `gone` — источник говорит, что его нет, или сказал это более раннему снимку `capture` со временем
  `since`: так бывает в проекте, который [хранит не все снимки](../reference/project-file.md#keep)),
  `reason` и, если этого не видно из `native_id`, `parent` — папка объекта или страница вложения; см.
  [схему `checked`](../../../schemas/src/maruvan_schemas/json/checked-1.0.schema.json);
- `coverage.checked` в `maruvan.json` — области, просмотренные целиком: список, прочитанный
  до конца (`by: listing`, кроме ветвей в `except`), или промежуток номеров (`by: range`).
  `only` называет, что выбрал проект, например пространства имён вики. `by: part` — область,
  просмотренная не целиком: из-за неё ничего не считается удалённым.
  Пустой список значит, что ни одна область не просмотрена целиком: например, лимит остановил снимок
  раньше, чем были прочитаны все папки. У `cms.wordpress.*` список пуст всегда, потому что списки
  WordPress молча пропускают записи: вместо этого стратегия спрашивает сайт о каждой пропавшей записи,
  и ответы — строки `checked.jsonl.gz`. Если поля нет, спросить удалось не обо всех. Так же `telegram.*`
  спрашивает о каждом пропавшем сообщении: список пуст, если ответы есть на все, иначе в нём область
  `by: part`. `web.site.http` спрашивает о каждой известной странице, до которой не довели ссылки: список
  пуст, если каждая сохранена или имеет строку, иначе поля нет. У `feed.rss` список пуст всегда: лента
  теряет старые записи, поэтому запись, которой в ней нет, не считается удалённой.

```json
"checked": [
  {"kinds": ["file", "folder"], "of": "public/", "by": "listing", "except": ["public/data/2023/"]},
  {"kinds": ["message"], "of": "examplechannel", "by": "range", "from": 4611, "to": 4711},
  {"kinds": ["page"], "by": "listing", "only": {"namespaces": ["0", "14"]}}
]
```

Это наблюдения. Что объект новый, изменился или удалён, в пакете не написано: Maruvan находит это,
сравнивая снимки проекта, и хранит в
[истории проекта](../reference/storage-and-environment.md#история-проекта).

### Инкрементальные снимки

С версии 0.5 снимок может пропустить то, что не изменилось (`maruvan run --incremental`, FR-VER-02). Это
самостоятельный пакет со своими контрольными суммами, и в нём есть:

- `mode: incremental` и `parent_capture_id`, снимок перед ним, в `maruvan.json`; родитель сам может быть
  инкрементальным, а снимки до ближайшего полного — это его *цепочка*;
- новые и изменённые файлы и сущности, а также ответы источника за этот запуск;
- строка `same` в `checked.jsonl.gz` на всё, что не изменилось: `capture` — идентификатор снимка,
  где лежит содержимое, а также `title`, `url`, `size` и даты;
- `unchanged` в `stats` манифеста: сколько таких объектов каждого вида.

```json
{"kind": "file", "native_id": "ftp://ftp.example.org/pub/a.txt", "state": "same", "capture": "cap_01JDX0A1B2C3D4E5F6G7H8J9KM", "title": "a.txt", "size": 5}
```

У сайта есть ответ на каждый адрес, даже если адрес не изменился. Его запись WARC — *revisit*: в ней
заголовки ответа и ссылка на прежнюю запись, а содержимого нет. Профиль записи — `server-not-modified`,
если сайт ответил 304, и `identical-payload-digest`, если он прислал то же самое ещё раз. Где лежит
содержимое, говорит строка `web/indexes/index.cdxj`. Так находятся и картинки со стилями, у которых
строки `same` нет:

```json
{"url": "https://example.org/logo.png", "mime": "warc/revisit", "status": "304", "earlier": {"capture_id": "cap_01JDX0A1B2C3D4E5F6G7H8J9KM", "records": [{"timestamp": "20261201090000", "url": "https://example.org/logo.png", "mime": "image/png", "status": "200", "digest": "sha1:…", "length": "4120", "offset": "81920", "filename": "….warc.gz"}]}}
```

`records` — строки индекса того снимка. Их две, если запись этого адреса там сама лишь повторяет другую;
содержимое — во второй.

Страница вики сохраняется со всеми версиями или не сохраняется совсем, поэтому в `wiki/pages.jsonl`
и `wiki/revisions.jsonl.gz` есть только изменившиеся страницы. Новое вложение неизменившейся страницы всё
равно называет её: в его строке `wiki/files.jsonl` есть `page_capture`, снимок со страницей, а `parent_id`
его сущности — это идентификатор, который страница получила бы в этом снимке. Если вики прислала файл
снова и он оказался прежним, в записи WARC есть заголовки и `payload-stored-in`, снимок с содержимым.

Сайт WordPress каждый раз отдаёт списки целиком, и в `raw/wparc/` они лежат как пришли, вместе
с неизменившимися записями. Сущностей и медиафайлов таких записей в снимке нет. Новый пост называет
неизменившуюся картинку идентификатором, который она получила бы в этом снимке, а её адрес
в `content_html` — это путь в том снимке, где она лежит. В строке `same` файла есть `author`, номер и имя,
если автора теперь зовут иначе, чем в снимке с файлом.

Maruvan читает цепочку вместе: просмотр показывает всё, что было в источнике, и говорит, какие файлы лежат
в более раннем снимке. Если снимка из цепочки здесь нет, его файлы показаны в списках без содержимого,
а остальное работает. Пакеты при этом не меняются: когда снимок вернётся, вернутся и его файлы.

Полному снимку другие не нужны. Если передаёте кому-то инкрементальный снимок, экспортируйте всю цепочку,
а не только последний: остальные снимки называет `maruvan export`. HTML-просмотру и WACZ цепочка не нужна:
недостающее они берут из неё сами.

## Схемы данных

Снимок называет схемы своих данных, поэтому просмотрщик или скрипт может прочитать его,
не угадывая формат по именам папок. Начиная с версии манифеста 1.1
(`maruvan_manifest_version: "1.1"`) у артефакта в `maruvan.json` могут быть ещё два поля:

- `schema` — формат файла, когда MIME-тип его не сообщает:
  - `urn:maruvan:schema:NAME:VERSION` — JSON Schema из пакета
    [`maruvan-schemas`](../../../schemas/README.md);
  - `urn:maruvan:format:NAME:VERSION` — формат, описанный в таблице ниже;
- `extra_schema` — для `normalized/entities.jsonl.gz`: JSON Schema поля `extra` его
  сущностей, по одному определению на вид сущности в `$defs`.

```json
{
  "path": "data/normalized/entities.jsonl.gz",
  "role": "normalized",
  "mime": "application/gzip",
  "schema": "urn:maruvan:schema:entity:1.0",
  "extra_schema": "urn:maruvan:schema:extra:telegram.channel.preview:1.0"
}
```

Схемы `extra` лежат в `maruvan-schemas` как `extra/<strategy id>-1.0.schema.json`. Чтобы
проверить `extra` сущности, сверьте его с `#/$defs/<kind>` этой схемы. В Python
`maruvan_schemas.by_id(schema_id)` загружает схему по её идентификатору. У файлов
стандартных форматов (WARC, CDXJ, файлы структуры WACZ, EML, mbox, скачанные файлы) нет
`schema`: формат понятен из их роли и MIME-типа.

Форматы исходных файлов:

| Формат | Файлы в `data/` | Стратегия | Содержимое |
|---|---|---|---|
| `urn:maruvan:format:telegram-preview-channel:1.0` | `raw/telegram_preview/channel.json` | `telegram.channel.preview` | Канал, каким его показывает страница веб-превью |
| `urn:maruvan:format:telegram-preview-messages:1.0` | `raw/telegram_preview/messages.jsonl` | `telegram.channel.preview` | По строке на сообщение, разобранное со страниц веб-превью |
| `urn:maruvan:format:telegram-mtproto-channel:1.0` | `raw/telegram/channel.json` | `telegram.channel.mtproto` | Чат, каким его отдаёт Telegram: название, описание, счётчики, сохранённое фото |
| `urn:maruvan:format:telegram-mtproto-messages:1.0` | `raw/telegram/messages.jsonl` | `telegram.channel.mtproto` | По строке на сообщение с его медиа и сохранёнными файлами |
| `urn:maruvan:format:telegram-mtproto-comments:1.0` | `raw/telegram/comments.jsonl` | `telegram.channel.mtproto` | По строке на комментарий: `post_id` и поля сообщения |
| `urn:maruvan:format:telegram-mtproto-accounts:1.0` | `raw/telegram/accounts.jsonl` | `telegram.channel.mtproto` | По строке на пользователя, бота или чат, которые писали сообщения |
| `urn:maruvan:format:telegram-desktop-chat:1.0` | `raw/telegram_desktop/result.json` | `import.telegram_desktop` | Чат, каким его выгрузил Telegram Desktop, байт в байт |
| `urn:maruvan:format:telegram-desktop-files:1.0` | `raw/telegram_desktop/files.jsonl` | `import.telegram_desktop` | По строке на файл, который называет сообщение: где он лежит или почему его нет |
| `urn:maruvan:format:telegram-desktop-import:1.0` | `raw/telegram_desktop/import.json` | `import.telegram_desktop` | Файл экспорта, его контрольная сумма (и сумма ZIP, в котором он лежал, `archive`), чат и часовой пояс его времени |
| `urn:maruvan:format:wiki-site:1.0` | `wiki/site.json` | `wiki.*` | Вики: название, версия, язык, ограничения |
| `urn:maruvan:format:wiki-pages:1.0` | `wiki/pages.jsonl` | `wiki.*` | По строке на страницу: её поля в вики и статус |
| `urn:maruvan:format:wiki-revisions:1.0` | `wiki/revisions.jsonl.gz` | `wiki.*` | По строке на сохранённую правку с её исходным текстом |
| `urn:maruvan:format:wiki-files:1.0` | `wiki/files.jsonl` | `wiki.*` | По строке на файл или вложение: данные из списка, статус, путь сохранения |
| `urn:maruvan:format:mediawiki-logs:1.0` | `wiki/logs.jsonl.gz` | `wiki.mediawiki.api` | События журналов вики в том виде, в каком их отдаёт API |
| `urn:maruvan:format:mediawiki-export-xml:1.0` | `wiki/dump.xml.gz` | `wiki.mediawiki.api` | Страницы в XML `Special:Export`; корневой элемент называет свою версию |
| `urn:maruvan:format:gdrive-inventory:1.0` | `raw/gdrive/inventory.jsonl` | `cloud.gdrive.public` | По строке на элемент списка с результатом его скачивания и проверки контрольной суммы |
| `urn:maruvan:format:yandex-disk-inventory:1.0` | `raw/yadisk/inventory.jsonl` | `cloud.yandex_disk.public`, `import.ydiskarc` | То же для Яндекс Диска |
| `urn:maruvan:format:ydiskarc-metadata:1.0` | `raw/ydiskarc/_metadata.json`, `raw/ydiskarc/*/_metadata.json` | `cloud.yandex_disk.public`, `import.ydiskarc` | `_metadata.json` от ydiskarc: ответ API для папки |
| `urn:maruvan:format:browser-pages:1.0` | `raw/browser/pages.jsonl` | `web.page.browser`, `web.site.browser` | По строке на страницу: запрошенный и конечный URL, статус, заголовок, язык, текст с экрана, сохранённые файлы, запись WARC |
| `urn:maruvan:format:browsertrix-pages:1.0` | `raw/browsertrix-crawler/*ages.jsonl` | `web.site.browsertrix` | По строке на страницу, как её записал Browsertrix Crawler, или на адрес, который он пропустил |
| `urn:maruvan:format:feed-pages:1.0` | `raw/feed/pages.jsonl` | `feed.rss` | По строке на страницу ленты: адрес, файл, что с ней не так |
| `urn:maruvan:format:feed-media:1.0` | `raw/feed/media.jsonl` | `feed.rss` | По строке на файл, который назвала лента: что она о нём говорит и что с ним стало |
| `urn:maruvan:format:yt-dlp-videos:1.0` | `raw/yt-dlp/videos.jsonl` | `video.ytdlp` | По строке на ролик: его файлы или почему его нет |
| `urn:maruvan:format:yt-dlp-lists:1.0` | `raw/yt-dlp/lists.jsonl` | `video.ytdlp` | По строке на канал или плейлист: ролики по порядку |
| `urn:maruvan:format:yt-dlp-info:1.0` | `raw/yt-dlp/*.info.json` | `video.ytdlp` | Что yt-dlp сообщил о ролике или списке, без cookies и временных адресов |
| `urn:maruvan:format:warc-files:1.0` | `raw/warc/files.jsonl` | `import.warc` | По строке на файл WARC: файл, из которого он взят (`source`, в WACZ ещё `member`), его размер и контрольная сумма там и число записей каждого типа |
| `urn:maruvan:format:mirror-files:1.0` | `raw/mirror/files.jsonl` | `import.mirror` | По строке на файл зеркала: его путь там (`source`), его адрес и откуда адрес взят |
| `urn:maruvan:format:mirror-import:1.0` | `raw/mirror/mirror.json` | `import.mirror` | Папка зеркала, что её сделало и что не скопировано |
| `urn:maruvan:format:httrack-cache:1.0` | `raw/mirror/new.zip` | `import.mirror` | `hts-cache/new.zip` от HTTrack: страницы, какими их отдал сайт, с их заголовками |
| `urn:maruvan:format:takeout-files:1.0` | `raw/takeout/files.jsonl` | `import.google.takeout` | По строке на файл: его архив (`part`), путь в выгрузке и копия в пакете |
| `urn:maruvan:format:mail-folders:1.0` | `raw/mail/folders.jsonl` | `import.mail` | По строке на почтовую папку: её путь в почте, название и папка в пакете |
| `urn:maruvan:format:mail-messages:1.0` | `raw/mail/messages.jsonl` | `import.mail` | По строке на письмо: где оно было в источнике, его файл EML, флаги Maildir и строка `From` из mbox |
| `urn:maruvan:format:wparc-dump:1.0` | `raw/wparc/*` | `cms.wordpress.api`, `cms.wordpress.hybrid`, `import.wparc` | Собственный вывод `wparc dump`: JSONL на каждый маршрут REST API; версия wparc — в `software` |

Изменение структуры формата или схемы получает новую версию в идентификаторе. Программа,
которая не знает версию, должна показать файл как есть.

### Как показать снимок

Просмотрщик может выбрать способ показа по одному `maruvan.json`, не читая сущности:

1. `project.resource_type` задаёт семейство: `telegram.*` — лента сообщений, `cloud.*`,
   `storage.*` и `ftp` — дерево файлов, `website.wordpress` — записи и страницы,
   `website.<wiki>` — страницы вики, `website` и `web.page` — воспроизведение веб-копии
   из `data/web/`.
2. `stats.entities` (число сущностей по видам) уточняет выбор или заменяет неизвестный тип
   ресурса: `message` вместе с `channel` — лента, `file` вместе с `folder` — дерево файлов.
3. Если нет ни того, ни другого, для любого снимка подходит общий список сущностей по
   `kind`, как в [статическом HTML-просмотре](../guides/export.md#статический-html-просмотр).

`strategy.id` и `strategy.version` важны только для подробностей одной стратегии:
`extra_schema` её сущностей и форматов её исходных файлов. Две стратегии одного типа
ресурса, например `telegram.channel.preview` и `telegram.channel.mtproto`, показывает один
и тот же просмотрщик. `maruvan describe --json` перечисляет те же сведения для каждой
установленной стратегии в `produces` (см.
[машинный интерфейс](../reference/machine-interface.md)).

## Файлы WARC

Запросы и ответы HTTP записываются в файлы
[WARC 1.1](https://iipc.github.io/warc-specifications/specifications/warc-format/warc-1.1/),
каждая запись сжата gzip отдельно.

- **Имена файлов** следуют рекомендации IIPC `prefix-timestamp-serial-suffix.warc.gz`,
  например `maruvan-20261203073108-00000-cap_01m8xd0vm8eya7fjsx008wz8q4.warc.gz`.
  Идентификатор снимка стоит на месте имени хоста, поэтому имя файла не говорит, кто
  сделал архив.
- **Ротация**: новый файл начинается после 1 ГиБ.
- **`warcinfo`** открывает каждый файл: программы, формат, идентификатор снимка
  (`isPartOf`), название проекта, `operator`, если он задан, политика `robots.txt`,
  User-Agent, стратегия и её параметры в JSON (`maruvan-strategy-options`, секреты в URL
  замаскированы), дополнительные заголовки запросов и подмены адресов хостов, список
  маскированных заголовков и параметров URL.
- **Запросы** отправляются с `Accept-Encoding: identity`, поэтому размеры и дайджесты
  описывают сам файл. Заголовки `Transfer-Encoding` удаляются, а тела хранятся без
  chunked-кодирования.
- **Дедупликация**: `web.site.http` пишет запись `revisit` вместо тела, если такое же тело
  уже сохранено в этом снимке. Файлы, которые уже есть в прошлом снимке,
  [делят с ним место на диске](../reference/storage-and-environment.md#файлы-общие-для-снимков)
  (с версии 0.5); в каждом пакете по-прежнему лежат все его файлы.
- **Большие файлы**: стратегии с параметром `payload_policy` могут хранить большое тело
  только в `files/` и писать запись WARC `metadata`, которая на него указывает.
  По умолчанию (`auto`) до 100 МБ хранится и то и другое, а выше — только файл. С версии 0.5
  только файл хранится и тогда, когда он уже есть в прошлом снимке проекта.
- **После прерывания** в файлы WARC никогда не дописывают. Продолженный снимок сначала
  обрезает незаконченную последнюю запись, которую оставил убитый процесс (`repair_warc`),
  а потом продолжает в новом файле со следующим порядковым номером.

Когда файл WARC закрыт, Maruvan выдаёт событие `log` с `data.warc_segment`: путь, размер
и sha256 файла. По нему скрипт может копировать готовые сегменты в другое место; см.
[события](../reference/machine-interface.md#события).

## Как пишется снимок

1. Запуск создаёт `<capture folder>.partial` с `maruvan-resume.json` (стратегия,
   параметры, время начала) и рабочей папкой `.tmp/`.
2. Стратегия пишет содержимое в `data/` и хранит своё состояние, например очередь обхода,
   в `.tmp/`.
3. В конце запуск записывает сущности, отмечает в `maruvan-resume.json`, что всё сохранено,
   считает контрольные суммы, пишет служебные файлы и одним атомарным шагом переименовывает
   папку из `.partial` в окончательное имя.
4. После этого он удаляет `.tmp/` и `maruvan-resume.json`. Если запуск убит прямо перед этим,
   их удалит следующий запуск проекта; пакет полон и вместе с ними.

Контрольные суммы большого снимка считаются минуты. Запуск, убитый в это время, ничего
не теряет: та же команда посчитает их снова и ничего не запросит у источника, в том числе
для стратегии, которая не умеет продолжать.

Папка без `.partial` — всегда законченный пакет. Если запуск стратегии, которая умеет
продолжать, прерван или заблокирован источником (код выхода 7), папка `.partial`
остаётся, и следующий запуск её продолжает. Другие стратегии выбрасывают прерванный
снимок. Если папку `.partial` нельзя продолжить (другой адрес, другая стратегия или другие параметры,
кроме объявленных стратегией изменяемыми) или запуск идёт с `--fresh`, Maruvan
переименовывает папку в `.abandoned` и начинает новый снимок. Если другие только
`credentials`, запуск останавливается, а папка остаётся. Подробности — в руководстве
[Прерванные и большие снимки](../guides/large-captures.md).

## Полные и частичные снимки

Снимок получает статус `partial`, если стратегия остановилась, не сохранив всё, например
потому что достигнуто ограничение вроде `max_pages` или `max_duration`. Частичный снимок
всё равно завершается как корректный пакет. В `bag-info.txt` стоит
`Maruvan-Status: partial`, `maruvan.json` объясняет причину в `coverage`, а `maruvan run`
завершается с кодом 3 (`partial`). См. [коды выхода](../reference/machine-interface.md#коды-выхода).

## Законченный пакет не меняется

Maruvan никогда не пишет в законченный снимок. С версии 0.2 он ещё и снимает
с файлов пакета право записи, когда снимок закончен или импортирован, чтобы редактор или
скрипт не изменил их случайно. Папки остаются доступными для записи: пакет должен
переноситься в корзину и вместе с переименованным проектом. Это защита от случайности, а не
от того, кто хочет изменить файл: об изменении скажут контрольные суммы. В файловых системах
без такого атрибута (exFAT, некоторые сетевые диски) файлы остаются как есть, как и у снимков,
сделанных прежними версиями.

Чтобы удалить снимок, используйте
[`maruvan captures delete`](../reference/cli.md#maruvan-captures-delete). Чтобы записать
что-то о снимке, проекте или сущности, используйте
[`maruvan annotations add`](../reference/cli.md#maruvan-annotations-add): аннотации хранятся
в каталоге хранилища и выгружаются в отдельный файл.

## Проверка пакета

`maruvan verify` заново считает sha256 каждого файла и сравнивает его с манифестами.
Команда также проверяет `Payload-Oxum` и сообщает о файлах в `data/`, которых нет ни
в одном манифесте:

```bash
maruvan verify example-org
```

С именем проекта команда проверяет все его законченные снимки, с `--all` — все снимки
в хранилище, а с путём — любой пакет BagIt. Код выхода 5 значит, что файла нет, он изменён,
не читается или не указан в манифесте; см.
[справку по командной строке](../reference/cli.md#maruvan-verify). Maruvan умеет и сам
[проверять каждый снимок раз в месяц](../guides/automation-and-agents.md#проверка-снимков-раз-в-месяц).

Снимок можно проверить и любым другим инструментом для BagIt. С
[bagit-python](https://github.com/LibraryOfCongress/bagit-python):

```bash
bagit.py --validate path/to/capture
```

Пути в манифестах следуют RFC 8493: `%`, CR и LF в имени файла записываются как `%25`,
`%0D` и `%0A`. bagit-python 1.8 не декодирует `%25`, поэтому считает отсутствующим файл,
в имени которого есть `%`; `maruvan verify` читает обе формы.

Инструменты для BagIt по-разному понимают, где кончается строка, и некоторые отрезают в конце
пробелы. Поэтому в пакете нет файлов, в имени которых есть разделитель строк Unicode (U+0085,
U+2028, U+2029) или любой пробел в конце: разделитель в пакете заменён на `_`, а пробелы
отброшены. В поле `title` сущности они остаются. В снимках Maruvan 0.4 и более ранних такие
имена могут быть; `maruvan verify` их читает, а bagit-python считает эти файлы отсутствующими.

Выгруженный файл WACZ можно проверить через [py-wacz](https://github.com/webrecorder/py-wacz):

```bash
wacz validate -f capture.wacz
```

Оба инструмента входят в зависимости разработки этого репозитория, поэтому в рабочей
копии работают `uv run bagit.py` и `uv run wacz`.

Обоснование и подробности: [техническое задание, раздел 9](../../02-technical-specification.md).

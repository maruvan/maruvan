# Сайты и веб-страницы

Это перевод английской страницы [Websites and web pages](../../guides/websites.md), она —
источник. Ссылки на другие страницы документации ведут на их переводы.

Веб сохраняют две стратегии, а третья сохраняет данные сайтов WordPress:

- `web.site.http` обходит сайт по HTTP, без JavaScript. Она идёт по ссылкам и сохраняет
  страницы с их стилями, скриптами, картинками и шрифтами. Она быстро работает, вежлива
  к источнику и подходит для большинства сайтов.
- `web.page.browser` записывает страницы в настоящем браузере (установленном Chrome, Edge
  или Chromium). Она сохраняет то, что строит JavaScript, содержимое с ленивой загрузкой
  и медиа, делает скриншот всей страницы и умеет входить на сайт через браузерный профиль.
  Она сохраняет только те страницы, которые вы перечислили, и не идёт по ссылкам.
- `cms.wordpress.api` сохраняет записи, страницы, комментарии и медиафайлы сайта WordPress
  через его REST API — как данные, а не как страницы.

Первые две пишут файлы WARC в структуре WACZ, поэтому снимок открывается в любом
проигрывателе веб-архивов и выгружается в WACZ без переупаковки.

## Что выбрать

| Ситуация | Стратегия |
|---|---|
| Сайт, раздел или блог; страницы — обычный HTML | `web.site.http` |
| Большой сайт: тысячи страниц, продолжение после остановки | `web.site.http` |
| Содержимое появляется только после работы скриптов или при прокрутке | `web.page.browser` |
| Нужен скриншот или PDF страницы | `web.page.browser` |
| Страница открывается только после вашего входа | `web.page.browser` с [браузерным профилем](logins-and-certificates.md) |
| Записи, страницы и комментарии сайта WordPress как данные | `cms.wordpress.api` |

Для ссылки на сайт распознавание предлагает `web.site.http`. Для ссылки на одну страницу
подходят обе; если установлен Playwright, рекомендуется `web.page.browser`.

Для сайта WordPress распознавание предлагает `web.site.http` и `cms.wordpress.api`, см.
[сайт WordPress как данные](#сайт-wordpress-как-данные-cmswordpressapi). У вики свои
стратегии, см. [вики](wikis.md).

## Обход сайта: `web.site.http`

### Короткий пример

```bash
maruvan detect https://example.org/
```

```bash
maruvan project new https://example.org/ -o project.yaml
```

```bash
maruvan run project.yaml --dry-run
```

```bash
maruvan run project.yaml
```

`--dry-run` не скачивает ни одной страницы. Он читает `robots.txt` и карты сайта и выводит
план в JSON: правила обхода после раскрытия (охват, хосты, наборы игнорируемых шаблонов,
ограничения) и предупреждения, например о долгом `Crawl-delay`.

### Файл проекта

```yaml
maruvan: "1.0"
kind: project
name: example-news
title: Example News
description: The news section of example.org, with images.
target:
  url: https://example.org/news/
  type: website
  scope: site
strategy:
  id: web.site.http
  options:
    scope: prefix          # only URLs under https://example.org/news/
    max_pages: 5000
    max_bytes: 10GB
    exclude:
      - "\\?print=1$"
    skip_types: [video, disk_image]
network:
  robots_policy: pages
  per_host_rps: 1
```

Все параметры и их значения по умолчанию — в
[справке по стратегиям](../reference/strategies.md#websitehttp).

### Охват

`scope` решает, какие URL входят в обход. Его задают начальный URL, дополнительные `seeds`
и адреса, на которые они перенаправляют.

| `scope` | Что обходится |
|---|---|
| `page` | Только начальные URL и их сопутствующие файлы |
| `prefix` | URL на том же хосте, путь которых начинается с начальной папки |
| `host` | Весь хост начального URL |
| `domain` | Домен со всеми поддоменами (`www.` отбрасывается) |
| `auto` (по умолчанию) | `page`, если охват цели — `page`, иначе `host` |

Сузьте охват параметрами `include` и `exclude`: это регулярные выражения Python, которые
ищутся в URL. `max_depth` ограничивает глубину ссылок от начальных URL (`0` — без
ограничения).

Дополнительные начальные URL:

- `seeds`: список дополнительных начальных URL.
- `seeds_file`: файл рядом с `project.yaml`, по одному URL в строке, `#` начинает
  комментарий.
- Числовые диапазоны в начальных URL: `https://example.org/page/{1..50}` раскрывается
  в 50 URL; `{001..100}` сохраняет нули. Всех начальных URL вместе не может быть больше
  `max_pages`.

`use_sitemaps` (включён по умолчанию) добавляет URL из `sitemap.xml` и из карт сайта,
перечисленных в `robots.txt`.

`external_links: depth1` сохраняет ещё и страницы других сайтов, на которые ссылаются
обойдённые страницы, на один переход. Сопутствующие файлы с других хостов (картинки с CDN,
шрифты) сохраняются по умолчанию (`external_requisites: true`); `requisites_depth`
ограничивает число переходов от страницы к её сопутствующим файлам, например к импортам CSS
и фреймам.

### robots.txt и вежливость к источнику

`network.robots_policy` действует для всех веб-стратегий
([ADR-0006](../../adr/0006-robots-policy.md)):

| Значение | Смысл |
|---|---|
| `pages` (по умолчанию) | Страницы подчиняются `robots.txt`; сопутствующие файлы разрешённых страниц (картинки, CSS, скрипты) скачиваются всегда |
| `all` | Страницы и сопутствующие файлы подчиняются `robots.txt` |
| `ignore` | `robots.txt` не применяется |

При `pages` и `all` соблюдается `Crawl-delay`, но не дольше 30 секунд. Если `robots.txt`
запрещает начальный URL, запуск останавливается с кодом выхода 2 и ничего не сохраняет;
чтобы сохранить такой URL, задайте `save_disallowed_seeds: true` (или
`network.robots_policy: ignore`).

Запросы к одному хосту ограничены: по умолчанию 2 запроса в секунду и 2 соединения
(`network.per_host_rps`, `network.per_host_connections`). При ответах со статусами из
`retry_statuses` (по умолчанию 429, 500, 502, 503, 504) запрос повторяется позже в ходе
обхода — после `Retry-After` (до 10 минут) или после растущей паузы. `network.jitter`
добавляет к интервалу между запросами случайную долю. Подробнее — в разделе
о [безопасности и этике](../concepts/safety-and-ethics.md).

Если хост отвечал, а потом перестал (таймауты, отказы или обрывы соединения на двух разных
URL подряд), обход не бросает его сразу: его URL ждут с паузами, которые растут от
30 секунд до 5 минут, и не теряют своих повторов. Когда хост снова отвечает, обход идёт
дальше. Хост, который молчит в течение `max_host_outage` (по умолчанию `15m`), обход
бросает. Хост, который не ответил ни разу, обход бросает после двух неудач.

### Ловушки и шум

Обход может попасть в бесконечный календарь, в фасетный поиск или в идентификатор сессии
в каждой ссылке. Maruvan защищается от этого:

- URL длиннее 2048 символов, пути глубже 20 сегментов и URL с сегментом, повторённым три
  раза подряд, пропускаются как ловушки.
- `max_query_variants` (по умолчанию 100) ограничивает число строк запроса у одного пути.
- `ignore_sets` — именованные списки шаблонов URL, которые никогда не скачиваются.
  По умолчанию — `[global, nosortedindex]`. Встроенные наборы, взятые из grab-site:
  `coppermine`, `facebook`, `forums`, `global`, `imdb`, `mediawiki`, `meetupeverywhere`,
  `nogravatar`, `noonion`, `nosortedindex`, `pinterest`, `reddit`, `singletumblr`,
  `twitter`, `youtube`. Элемент, который оканчивается на `.yaml`, — это ваш собственный
  набор в файле рядом с `project.yaml`. `[]` отключает наборы.
- `strip_session_ids` убирает идентификаторы вроде `;jsessionid=`; `strip_params` убирает
  параметры запроса по шаблону имени (по умолчанию: `utm_*`, `fbclid`, `gclid`, `yclid`,
  `_openstat`).
- `dupe_detection` не идёт по ссылкам страницы, содержимое которой повторяет более раннюю
  страницу. Листинги каталогов никогда не считаются копиями.

Чтобы увидеть, что делает идущий или прерванный обход, посмотрите на его очередь:

```bash
maruvan captures queue example-news --group-by prefix
```

См. [прерванные и большие снимки](large-captures.md#просмотр-очереди-обхода).

### Параметры содержимого

- `remote_encoding`: кодировка HTML-страниц. `auto` следует стандарту HTML: метка порядка
  байтов, заголовок `Content-Type`, `<meta>`, догадка. Для старых сайтов, которые
  объявляют кодировку неверно, задайте её имя, например `windows-1251`.
- `skip_types` и `accept_types`: категории (`video`, `audio`, `archive`, `disk_image`,
  `executable`, `document`, `image`, `stylesheet`, `font`, `script`), MIME-типы вроде
  `image/*` или расширения вроде `.iso`. С `accept_types` кроме HTML-страниц сохраняются
  только эти типы. До запроса решает расширение; URL без расширения оценивается по тегу,
  который на него ссылается (`<img>` — картинка, `<script src>` — скрипт), затем по
  `Content-Type`. Ответ, отправленный как `application/octet-stream`, оценивается по
  расширению. `document` включает PDF, офисные файлы и файлы OpenDocument, RTF, обычный
  текст, CSV, JSON, XML, EPUB, FB2 и DjVu.
- `max_file_bytes` (по умолчанию 500 МБ): более крупное тело обрезается и помечается
  в WARC как обрезанное.
- `stream_limit` (по умолчанию `60s`): бесконечные аудио- и видеопотоки обрезаются через
  это время.
- `js_link_extraction` (включён по умолчанию) берёт из JavaScript строки, похожие на URL,
  если они попадают в охват.
- `escaped_fragment`: для старых сайтов на AJAX скачивает URL с `#!` как
  `?_escaped_fragment_=`.
- `max_retries` (по умолчанию 2) и `retry_statuses`: таймауты, сетевые ошибки
  и перечисленные статусы повторяются позже в ходе обхода.
- `max_host_outage` (по умолчанию `15m`): сколько может молчать хост, который раньше
  отвечал, прежде чем обход его бросит; его URL тем временем ждут.
- `concurrency` (по умолчанию 4): число параллельных обработчиков; ограничения на хост всё
  равно действуют.
- `hooks`: хуки обхода из плагинов, по имени точки входа. Хук может только замедлить обход,
  но никогда не ускорить.

Одинаковые тела внутри одного снимка хранятся один раз: следующие копии становятся
записями WARC `revisit`.

### Сначала содержимое: цель и приоритет

По умолчанию обход сохраняет сопутствующие файлы страницы (стили, скрипты, картинки,
шрифты, фреймы), прежде чем перейти к следующим страницам, поэтому каждая сохранённая
страница воспроизводится такой, какой выглядела. Если текст и документы важнее вида,
а ограничение или исчезающий сайт могут остановить обход раньше времени, укажите в `goal`,
для чего нужен снимок:

| `goal` | Порядок очереди | Что сохраняется |
|---|---|---|
| `replay` (по умолчанию) | `replay` | Весь сайт; каждая сохранённая страница воспроизводится |
| `content` | `content` | Весь сайт, но сначала страницы и документы: обход, остановленный ограничением, сохраняет больше содержимого |
| `text` | `content` | HTML-страницы, фреймы и документы (`accept_types: [document]`); без стилей, скриптов, картинок и медиа |
| `pages` | `content` | Только HTML-страницы и фреймы (`accept_types: [text/html]`) |

```yaml
strategy:
  id: web.site.http
  options:
    goal: text
    max_pages: 20000
```

`priority` задаёт порядок очереди сам по себе и перекрывает цель:

- `replay`: сопутствующие файлы страницы раньше следующих страниц;
- `content`: `page`, `frame`, `document`, `archive`, `image`, `audio`, `video`,
  `stylesheet`, `font`, `script`, затем всё остальное;
- список классов URL, например `[document, page]`; классы не из списка идут последними.

Класс URL определяется до запроса: по расширению (`report.pdf` — это `document`), иначе по
тегу, который на него ссылается (`<img>` — `image`, `<iframe>` — `frame`,
`<link rel=stylesheet>` — `stylesheet`), иначе `page` для ссылки и `other` для
сопутствующего файла. Непустой `accept_types` тоже перекрывает цель.

Порядок важен, только когда обход останавливается раньше времени: обход, который дошёл до
конца, сохраняет те же URL в любом порядке. Цена `content` в том, что частичный снимок
воспроизводится хуже: у последних страниц ещё нет стилей. `maruvan run --dry-run`
показывает раскрытые `goal`, `priority` и `accept_types` в `rules`; манифест записывает
`goal` и `priority` в `coverage`, если они отличаются от `replay`. Продолженный снимок идёт
по своей очереди в порядке текущего `priority`.

### Что получается

```
data/
├── web/
│   ├── archive/maruvan-<time>-00000-<capture id>.warc.gz
│   ├── indexes/index.cdxj
│   ├── pages/pages.jsonl
│   ├── logs/crawl.log.tsv     fetched and failed URLs
│   ├── logs/skipped.tsv       URLs not saved and why
│   ├── datapackage.json
│   └── datapackage-digest.json
└── normalized/entities.jsonl.gz
```

См. [пакет снимка](../concepts/capture-package.md) и [экспорт](export.md).

### Ограничения

- Без JavaScript: содержимое, которое строят скрипты, не сохраняется. Для таких страниц
  возьмите `web.page.browser`.
- Без входа. Из учётных данных `web.site.http` принимает только
  [клиентские сертификаты](logins-and-certificates.md#клиентские-сертификаты).
- По умолчанию обход останавливается на 10 000 страниц, 5 ГБ или 12 часах (`max_pages`,
  `max_bytes`, `max_duration`). Обход, остановленный ограничением, завершается как
  `partial`, код выхода 3.
- Если сайт недоступен (соединение отклонено, ошибка DNS, сертификат без доверия), запуск
  завершается с кодом выхода 8 и ничего не сохраняется. Для сертификата частного
  удостоверяющего центра задайте `network.ca_bundle`. Для просроченного, самоподписанного
  или иначе сломанного сертификата см.
  [Сайты со сломанным сертификатом](#сайты-со-сломанным-сертификатом).
- Если сайт посреди обхода перестаёт отвечать дольше, чем на `max_host_outage`, запуск
  завершается с кодом выхода 1 и советом «run the same command later». Снимок `.partial`
  сохраняет свою очередь: когда сайт вернётся, запустите ту же команду, и обход продолжится
  в том же снимке с оставшимися URL. Запуск, который не сохранил ни одной новой страницы,
  потому что сайт всё ещё молчит, завершает снимок как `partial` (код выхода 3),
  а `coverage.unreachable_hosts` называет хост.

### Сайты со сломанным сертификатом

Старые сайты, которые никто не поддерживает, часто продолжают отдавать страницы после того,
как их сертификат истёк. Распознавание проверяет сертификат и останавливается с
`tls_error`, называя причину:

```text
https://old.example.org/  [tls_error]
  the TLS connection failed: the certificate is not trusted or the handshake broke; ...
  the certificate: certificate has expired; to save the site anyway, detect it again with --no-tls-verify: ...
```

Чтобы всё же сохранить сайт, создайте проект с `--no-tls-verify`:

```bash
maruvan project new old.example.org --no-tls-verify -o old-site/project.yaml
```

Проект получает `network.tls_verify: false` с комментарием, где названы проблема и дата.
Проверка проекта и каждый запуск предупреждают об этом, а манифест записывает
`tls_verify: false`: без проверки сертификата снимок не может доказать, что он получен
с настоящего сайта. Со списком ссылок (`--from-file`) настройку получают только сайты, чей
сертификат не проходит проверку. Чтобы отключить проверку в существующем проекте, добавьте
настройку вручную:

```yaml
network:
  tls_verify: false
```

### Сайты, которые блокируют вашу сеть

Некоторые сайты отказывают запросам из некоторых сетей или стран: распознавание
сообщает `blocked` или `unreachable`. Распознайте сайт через прокси, которому вы
доверяете, и так же создайте проект: проект хранит прокси в `network.proxy`, и снимок
тоже идёт через него.

```bash
maruvan detect example.org --proxy socks5://127.0.0.1:1080
maruvan project new example.org --proxy socks5://127.0.0.1:1080 -o example/project.yaml
```

URL прокси с паролем в проект не попадает: проект получает `proxy: ${MARUVAN_PROXY}`,
а вы задаёте `MARUVAN_PROXY` перед запуском. См.
[Через прокси](../reference/cli.md#через-прокси).

## Запись страниц в браузере: `web.page.browser`

### Подготовка

Стратегии нужны необязательное дополнение `browser` (Playwright) и браузер. Она берёт
установленный Chrome, затем Edge, затем Chromium для Playwright и никогда сама не скачивает
браузер. Без них стратегия остаётся в списке и говорит, что установить. См.
[установку](../getting-started/installation.md).

### Файл проекта

```yaml
maruvan: "1.0"
kind: project
name: example-dashboard
title: Example dashboard
description: The public dashboard of example.org, rendered by JavaScript.
target:
  url: https://example.org/dashboard
  type: web.page
  scope: page
strategy:
  id: web.page.browser
  options:
    urls:
      - https://example.org/dashboard/regions
    viewport: 1920x1080
    pdf: true
    expand_selectors: ["button.show-more"]
```

Все параметры — в [справке по стратегиям](../reference/strategies.md#webpagebrowser).

### Важные параметры

- `urls`: другие страницы того же снимка помимо целевого URL.
- `wait_timeout` (по умолчанию 30 с): сколько ждать загрузки и затишья в сети.
- `autoscroll` и `scroll_timeout`: прокручивать вниз, пока страница не перестанет расти.
- `expand_selectors`: CSS-селекторы кнопок «показать ещё»; на них нажимают, пока не
  перестанет появляться новое.
- `play_media` (включён по умолчанию): запускает видео и аудио, чтобы их файлы сохранились
  целиком.
- `viewport`: `desktop` (1366x768), `mobile` или `WIDTHxHEIGHT`.
- `screenshot` (включён по умолчанию): PNG всей страницы и миниатюра WebP.
- `pdf`: PDF каждой страницы; работает только в браузере без окна (headless).
- `dom_snapshot`: отрисованный DOM одним HTML-файлом, без скриптов.
- `headful`: показывает окно браузера.
- `browser`: `auto`, `chrome`, `msedge` или `chromium`.
- `profile`: браузерный профиль со входом, `browser_profile:NAME`. Проект должен также
  перечислить его в `credentials`. См. [вход на сайты](logins-and-certificates.md#браузерные-профили).

Каждый ответ, который получает браузер, пишется в WARC по мере поступления. Тела приходят
уже раскодированными, поэтому `Content-Encoding` убирается из записанных заголовков.
Частичные диапазоны медиа и очень большие тела скачиваются заново по HTTP и обрезаются по
`max_file_bytes` ([ADR-0017](../../adr/0017-browser-recording.md)). `robots.txt`
и ограничение скорости на хост действуют так же, как для `web.site.http`.

### Что получается

```
data/
├── web/                         WARC with the WACZ layout, as above
├── screenshots/<n>.png          full-page screenshot
├── screenshots/<n>.thumb.webp   thumbnail
├── files/<n>.pdf                with pdf: true
├── files/<n>.html               with dom_snapshot: true
└── normalized/entities.jsonl.gz
```

### Ограничения

- Стратегия сохраняет только перечисленные страницы и не идёт по ссылкам. Чтобы сохранить
  весь сайт, обойдите его с `web.site.http`, а ключевые страницы запишите в браузере
  вторым проектом.
- Продолжить её нельзя: прерванный снимок начинается заново.
- Обход целых сайтов в браузере и интеграция с Browsertrix Crawler —
  **Planned (0.2)**.

## Сайт WordPress как данные: `cms.wordpress.api`

`cms.wordpress.api` сохраняет содержимое сайта WordPress через его REST API: записи,
страницы, комментарии, медиафайлы, авторов, рубрики и метки. Вы получаете данные без
дублей из архивов по датам и меткам, но не вид страниц. Ради вида обойдите тот же сайт
с `web.site.http`; чтобы получить и то и другое, сделайте два проекта.

Распознавание помечает сайты WordPress как `website.wordpress`. Если REST API отвечает,
у кандидата есть число записей, страниц и медиафайлов, и подходят обе стратегии.

```yaml
maruvan: "1.0"
kind: project
name: example-blog-api
title: "Example blog: WordPress data"
description: Posts, pages, comments and images of the blog through the WordPress REST API.
target:
  url: https://blog.example.org/
  type: website.wordpress
  scope: site
strategy:
  id: cms.wordpress.api
  options:
    media_types: ["image/*"]
```

Стратегия запускает внешний инструмент **wparc** (MIT). Установите его и проверьте, что
Maruvan его находит:

```bash
uv tool install wparc==1.0.8
```

```bash
maruvan tools status wparc
```

Без wparc стратегия помечена как недоступная, и `maruvan run` завершается с кодом 4.

Важные параметры:

- `download_media` (включён по умолчанию): скачивать медиафайлы, которые перечисляет API.
- `media_types`: MIME-типы медиафайлов, которые нужно оставить, в виде шаблонов glob вроде
  `image/*`. Пустой список — скачивать всё.
- `page_size`, `timeout`, `retry_count`: как wparc читает API.
- `workers`: сколько маршрутов API читается параллельно (wparc 1.0.9 и новее); никогда не
  больше `network.per_host_connections`.
- `app_password`: пароль приложения WordPress для данных, закрытых от анонимных
  читателей; см. [вход на сайты](logins-and-certificates.md#пароли-приложений-wordpress).

Что получается:

```
data/
├── raw/wparc/<host>/data/…      JSONL of every public route, as wparc writes it
├── files/…                      media files in the structure of their URL paths
└── normalized/entities.jsonl.gz posts, pages, comments, media, authors and terms;
                                 the HTML of posts is sanitized for the HTML view
```

Ограничения:

- WordPress должен стоять в корне сайта на стандартном порту. Блог в подпапке не подходит;
  сохраните его с `web.site.http`.
- wparc 1.0.8 не умеет замедляться до `network.per_host_rps`; пробный запуск предупреждает
  об этом. Более новые версии wparc получают ограничение скорости.
- Маршруты, которые отвечают 401 или 403, не публичные и пропускаются. Другие неудачные
  маршруты и несохранённые медиафайлы делают снимок частичным (код выхода 3).
- `robots.txt` не применяется к API ([ADR-0006](../../adr/0006-robots-policy.md)).

Параметры: [справка](../reference/strategies.md#cmswordpressapi).

## См. также

- [Вход на сайты и клиентские сертификаты](logins-and-certificates.md)
- [Прерванные и большие снимки](large-captures.md)
- [Экспорт](export.md)
- [Project file: `network`](../reference/project-file.md#network)
- [Каталог стратегий, разделы 1.1–1.3](../../03-strategies.md)
- [ADR-0005: обход в браузере](../../adr/0005-browser-crawling.md),
  [ADR-0017: запись в браузере](../../adr/0017-browser-recording.md)

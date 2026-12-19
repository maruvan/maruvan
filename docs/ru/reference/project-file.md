# Файл проекта

Это перевод английской страницы [Project file](../../reference/project-file.md), она —
источник. Ссылки на другие страницы документации ведут на их переводы.

Файл проекта, обычно с именем `project.yaml`, описывает одну выгрузку: что сохранять, какой
стратегией и с какими параметрами, и как добраться до источника. `maruvan run` принимает
его на вход, и каждый снимок хранит его копию.

Формат задан схемой JSON Schema `project`
(`schemas/src/maruvan_schemas/json/project-1.0.schema.json`, см.
[Машинный интерфейс](machine-interface.md#схемы-json)). Решения записаны в
[ADR-0011](../../adr/0011-project-format.md) и [ADR-0020](../../adr/0020-local-import-target.md).

## Пример

```yaml
maruvan: "1.0"
kind: project
name: example-blog
title: "Example blog: full archive"
description: |
  Posts, pages and media of the example.org blog.
tags: [blogs]
language: en
collection: blogs
operator: "Example archiving team"
rights: "For research purposes"

target:
  url: https://example.org/
  type: website
  scope: site

strategy:
  id: web.site.http
  options:
    max_pages: 5000
    skip_types: [video]

network:
  robots_policy: pages
  per_host_rps: 1
  proxy: ${MARUVAN_PROXY:-}
  headers:
    Accept-Language: en

credentials: []

x-campaign: blogs-2026
```

## Синтаксис

- YAML 1.2, безопасное подмножество: без якорей, псевдонимов и собственных тегов, без
  повторяющихся ключей. JSON тоже принимается.
- Неизвестные поля — ошибка, кроме полей, которые начинаются с `x-` (для ваших заметок
  и инструментов). Поля `x-` разрешены на верхнем уровне и внутри `target`.
- Ошибки и предупреждения называют строку и поле:
  `maruvan project validate project.yaml`.
- **Никаких секретов.** Поля с именами вроде `password`, `secret`, `token` или
  `client_secret` отклоняются, как и URL с паролем внутри. На учётные данные ссылаются по
  имени в [`credentials`](#credentials).

### Переменные окружения

Строковые значения могут содержать `${VAR}` или `${VAR:-default}`; Maruvan подставляет их
из окружения во время запуска. `$$` означает сам символ `$`. Подстановка не действует для
`kind`, `id` и `name`. Снимок хранит файл в том виде, в каком он написан: со ссылками,
а не со значениями.

### Размеры и длительности

Размеры записываются числом с единицей: `500MB`, `20GB` (`B`, `KB`, `MB`, `GB`, `TB`).
Длительности — числом с суффиксом: `30s`, `90m`, `12h`, `7d`, `2w`. Параметры стратегий
принимают для размеров и просто число байтов.

## Поля верхнего уровня

| Поле | Обязательно | Значение |
|---|---|---|
| `maruvan` | да | Версия формата: `"1.0"` или `"1.1"`, когда используется `target.path`. Младшая версия новее той, что читает установленный Maruvan, даёт предупреждение |
| `kind` | да | Всегда `project` |
| `id` | нет | Постоянный идентификатор `prj_…`, назначается при регистрации. Файлы, которые хранятся вне хранилища, могут его не содержать |
| `name` | да | Машинное имя: строчные латинские буквы, цифры и дефисы, до 100 символов. Уникально внутри коллекции; по нему называется папка проекта в хранилище |
| `title` | да | Заголовок для человека; попадает в описание пакета |
| `description` | да | Что сохраняется и зачем |
| `tags` | нет | Список строк |
| `language` | нет | Языковой тег BCP 47 ресурса, например `en` или `ru` |
| `collection` | нет | Имя коллекции (те же правила, что для `name`); `default`, если не задано |
| `operator` | нет | Кто ведёт эту выгрузку. Не пишите сюда личные контакты, если это не задумано |
| `rights` | нет | Условия использования архивных материалов |
| `notes` | нет | Свободный текст |
| [`target`](#target) | да | Что сохранять |
| [`strategy`](#strategy) | нет | Как сохранять; если не задано, стратегию выбирает распознавание |
| [`network`](#network) | нет | Сетевые настройки |
| [`credentials`](#credentials) | нет | Ссылки на учётные данные |
| [`limits`, `schedule`, `export`, `llm`](#limits-schedule-export-llm) | нет | Зарезервированы для будущих релизов |

## target

Что сохранять: ссылка или, для стратегий импорта, локальный файл или папка.

| Поле | Значение |
|---|---|
| `url` | Ссылка на ресурс: `http`, `https` или `ftp` |
| `path` | Локальный файл или папка для стратегий импорта (формат `1.1`). Относительный путь отсчитывается от папки файла проекта, поэтому папку можно перенести на другую машину; `~` — домашняя папка |
| `type` | Тип ресурса из распознавания, например `website`, `website.mediawiki` или `telegram.channel`. Если не задан, распознавание выполняется при старте |
| `scope` | `page`, `site`, `post`, `channel`, `account`, `folder`, `file`, `playlist`, `repository`, `collection` или `list` |

Нужен либо `url`, либо `path`. Проект с `path` должен называть свою стратегию: локальные
файлы не распознаются.

```yaml
maruvan: "1.1"
kind: project
name: mail-2020
title: Mail archive 2020
description: Exported mailbox.
target:
  path: ./export/mailbox.mbox
strategy:
  id: import.mail
```

## strategy

| Поле | Значение |
|---|---|
| `id` | Идентификатор стратегии, например `web.site.http`. `maruvan describe` перечисляет установленные |
| `version` | Допустимые версии стратегии в виде спецификатора PEP 440, например `>=0.1,<0.2`. Записывается; текущая версия его пока не проверяет |
| `options` | Параметры стратегии; проверяются по схеме параметров стратегии |

Если нет `strategy` или `strategy.id`, `maruvan run` распознаёт ресурс и выбирает
стратегию; при нескольких кандидатах ему нужен `--policy recommended`. Выбор записывается
в сохранённую копию проекта.

Параметры каждой стратегии: [справка по стратегиям](strategies.md).

## network

| Поле | По умолчанию | Значение |
|---|---|---|
| `robots_policy` | `pages` | `pages`: соблюдать `robots.txt` для страниц HTML, а ресурсы разрешённых страниц загружать всегда; `all`: соблюдать его для всего; `ignore`. `Crawl-delay` учитывается при `pages` и `all` ([ADR-0006](../../adr/0006-robots-policy.md)) |
| `per_host_rps` | `2` | Запросов в секунду к одному хосту |
| `per_host_connections` | `2` | Параллельных соединений с одним хостом |
| `jitter` | `0` | Случайная доля (от 0 до 1) интервала между запросами к хосту |
| `proxy` | нет | URL прокси HTTP, HTTPS или SOCKS5, например `http://proxy.example.org:3128` или `socks5://127.0.0.1:1080`. Его записывает `project new --proxy`, для URL с паролем — как `${MARUVAN_PROXY}` ([командная строка](cli.md#через-прокси)) |
| `user_agent` | `Maruvan/<version> (+https://github.com/maruvan/maruvan)` | Заголовок `User-Agent`. Браузерные стратегии используют заголовок самого браузера |
| `tls_verify` | `true` | `false` выключает проверку сертификатов — для сайта с просроченным, самоподписанным или иначе сломанным сертификатом: проверка проекта и каждый запуск предупреждают об этом, а манифест это записывает. `project new --no-tls-verify` пишет это поле для сайта, который не проходит проверку ([CLI](cli.md#сайты-со-сломанным-сертификатом)) |
| `ca_bundle` | нет | Путь к набору сертификатов CA для корпоративных сетей |
| `timeouts` | `connect: 10s`, `read: 30s`, `response: 30m` | `connect`; `read` — самая долгая пауза между байтами; `response` ограничивает один целый ответ при обходе |
| `headers` | нет | Дополнительные заголовки запросов, например `Accept-Language`. Заголовки с секретами (`Authorization`, `Cookie`, `Set-Cookie`, `Proxy-Authorization`, `X-Api-Key`) запрещены |
| `host_overrides` | нет | Соответствие имени хоста IP-адресу — для сайта, домен которого истёк, а сервер ещё работает. Меняется только адрес TCP; URL, `Host`, проверка имени в TLS и cookies сохраняют имя хоста. Нельзя использовать вместе с `proxy` |
| `bind_address` | нет | Локальный IP-адрес, с которого подключаться |
| `ip_family` | `auto` | `auto`, `ipv4` или `ipv6` |
| `mask_cookies` | `auto` | `auto`: маскировать `Cookie` и `Set-Cookie` в WARC, только когда снимок использует учётные данные или URL с секретом; `always`: в каждом снимке ([ADR-0016](../../adr/0016-cookie-masking.md)) |

Прокси, user agent, настройки TLS, дополнительные заголовки, подмены хостов и ограничения
скорости записываются в запись `warcinfo` и в `maruvan.json`. Подробнее:
[Безопасность и этика](../concepts/safety-and-ethics.md).

## credentials

Список ссылок на учётные данные, по виду и имени:

```yaml
credentials:
  - browser_profile:work
  - client_cert:portal
  - app_password:blog
  - api_key:drive
```

| Вид | Как создаются | Кто использует |
|---|---|---|
| `browser_profile:NAME` | `maruvan auth login browser --label NAME` | `web.page.browser` (параметр `profile`) |
| `client_cert:NAME` | `maruvan auth add client_cert --label NAME …` | Запросы HTTP(S) к хостам сертификата; не используются браузерными стратегиями и `storage.ftp` |
| `app_password:NAME` | Не хранится: `LOGIN:PASSWORD` в `MARUVAN_CRED_<NAME>` (или в файле, названном в `MARUVAN_CRED_<NAME>_FILE`) во время запуска | `cms.wordpress.api` (параметр `app_password`), только через HTTPS |
| `api_key:NAME` | Не хранится: ключ в `MARUVAN_CRED_<NAME>` (или в файле, названном в `MARUVAN_CRED_<NAME>_FILE`) во время запуска | `cloud.gdrive.public` (режим `api_key`) |

Стратегия может использовать только перечисленные здесь учётные данные. Снимок, который
перечисляет учётные данные, маскирует cookies в WARC. См.
[Вход в аккаунты и клиентские сертификаты](../guides/logins-and-certificates.md)
и [ADR-0018](../../adr/0018-browser-profiles.md), [ADR-0021](../../adr/0021-client-certificates.md).

## limits, schedule, export, llm

Эти разделы входят в формат, чтобы файлы проектов, написанные сегодня, оставались верными
и позже. Текущая версия проверяет их, но не выполняет; `project validate`, `run` и план
пробного запуска предупреждают о каждом заданном разделе:

| Раздел | Назначение | Статус |
|---|---|---|
| `limits` | `max_bytes`, `max_items`, `max_duration` для всего проекта | **Planned.** Сегодня используйте ограничения в параметрах стратегии |
| `schedule` | `every` или `cron`, `mode` (`full`, `incremental`), `window`, `catch_up` | **Planned (0.2)** вместе с планировщиком |
| `export` | Экспорт после каждого запуска: `format` (`wacz`, `bagit`, `jsonl`, `csv`, `html`), `profile`, `to` | **Planned.** Сегодня используйте `maruvan export` |
| `llm` | `policy` (`off`, `local_only`, `allowed`) и `tasks` | **Planned (0.3)**, см. [ADR-0012](../../adr/0012-llm-byok.md) |

## Где лежат файлы проектов

Файл проекта может лежать где угодно, например в git-репозитории кампании архивирования.
При первом `maruvan run` проект регистрируется в хранилище: его копия ложится
в `collections/<collection>/projects/<name>/project.yaml`. Следующие запуски обновляют
копию. Если в промежутке копию изменило что-то другое, запуск останавливается с кодом
выхода 6, пока вы не передадите `--force`. См.
[Хранилище и окружение](storage-and-environment.md).

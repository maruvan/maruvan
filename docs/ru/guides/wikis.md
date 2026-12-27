# Вики

Это перевод английской страницы [Wikis](../../guides/wikis.md), она — источник. Ссылки на другие страницы документации ведут на их переводы.

Веб-копия показывает, как вики выглядела. Стратегия для вики сохраняет то, из чего вики
состоит: исходный текст каждой страницы, её старые версии с авторами и датами, загруженные
файлы и, если движок их поддерживает, комментарии. Maruvan обращается к API движка как
анонимный читатель ([ADR-0019](../../adr/0019-wiki-strategies.md)).

| Движок | Стратегия | Доступ через |
|---|---|---|
| MediaWiki 1.16 и новее | `wiki.mediawiki.api` | Action API (`api.php`) |
| DokuWiki | `wiki.dokuwiki.api` | Действия экспорта, доступные любому читателю (`doku.php?do=export_raw` и другие) |
| Confluence Server, Data Center и Cloud | `wiki.confluence.api` | REST API v1 или v2 для Atlassian Cloud |
| XWiki | `wiki.xwiki.api` | REST API (`/rest`) |
| Wiki.js 2.x | `wiki.wikijs.graphql` | GraphQL |

## Когда выбирать стратегию для вики

- Вам нужны исходники и история, а не только отрисованные страницы.
- Вы хотите восстановить вики: стратегия для MediaWiki пишет XML-дамп, который MediaWiki
  импортирует.

Стратегия для вики не сохраняет вид страниц. Ради вида обойдите вики ещё и с
`web.site.http`, вторым проектом. Распознавание предлагает обе стратегии; рекомендуется
стратегия для вики.

## Короткий пример

```bash
maruvan detect https://wiki.example.org/
```

`maruvan detect` читает страницу один раз, узнаёт движок по его признакам и проверяет, что
API отвечает без входа. Тип кандидата — `website.mediawiki`, `website.dokuwiki`,
`website.confluence`, `website.xwiki` или `website.wikijs`.

Подходят и стратегия для вики, и `web.site.http`, поэтому выберите одну:

```bash
maruvan project new https://wiki.example.org/ --policy recommended -o project.yaml
```

```bash
maruvan run project.yaml
```

## Файл проекта

```yaml
maruvan: "1.0"
kind: project
name: example-wiki
title: Example Wiki
description: All pages of wiki.example.org with their history and uploaded files.
target:
  url: https://wiki.example.org/wiki/Main_Page
  type: website.mediawiki
  scope: site
strategy:
  id: wiki.mediawiki.api
  options:
    history: true
    files: true
    xml_dump: true
    namespaces: [0, 6, 14]   # articles, files, categories
```

## Общие параметры стратегий для вики

| Параметр | По умолчанию | Смысл |
|---|---|---|
| `history` | `true` | Сохранять все версии каждой страницы; `false` сохраняет только текущую |
| `max_revisions` | `0` | Сколько последних версий сохранять для страницы; `0` — все |
| `files` | `true` | Скачивать загруженные файлы: картинки, медиа, вложения |
| `max_file_bytes` | 500 МБ | Более крупные файлы перечислены в `files.jsonl`, но не скачиваются |
| `payload_policy`, `payload_threshold` | `auto`, 100 МБ | Куда идут тела файлов: см. [большие снимки](large-captures.md#куда-попадают-большие-файлы) |
| `max_pages`, `max_bytes`, `max_duration` | 10000, 5 ГБ, `12h` | Ограничения; снимок, который достиг одного из них, завершается как `partial` |

Для MediaWiki история читается пачками; для DokuWiki, Confluence и XWiki на каждую старую
версию идёт отдельный запрос. На большой вики с длинной историей `history: false` или
`max_revisions` сильно ускоряют снимок.

## Параметры отдельных движков

- **MediaWiki** ([справка](../reference/strategies.md#wikimediawikiapi)): `api_url`
  (если пуст, находится по начальной странице), `namespaces` номерами, `xml_dump`
  (включён по умолчанию) — XML-дамп MediaWiki, который загружает `importDump.php`,
  `logs` — публичный журнал переименований, удалений, загрузок и блокировок.
- **DokuWiki** ([справка](../reference/strategies.md#wikidokuwikiapi)): `base_url`
  (папка с `doku.php`), `namespaces` вроде `wiki` или `projects:2024`. Удалённый API
  DokuWiki по умолчанию закрыт для анонимных пользователей, поэтому стратегия использует
  действия индекса, версий, сырого экспорта и медиа, которые может вызвать любой читатель.
- **Confluence** ([справка](../reference/strategies.md#wikiconfluenceapi)): `base_url`
  с путём контекста, например `https://example.atlassian.net/wiki`; `spaces` по ключу
  (если пусто — пространство начального URL, иначе все); `blog_posts`, `comments`;
  `api_version` (`auto` берёт v2 для Atlassian Cloud, иначе v1). Страницы сохраняются
  в формате хранения (storage format, XHTML) с версиями, метками и вложениями. Видны
  только пространства, открытые для анонимных пользователей.
- **XWiki** ([справка](../reference/strategies.md#wikixwikiapi)): `rest_url`, `wiki`,
  `spaces` с вложенными пространствами, `objects` (включён по умолчанию) — записи блога,
  комментарии, метки и данные приложений, которые многие приложения XWiki хранят вне
  текста страницы. Страницы, закрытые для вас, XWiki молча пропускает в своём списке, поэтому снимок
  читает его и дальше. До 3000 закрытых страниц подряд список не обрывают; более длинный ряд может
  его оборвать, и страниц после него в снимке не будет. Если целое окно из 100 страниц оказалось
  закрытым, а после него страницы нашлись, снимок предупреждает: в такой вики могут быть и более
  длинные ряды.
- **Wiki.js** ([справка](../reference/strategies.md#wikiwikijsgraphql)): `base_url`,
  `comments`, `rendered`. Что может читать гость, зависит от группы Guests: без
  `read:source` вместо исходника сохраняется отрисованный HTML; без `read:history`
  сохраняется только текущая версия. Недостающее право один раз отмечается в `site.json`.

## Что получается

```
data/
├── api/api-*.warc.gz            every API exchange
├── wiki/site.json               what the API says about the wiki: name, version, namespaces or spaces
├── wiki/pages.jsonl             one line per page
├── wiki/revisions.jsonl.gz      one line per saved revision, with its source text
├── wiki/files.jsonl             one line per uploaded file
├── wiki/dump.xml.gz             MediaWiki only, with xml_dump: true
├── wiki/logs.jsonl.gz           MediaWiki only, with logs: true
├── files/                       the uploaded files
└── normalized/entities.jsonl.gz
```

Чтобы загрузить дамп MediaWiki в другую вики, распакуйте его и запустите служебный скрипт
этой вики:

```bash
gunzip -k dump.xml.gz
```

```bash
php maintenance/importDump.php dump.xml
```

Снимки можно продолжать: прерванный запуск продолжается со страниц и файлов, которые ещё
не сохранены. См. [прерванные и большие снимки](large-captures.md).

## Сохранить вики ещё раз

Запустите тот же проект снова: Maruvan сделает новый снимок, сравнит его с прежними и скажет, что
изменилось в вики (с версии 0.5):

```text
since the last capture: 12 new, 3 changed, 2 gone
```

Перечислит их [`maruvan captures diff NAME`](../reference/cli.md#maruvan-captures-diff), а с `--text`
покажет, какие слова изменились. Все версии одной страницы покажет
[`maruvan captures history NAME URL`](../reference/cli.md#maruvan-captures-history).

Страница или файл считаются удалёнными (*gone*), только если снимок прочитал список вики целиком и их
там не было, а у XWiki — если вики спросили о них и их нет. Удалёнными не считаются:

- страницы и файлы, которые не удалось сохранить или которые проект пропускает (`files: false`,
  `max_file_bytes`): в списке они есть;
- всё, если список оборвал `max_pages` или другой лимит либо ответ не был полным списком;
- то, что осталось вне `namespaces` или `spaces`, когда вы сузили проект: удалённое там найдёт
  следующий снимок всей вики.

Чего движки не показывают:

- **XWiki**: список молча пропускает закрытые страницы и может кончиться раньше времени, поэтому снимок
  спрашивает о каждой странице прежних снимков, которой в нём нет, и сохраняет те, что открылись.
  Страница удалена, если у XWiki нет ни её самой, ни её версий, вложение — если его больше нет
  у страницы. Закрытая страница удалённой не считается: XWiki не говорит, существует ли она. Ничего
  не находится в вики старше 7.2 или без версий страниц, а также для страниц с `/`, `\`, `%`, `+`
  или `;` в имени.
- **DokuWiki** с `namespaces`: удалённые страницы находятся, удалённые файлы — нет.
- **Confluence**: страница, которая ушла в архив или в пространство, которое проект не читает, выглядит
  удалённой. То же со страницей MediaWiki, перенесённой в пространство имён, которое проект
  пропускает. Пространство из `spaces`, которого больше нет, удалённым не считается: его могли закрыть.
- **Wiki.js**: удалённые файлы находятся, только если гостям разрешён список файлов (`read:assets`).

Правила — в описании [истории проекта](../reference/storage-and-environment.md#история-проекта).

## Ограничения

- Анонимный доступ, если проект не перечисляет
  [cookies вашего входа](logins-and-certificates.md#cookies-из-вашего-браузера) (с версии 0.2):
  с ними вики показывает то, что видит ваш аккаунт. Страницы, исходник которых
  вики не отдаёт (HTTP 401 или 403), перечисляются в `coverage.failed_pages` манифеста,
  а снимок завершается как `partial` с кодом выхода 3; если вики отказывает во всех
  страницах, запуск завершается с кодом 4. Если сайт не пускает к самому API и отдаёт
  страницу вместо ответа API, он блокирует вашу сеть: код выхода 7, см.
  [Сайты, которые блокируют вашу сеть](websites.md#сайты-которые-блокируют-вашу-сеть).
- Вид страниц (темы оформления, отрисованный HTML) не сохраняется, кроме отрисованного HTML
  в Wiki.js. Ради вида обойдите вики с `web.site.http`.
- Другие вики-движки и платформы документации описаны в
  [каталоге стратегий](../../03-strategies.md); они ещё не реализованы.

## См. также

- [Сайты и веб-страницы](websites.md)
- [Каталог стратегий, раздел 1.10](../../03-strategies.md)
- [ADR-0019: стратегии для вики](../../adr/0019-wiki-strategies.md)

# Тестирование

Это перевод английской страницы [Testing](../../development/testing.md), она — источник.
Ссылки на другие страницы документации ведут на их переводы.

Maruvan тестируется с [pytest](https://docs.pytest.org/). Все тесты лежат в `tests/` в корне
репозитория и работают без сети: они запускают локальные серверы или используют поддельные
транспорты и никогда не обращаются к настоящим сайтам.

## Запуск тестов

```bash
uv run pytest
```

Во время работы запускайте один файл или один тест:

```bash
uv run pytest tests/test_run_file_http.py
```

```bash
uv run pytest -k resume
```

Полный набор проверок, которые запускает CI, включая линтер и типы, описан в
[руководстве участника](README.md#проверки).

## Структура

| Путь | Содержимое |
|---|---|
| `tests/test_*.py` | Тесты, в основном по файлу на область: `test_cli.py`, `test_project.py`, `test_detect.py`, `test_resume.py`, по файлу на каждую стратегию (`test_web_site_http.py`, `test_storage_s3.py`, `test_wiki_mediawiki.py`, …) |
| `tests/conftest.py` | Общие фикстуры, в том числе `DummyStrategy` — минимальная стратегия для тестов API плагинов |
| `tests/fixtures/` | Примеры документов публичных форматов: `project-example.yaml`, `manifest-example.json`, `entity-example.json`, `detection-example.json`, `event-examples.jsonl` |
| `tests/*_server.py`, `tests/*_fixture.py` | Локальные серверы и сборщики тестовых данных (ниже) |
| `tests/test_docs.py` | Проверки документации (ниже) |

## Локальные серверы и фикстуры

Тесты стратегий отправляют настоящие запросы небольшим серверам на `127.0.0.1`. Каждый
сервер — контекстный менеджер, который выдаёт свой базовый URL.

| Модуль | Что имитирует |
|---|---|
| `tests/http_server.py` | Сайт для `file.http`, `web.site.http` и `web.page.browser`: файлы, перенаправления, ловушки обхода, cookie входа, которая никогда не должна попасть в WARC, страницы на JavaScript, превью Telegram и `/range/<id>/data.bin` с `Range`, валидаторами и обрывами соединения, которые задаёт `RangeRule` в `Handler.range_rules` (AC-11). `serve()` |
| `tests/app_site.py` | Сайт, который строит JavaScript, для `web.site.browser`: по любому адресу приходит одна и та же пустая страница, а содержимое скрипт берёт из API. `AppSite().serve()` |
| `tests/ftp_server.py` | FTP-сервер с деревом в памяти, который умеет вести себя как старые или трудные серверы: без `MLSD`, `LIST` в стиле DOS, имена в cp1251, без `REST`, обрывы соединения. `serve_ftp(config)` |
| `tests/s3_server.py` | S3-совместимый бакет: адресация по пути и по виртуальному хосту, только `ListObjectsV2` или только V1, ETag в виде MD5, отказ в листинге, один ответ 503, объекты Glacier. `serve_s3(config)` |
| `tests/yandex_disk_server.py` | Поддельный публичный API Яндекс Диска и поддельный `ydiskarc` |
| `tests/wordpress_fixture.py` | Локальный сайт с WordPress REST API и поддельный `wparc` |
| `tests/nextcloud_server.py` | Публичные общие папки Nextcloud и ownCloud в обеих формах WebDAV, с паролями, запретами скачивания, контрольными суммами сервера и префиксами. `serve_nextcloud(config)` |
| `tests/wiki_servers.py` | Поддельные MediaWiki, DokuWiki, Confluence, XWiki и Wiki.js, которые отвечают как их API. `serve_app(app)` |
| `tests/telegram_fixture.py` | Разметка веб-превью Telegram (`t.me/s/`) с тестовым каналом; её отдаёт `http_server.py` |
| `tests/takeout_fixture.py` | Небольшие выгрузки Google Takeout: ZIP, многотомный ZIP, TGZ и распакованные папки |
| `tests/mail_fixture.py` | Небольшие почтовые ящики: mbox, Maildir, профиль Thunderbird, EML, EMLX и поддельный PST с поддельным `readpst`, который ставится первым на `PATH` |

Для кода, которому нужны только ответы HTTP, например для детекторов, тесты передают
`httpx.MockTransport` в `HttpSession`:

```python
session = HttpSession(user_agent="test", transport=httpx.MockTransport(handler), retries=0)
```

Этот приём используют `tests/test_detect.py` и `tests/test_wiki_detect.py`.

## Сквозные тесты стратегий

Тест стратегии обычно:

1. запускает локальный сервер;
2. пишет `project.yaml` в `tmp_path`;
3. вызывает `maruvan_core.runner.run_project(RunRequest(...))` с `storage_root` в
   `tmp_path`, с `Emitter`, который собирает события, и с `http_backoff=0.0`, чтобы
   повторные попытки не ждали;
4. проверяет код выхода, пакет BagIt (библиотекой `bagit`), `maruvan.json` по схеме
   `manifest`, сущности по схеме `entity`, записи WARC (с помощью `warcio`) и то, что ни
   один секрет не попал в пакет.

`tests/test_run_file_http.py` — короткий полный пример. Поведение CLI тестируется через
`typer.testing.CliRunner` и `maruvan_cli.app.app`.

Стратегиям, которые умеют продолжать снимок, нужен тест, который прерывает снимок
и запускает его снова; см. `tests/test_resume.py`. Для `web.site.http` это делает
`tests/test_crawl_kill.py`: убивает запуск через `kill -9` и сравнивает снимок с сайтом,
у которого известен каждый URL (`tests/crawl_site.py`, AC-04).

## Правила

- **Никогда не обращайтесь к настоящим сайтам.** Используйте локальный сервер или
  `httpx.MockTransport`. Тест, которому нужна сеть, — это ошибка.
- **Никогда не используйте настоящие учётные данные.** Тесты указывают в
  `MARUVAN_CREDENTIALS_DIR` папку в `tmp_path` (через `monkeypatch.setenv`), поэтому
  собственные профили браузера и сертификаты пользователя никогда не читаются и не
  меняются. Клиентские сертификаты создаются на лету с помощью
  [trustme](https://github.com/python-trio/trustme) (`tests/test_client_cert.py`).
- **Никаких секретов в фикстурах.** Тестовые секреты — очевидные метки, например
  `SESSION_SECRET` в `tests/http_server.py`, и тесты проверяют, что они никогда не
  появляются в файлах WARC, манифестах и логах.
- **Держите фикстуры валидными.** Примеры в `tests/fixtures/` проверяются по схемам
  в `tests/test_schemas.py`. Когда меняется схема, обновите примеры.
- **Тесты браузера сами себя пропускают**, когда Playwright не может запустить
  установленный Chrome, Edge или Chromium (`browser_available()` из
  `tests/browser_fixture.py`). Они не скачивают браузер.
- **Просмотр враждебной страницы** (AC-21) — `tests/test_view.py`: сохранённая страница
  пробует все дороги к странице Maruvan и к чужому хосту, и тот не должен увидеть ни одного
  соединения. Если вы узнали о новой дороге наружу, добавьте её в `WAYS_OUT`.
- **Воспроизведение сайта** (AC-03) — `tests/test_replay.py`: тест сохраняет сайт из 500
  страниц, выключает его и сравнивает каждую страницу в ReplayWeb.page с тем, что было на
  сайте. Когда обход или воспроизведение учится справляться с новой трудностью настоящих
  сайтов, добавьте её на этот сайт.
- **Сервер интерфейса** — `tests/test_serve.py`: запросы идут по HTTP к работающему
  `Interface`, снимки — настоящие процессы. Новому пути нужен тест, что он требует токен.
  Время ответа на `GET` измеряется на большой библиотеке без отдельного теста (NFR-PERF-01).
- **Не пускайте в тест прокси оболочки.** Maruvan слушается `HTTP_PROXY`, поэтому тест, который
  называет свой сервер `localhost`, задаёт `NO_PROXY`. На компьютере с прокси это нужно и для
  `127.0.0.1`.
- **У страниц интерфейса** два файла. `tests/test_ui.py` обходится без браузера: у всех языков
  есть все тексты и все множественные формы (AC-15), типы API и собранные страницы не отстали.
  `tests/test_ui_browser.py` проходит путь пользователя в браузере, от ссылки до снимка, который
  открывается при выключенном источнике (AC-23), и запускает axe-core на каждом экране. Проверки,
  которым нужны пакеты npm, без `ui/node_modules` пропускаются сами.
- **Внешние инструменты подделаны.** Тесты никогда не запускают настоящие `readpst`,
  `wparc` или `ydiskarc`: они используют поддельные инструменты (`tests/tool_fixture.py`,
  `tests/mail_fixture.py`, `tests/wordpress_fixture.py`, `tests/yandex_disk_server.py`).
- **Называйте тесты по требованиям**, где это помогает: `test_fr_cli_11_queue_errors`,
  `test_fr_net_11_cookies_survive_a_resume`, `test_ac_05_content_from_javascript_and_lazy_loading`.
  Идентификаторы взяты из [технического задания](../../02-technical-specification.md).
- **Тесты проверяет линтер**, как и код: ruff проверяет `tests/`. mypy проверяет только
  пакеты, но в тестах тоже есть аннотации типов.

## Проверки документации

`tests/test_docs.py` следит, чтобы документация говорила правду:

- сгенерированная [справка по стратегиям](../reference/strategies.md) должна совпадать
  с установленными стратегиями; если проверка падает, запустите

  ```bash
  uv run python scripts/gen_strategy_reference.py
  ```

- относительные ссылки в `README.md`, `CONTRIBUTING.md`, `CLAUDE.md`, `.claude/rules/` и `docs/`
  должны вести на существующие файлы и заголовки;
- каждому шаблону в `paths` правила из `.claude/rules/` должен соответствовать файл, а `CLAUDE.md`
  должен оставаться короче 200 строк.

См. страницу [Документация](documentation.md).

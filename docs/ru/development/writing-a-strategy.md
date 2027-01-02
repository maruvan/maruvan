# Как написать стратегию

Это перевод английской страницы [Writing a strategy](../../development/writing-a-strategy.md),
она — источник. Ссылки на другие страницы документации ведут на их переводы.

*Стратегия* — это один способ сохранить один вид ресурса: сайт обходом по HTTP, вики через
её API, публичный бакет S3 по листингу. Встроенные стратегии лежат в
`packages/maruvan-strategies/`. Сторонняя стратегия — такой же класс в собственном
дистрибутиве Python. И те и другие находятся через группу точек входа `maruvan.strategies`.

Эта страница разбирает API плагинов на примере настоящей стратегии `file.http`
(`packages/maruvan-strategies/src/maruvan_strategies/file_http.py`).

> У API плагинов версия `0.3` (`maruvan_core.plugin_api.PLUGIN_API_VERSION`). Он изменится
> до 1.0. Укажите в `plugin_api` версию, для которой написан ваш плагин: Maruvan загружает
> плагины для версий от `0.1` (`OLDEST_PLUGIN_API`) до `0.3` и отключает остальные
> с причиной, которую показывает `maruvan plugins list` (FR-PLG-02). Закрепите версию
> `maruvan-core` в стороннем плагине и будьте готовы следовать за изменениями.

Прежде чем писать код, загляните в [каталог стратегий](../../03-strategies.md): возможно,
нужная вам стратегия там уже описана, с типом ресурса, параметрами и результатом.

## Устройство стратегии

Ядро ожидает класс, который удовлетворяет протоколу `Strategy` из
`maruvan_core.plugin_api`. У него есть атрибуты класса, модель параметров и три метода.

```python
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ByteSize, ConfigDict, Field

from maruvan_core.context import JobContext
from maruvan_core.plugin_api import (
    Assessment,
    Capability,
    Produces,
    Rating,
    ResourceCandidate,
    RunOutput,
)


class FileHttpOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_bytes: ByteSize | None = Field(default=None, description="Refuse files larger than this.")
    payload_policy: Literal["auto", "files-only", "warc-only", "both"] = "auto"
    payload_threshold: ByteSize = Field(default=ByteSize(100_000_000))
    expected_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class FileHttp:
    id: ClassVar[str] = "file.http"
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {"ru": "Файл по ссылке", "en": "File by URL"}
    description: ClassVar[dict[str, str]] = {
        "ru": "Загрузка файла по прямой ссылке с записью обмена в WARC и проверкой sha256",
        "en": "Download a file by direct URL, record the exchange in WARC and check sha256",
    }
    resource_types: ClassVar[frozenset[str]] = frozenset({"file"})
    capabilities: ClassVar[frozenset[Capability]] = frozenset({"warc_output"})
    experimental: ClassVar[bool] = False
    requires: ClassVar[tuple[str, ...]] = ()
    plugin_api: ClassVar[str] = "0.3"
    permissions: ClassVar[frozenset[str]] = frozenset({"network", "credentials:client_cert"})
    produces: ClassVar[Produces] = Produces(
        kinds=frozenset({"file"}),
        platform=None,
        extra_schema="urn:maruvan:schema:extra:file.http:1.0",
    )
    Options: ClassVar[type[BaseModel]] = FileHttpOptions

    def assess(self, candidate: ResourceCandidate) -> Assessment: ...

    async def estimate(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> dict[str, Any]: ...

    async def run(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> RunOutput: ...
```

### Атрибуты класса

| Атрибут | Значение |
|---|---|
| `id` | Идентификатор из строчных слов через точку, в стиле `<family>.<platform>.<method>`: `web.site.http`, `wiki.mediawiki.api`, `storage.s3.public`. Он должен соответствовать `^[a-z0-9_]+(\.[a-z0-9_]+)+$` (схема `describe`). Проекты ссылаются на него в `strategy.id` |
| `version` | Версия стратегии, записывается в `maruvan.json` и в `warcinfo` WARC. Поле проекта `strategy.version` схема принимает, но пока не проверяет |
| `title`, `description` | Тексты для людей на русском (`ru`) и английском (`en`). Английские попадают в [английскую справку по стратегиям](../../reference/strategies.md), русские — в [её перевод](../reference/strategies.md) |
| `pros`, `cons` | Необязательные: что всегда говорит за стратегию и против неё, списками по языкам: `{"ru": ("…",), "en": ("…",)}`, одни и те же тексты в одном порядке (FR-STR-15). Их показывают карточка выбора, `detect`, `describe` и справка по стратегиям. Встроенным стратегиям нужны оба языка (`tests/test_strategy_ranking.py`) |
| `resource_types` | Типы ресурсов, которые стратегия умеет сохранять. Тип охватывает и свои подтипы: `website` относится и к `website.wordpress` |
| `capabilities` | Подмножество `Capability`: `resumable`, `incremental`, `warc_output`, `evidence_mode`, `needs_auth`, `needs_browser`, `needs_docker`. Объявляйте только то, что стратегия действительно делает: `resumable` меняет то, как раннер обращается с прерванным снимком, а `incremental` обещает, что запуск с `ctx.previous.incremental` не сохраняет снова то, что не изменилось, см. [ниже](#инкрементальный-снимок) |
| `experimental` | `True`, если параметры или результат ещё могут измениться |
| `requires` | Жёсткие зависимости: `browser` (Playwright и браузер, как у `web.page.browser`) или `tool:NAME` (внешний инструмент). Без обязательного инструмента стратегия показывается в `describe` как недоступная, а `maruvan run` отказывается её запускать с кодом выхода 4 |
| `optional_requires` | Необязательный атрибут, не входит в протокол `Strategy`: инструменты, которые используются, если они установлены, например `("tool:readpst",)` у `import.mail` |
| `plugin_api` | Версия API плагинов, для которой написана стратегия, например `"0.3"`. Без него стратегия считается написанной для `0.1` (FR-PLG-02) |
| `permissions` | Что делает стратегия: `network`, `browser`, `docker` и `credentials:KIND` для каждого вида учётных данных, которыми она пользуется (`browser_profile`, `client_cert`, `cookies`, `app_password`, `api_key`, `telegram`). Проект, который перечисляет учётные данные необъявленного вида, отклоняется, и `ctx.credentials` тоже их не выдаёт (FR-PLG-04). Без атрибута — только `network`. Импорт без сети объявляет `frozenset()` (FR-PLG-03) |
| `adjustable_options` | Необязательный, для стратегии с возможностью `resumable`: имена параметров, новое значение которых принимает прерванный снимок при продолжении, например лимиты объёма (FR-JOB-17). При изменении любого другого параметра следующий запуск оставляет прерванный снимок как `.abandoned` и начинает новый. Объявляйте только параметры, которые стратегия читает заново в каждом запуске и которые не меняют уже сохранённое; их перечисляют `describe` и справочник стратегий |
| `checks_source` | Необязательный, для стратегии с возможностью `resumable`: со значением `True` прерванный снимок продолжается и тогда, когда адрес в проекте изменился, например у чата новое имя (FR-JOB-06). Без него при другом адресе следующий запуск оставляет прерванный снимок как `.abandoned` и начинает новый. Объявляйте его, только если `run` продолженного снимка сравнивает источник с тем, с которого снимок начат, по признаку, которого нет у других источников, и завершается ошибкой, если источник другой. Другие `credentials` останавливают запуск в любом случае: их сравнивает ядро |
| `produces` | Что пишет стратегия (ниже). Необязателен в протоколе, обязателен для встроенных стратегий |
| `Options` | Модель параметров на pydantic (ниже) |

### Что пишет стратегия: `produces`

`produces` позволяет программе просмотра или скрипту читать снимок, не зная кода стратегии
([ADR-0024](../../adr/0024-data-schemas.md)). У `Produces` (`maruvan_core.plugin_api`) есть:

- `kinds` — виды сущностей, которые пишет стратегия;
- `platform` — `platform` её сущностей, `None` для открытого веба;
- `extra_schema` — `$id` схемы JSON Schema для `extra`, с одним определением на каждый вид
  в `$defs`. Встроенная стратегия добавляет
  `schemas/src/maruvan_schemas/json/extra/<strategy id>-1.0.schema.json`; плагин публикует
  свою схему под своим идентификатором;
- `formats` — `ArtifactFormat(pattern, schema, description)` для каждого сырого файла, чью
  структуру не выдаёт его тип MIME, например `raw/telegram/messages.jsonl`. Шаблон — путь
  внутри `data/`, где `*` совпадает и с `/`. Встроенный формат получает идентификатор из
  `maruvan_strategies.formats.format_id` и строку в таблице
  [схем данных](../concepts/capture-package.md#схемы-данных).

Раннер записывает идентификаторы в `schema` и `extra_schema` артефактов в `maruvan.json`,
а `describe` показывает `produces`. Каждый снимок, который завершает тест, проверяется по
нему (`tests/capture_contract.py`): необъявленный вид, поле `extra`, которого нет в схеме,
или сырой файл без объявленной схемы роняют тест. Поэтому новое поле означает изменение
схемы: минорное изменение добавляет поле, несовместимое получает новую версию.

### Параметры

`Options` — модель pydantic. Её JSON Schema (`Options.model_json_schema()`) становится
`options_schema` стратегии в `maruvan describe --json`, и `maruvan project validate`
проверяет по ней `strategy.options` проекта.

- Задайте `model_config = ConfigDict(extra="forbid")`, чтобы параметр с опечаткой был
  ошибкой.
- Дайте каждому параметру значение по умолчанию, чтобы работал пустой `strategy.options`.
- Дайте параметрам `description`: его показывают пользователям и агентам и печатают
  в справке по стратегиям.
- Используйте `pydantic.ByteSize` для размеров (принимает `500MB`) и существующие имена
  параметров, где они подходят: `max_file_bytes`, `max_pages`, `max_bytes`, `max_duration`,
  `include`, `exclude`, `skip_types`, `accept_types`, `payload_policy`, `payload_threshold`.

### `assess`

```python
def assess(self, candidate: ResourceCandidate) -> Assessment:
    if candidate.resource_type != "file" and candidate.scope != "file":
        return Assessment(applicable=False)
    size = candidate.estimate.get("bytes")
    return Assessment(
        applicable=True,
        rating=Rating(completeness=1, speed=1, reliability=0.9),
        estimate={"requests": 1, **({"bytes": size} if isinstance(size, int) else {})},
    )
```

Распознавание вызывает `assess` для каждого кандидата, чей `resource_type` совпадает
с одним из `resource_types` стратегии. Метод работает без сети. Верните `Assessment` с
такими полями:

- `applicable`;
- `rating` — `Rating` с полями `completeness`, `speed`, `access` и `reliability`, каждое
  от 0 до 1 (FR-STR-04). Балл — их взвешенная сумма (`RATING_WEIGHTS`), рекомендуется
  лучший балл. Для `access` берите `NEEDS_NOTHING` (по умолчанию), `NEEDS_INSTALL`, если
  на этом компьютере нет инструмента, библиотеки или браузера, `NEEDS_ACCOUNT`, если
  источнику нужен аккаунт или ключ, и 0, если источник для стратегии закрыт. Стратегия без
  рейтинга сама даёт `score` от 0 до 1, как в API 0.1;
- `pros`, `cons` и `warnings` — то, что зависит от этого кандидата; показывается после
  `pros` и `cons` класса. Текст — это `{"ru": "…", "en": "…"}` или строка на одном языке.
  Переводы на другие языки интерфейса лежат по английскому тексту в `maruvan_core/locales/`:
  встроенной стратегии они там обязательны (`tests/test_languages.py`), а плагин может добавить
  `"fr"` или другой язык в свой текст;
- `estimate` — то, что распознавание уже знает, и посчитанное по нему `requests`
  (FR-STR-16). Неизвестное не указывайте. Ядро добавляет `duration_s`: запросы в темпе
  хоста и известные `bytes` на скорости 5 МБ/с; дайте своё значение, если темп задаёт
  что-то другое;
- `requires`, если известно.

Для своего типа ресурса конкретная стратегия должна получать больший балл, чем общая,
чтобы `--policy recommended` выбрал её. Сравнить баллы можно через
`maruvan detect URL --json`.

### `estimate`

`maruvan run --dry-run` вызывает `estimate`. Метод может делать лёгкие запросы через
`ctx.http` и возвращает план: что будет запрошено, ожидаемый размер, предупреждения. Он не
должен писать артефакты: при пробном запуске `ctx.package` равен `None`, а
`ctx.require_package()` выбрасывает исключение.

`file.http` отправляет один запрос `HEAD` и возвращает итоговый URL, перенаправления, тип
содержимого, имя файла, оценку (`requests`, `bytes`) и предупреждения вроде
«size is unknown».

### `run`

`run` делает работу. Он пишет содержимое через `ctx.package`, записывает HTTP через
`ctx.http`, сообщает о ходе работы через `ctx.events` и возвращает `RunOutput`.

`run` стратегии `file.http` в сокращённом виде:

```python
async def run(self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel) -> RunOutput:
    opts = FileHttpOptions.model_validate(options.model_dump())
    package = ctx.require_package()
    recorder = ctx.start_warc("api", prefix="file")       # WARC files in data/api/
    part = package.tmp / "file.http/body.part"           # kept between runs
    exchange = await ctx.http.download(candidate.canonical_url, max_bytes=..., part=part)
    ...
    relpath = f"files/{name}"
    package.save_file(relpath, exchange.body_path)       # data/files/<name>
    package.register(relpath, "file", mime, sha256=exchange.sha256)
    recorder.write_exchange(method="GET", url=exchange.url, ...)
    ...
    return RunOutput(
        entities=[entity],
        stats={"entities": {"file": 1}, "bytes": exchange.size, "errors": 0},
        coverage={"complete": True, "payload_policy": policy},
    )
```

## Контекст задания

`JobContext` (`maruvan_core.context`) — это всё, что стратегия получает от раннера:

| Поле или метод | Назначение |
|---|---|
| `http` | `HttpSession`: запросы с повторными попытками, `Retry-After`, прокси проекта, тайм-ауты, User-Agent, дополнительные заголовки, клиентские сертификаты и cookies входа. Стратегия, которая ходит по ссылкам, не должна открывать ссылки выхода: их узнают `http.has_login(url)` и `maruvan_core.cookies.ends_session(url)`. `download(url, max_bytes=…, part=…)` пишет тело во временный файл или в `part`, чтобы оно осталось между запусками, продолжает оборванное тело через `Range` и возвращает `Exchange` с `sha256`, `size`, `body_path` и `parts` (ответы, из которых склеено продолженное тело, уже записанные в WARC; пусто, если ответ один); `capture(url, …)` — один запрос обхода, где любой статус считается результатом; `head(url)` и `fetch(url)` — вспомогательные методы без записи, для оценок |
| `start_warc(subdir, prefix)` | Открывает `WarcRecorder` в `data/<subdir>/` и подключает его к `http`, чтобы обмены записывались. Используйте `"api"` для стратегий API и протоколов и `"web/archive"` для веб-снимков в структуре WACZ. При продолжении сначала чинит повреждённую последнюю запись. Выбрасывает `WriteFailed`, если файл там нельзя записать, поэтому вызывайте его до первого запроса |
| `recorder` | Открытый `WarcRecorder`: `write_exchange`, `write_revisit`, `write_metadata`, `write_resource`, `write_request_and_metadata`. Секретные заголовки маскируются согласно `masked_headers` |
| `package` / `require_package()` | `PackageWriter`. `package.path("files/a.pdf")` даёт абсолютный путь внутри `data/` и отклоняет пути, которые выходят за его пределы, и имена, которые нельзя записать в манифест (разделитель строк Unicode, пробел в конце, FR-STO-05); имя из источника делайте безопасным через `safe_filename` (`maruvan_strategies/file_http.py`), а исходное сохраняйте в `title` сущности; `package.register(relpath, role, mime)` задаёт роль и тип MIME артефакта в манифесте, и возобновлённый снимок их помнит. Скачанный файл сохраняйте через `package.save_file(relpath, content)`, который копирует файл или пишет переданные части, или через `package.move_file(relpath, source)`: если диск полон или путь слишком длинный, они выбрасывают `WriteFailed` и не оставляют обрезанного файла. Передавайте в `register` параметр `sha256=`, когда файл записан целиком: файл, который уже есть в прошлом снимке, тогда сразу отдаёт своё место ([общие файлы](../reference/storage-and-environment.md#файлы-общие-для-снимков)), а не только в конце. `package.in_earlier(sha256, size)` говорит, есть ли он там; `package.tmp` — рабочая папка для состояния, её удаляют в конце |
| `events` | `Emitter`: `progress(phase, done=, total=, bytes_=, current=)`, `warning(message)`, `wait(seconds, message)`, `emit("log", level="info" or "debug", message=…)`. Сообщайте о прогрессе, когда работа продвигается; пока стратегия молчит, раннер повторяет её последний прогресс каждые 2 секунды (FR-STR-17), поэтому долгой загрузке не нужен свой таймер. О паузах сообщайте через `wait` |
| `resume` | `True`, когда раннер заново открыл прерванный снимок: загрузите своё состояние из `package.tmp` и продолжайте |
| `credentials` | Только учётные данные, которые перечислены в проекте: `browser_profile(ref)`, `client_certs()`, `telegram_session(ref)`, `app_password(ref, host)`, `api_key(ref, host)`. Ссылка, которой нет в проекте, отклоняется. `host` — сайт, которому вы отправляете секрет, по умолчанию сайт из `target.url`; если пользователь не привязал секрет к этому сайту, вызов отклоняется |
| `network` | Раздел `network` проекта, для настроек вроде `per_host_rps` и `robots_policy` |
| `pace(url, interval)` | Дождаться очереди к хосту `url` перед запросом: не больше одного запроса раз в `interval` секунд (`1 / per_host_rps` или `Crawl-delay`) к этому хосту от всего Maruvan на компьютере, общей с другими снимками и процессами через `pacer` (FR-NET-15) |
| `maruvan_core.bandwidth.shared()` | [Предел скорости загрузки](../guides/large-captures.md#оставить-часть-канала-свободной) пользователя (с версии 0.7, FR-NET-07). Запросы `http` и внешние инструменты, которые читают переменные прокси, уже считаются; стратегия со своим соединением вызывает `await shared().take(len(data))` после каждого чтения |
| `disk_guard` | Ставит задание на паузу, пока на диске пакета меньше запаса (FR-JOB-09). Запросы `http` и внешние инструменты уже ждут его; стратегия, которая много пишет без них, например импорт, может вызывать `await ctx.disk_guard.wait()` между файлами |
| `previous` | Что видели прежние снимки: `previous.known()` отдаёт `(kind, native_id)` того, что ещё может быть на месте, см. [ниже](#что-стратегия-проверила); `previous.incremental` и `previous.saved(kinds)` нужны [инкрементальному снимку](#инкрементальный-снимок). Пусто при пробном запуске и у снимка вне хранилища |
| `project_dir` | Папка файла проекта: относительные пути в параметрах разрешайте от неё |
| `project_id`, `capture_id` | Идентификаторы для сущностей и `raw_ref` |

Никогда не печатайте. Вместо этого отправляйте события `log`; что увидят люди, решает CLI.

### Стратегия из нескольких шагов

Стратегия может сделать в одном снимке работу двух (FR-STR-10,
[ADR-0064](../../adr/0064-combined-strategies.md)): `cms.wordpress.hybrid` читает API, а потом сохраняет
страницы, которые он назвал.

- Вызовите `ctx.end_step()`, когда файлы шага готовы. Он закроет файлы WARC этого шага, а следующий шаг откроет
  свои. Если следующему шагу отказали, снимок с законченным шагом остаётся как частичный.
- Решите, какой шаг создаёт сущности. Две сущности одного и того же — два результата в поиске.
- `maruvan_strategies.web_copy` сохраняет список страниц с картинками и стилями, с пределами, скоростью и
  правилами robots.txt из `web.site.http`: `listed_crawl` создаёт обход, `joined` складывает два результата, а
  `web_copy_of` даёт адрес, который открывает страницу.

## Что возвращает стратегия

`RunOutput` (`maruvan_core.plugin_api`):

| Поле | Значение |
|---|---|
| `entities` | Нормализованные сущности. Список или генератор, если их слишком много, чтобы держать в памяти: раннер пишет их в `data/normalized/entities.jsonl.gz` по мере поступления |
| `stats` | Счётчики для манифеста. `requests` прибавляется к числу запросов HTTP — для протоколов, которых сессия не видит (команды FTP) |
| `coverage` | Что сохранено и что нет; по умолчанию `{"complete": True}`. Сюда кладите `stopped_by` и похожие факты, а также [проверенные области](#что-стратегия-проверила) |
| `checked` | Объекты, которые источник назвал, а стратегия не сохранила, списком или генератором; см. [ниже](#что-стратегия-проверила). `None` — стратегия об этом не сообщает |
| `parent_capture_id`, `mode` | Для снимка, который продолжает более ранний: его идентификатор и `incremental`, если того, что не изменилось, в снимке нет |
| `status` | `complete` или `partial`. Частичный снимок завершается с кодом 3 |
| `exit_code`, `message` | Особый код выхода и сообщение, например `ExitCode.INVALID`, когда `file.http` находит несовпадение sha256 |
| `robots_policy` | Применённая политика `robots.txt` или `None`, если она неприменима (записывается как `n/a`) |
| `software`, `environment` | Дополнительные инструменты (браузер и его версия) и факты об окружении для манифеста |

Каждая сущность должна проходить проверку по
[схеме `entity`](../../../schemas/src/maruvan_schemas/json/entity-1.0.schema.json).
Обязательные поля: `id` (`maruvan_core.ids.new_id("ent")`), `project_id`, `kind` (одно из
`page`, `post`, `message`, `comment`, `media`, `file`, `folder`, `account`, `channel`,
`video`, `playlist`, `taxonomy`), `native_id`, `raw_ref` (`capture_id`, `artifact`,
`locator` — откуда в исходном слое взята сущность), `first_seen_capture_id`,
`last_seen_capture_id` и `content_hash`. URL в сущностях проходят через
`maruvan_core.warc.mask_url`.

С версии 0.4 у файла, который есть только в записи WARC, `file` равно `null`. Поиск и просмотрщик
файлов читают его оттуда, если `kind` — `file`, `raw_ref` называет файл WARC и запись (`offset:N` или
`WARC-Record-ID`), а `content_hash` — это `sha256:` и SHA-256 записанного тела.

### Что стратегия проверила

С API плагинов `0.3` стратегия может сказать, что она проверила, кроме того, что сохранила. Без этого
Maruvan показывает новое и изменённое, но никогда не показывает удалённое (FR-VER-05,
[ADR-0049](../../adr/0049-versions-and-deletions.md)). Стратегия сообщает только то, что видела;
выводы делает ядро, сравнивая снимки проекта.

```python
return RunOutput(
    entities=entities,
    checked=[
        {"kind": "file", "native_id": "pub/big.iso", "state": "present", "reason": "max_file_bytes"},
        {"kind": "file", "native_id": "pub/old.txt", "state": "gone", "reason": "404"},
    ],
    coverage={
        "complete": True,
        "checked": [
            {"kinds": ["file", "folder"], "of": "pub/", "by": "listing", "except": ["pub/private/"]}
        ],
    },
)
```

- Дайте строку `checked` для каждого объекта, который источник назвал, а вы не сохранили: `present`, если
  он есть, `same`, если источник подтвердил, что он не изменился после более раннего снимка (его называет
  `capture`), `gone`, если источник ответил, что
  его нет (`404`, `410`). Ответ, который ничего не доказывает, такой как `403`, `500` или таймаут,
  строки не получает.
- Назовите область в `coverage["checked"]`, только если прочитали её до конца. Известный объект
  этих видов, которого нет ни среди сущностей, ни в `checked`, считается удалённым. Ветви, которые
  прочитать не удалось, перечислите в `except`; список, который оборвал лимит, не называйте вовсе.
- `of` — `native_id` корня; объекты под ним находятся по `parent_id` или по началу `native_id`, если
  корень кончается на `/`. Без `of` область — весь адрес проекта. У `by: range` есть `from` и `to`,
  а объект N называется `of/N`.
- Если ни `native_id`, ни сущность не показывают, где лежит объект из `checked`, назовите его папку или
  страницу: `"parent": {"kind": "page", "native_id": "12"}`.
- Если из-за параметра проект читает только часть адреса, например несколько пространств имён вики,
  скажите об этом в области без `of`: `"only": {"namespaces": ["0", "14"]}`, каждое значение —
  строка. Удалённым может быть только то, что видели при том же или меньшем выборе. Если такой список
  не прочитан до конца, дайте область с `by: part`: она ничего не доказывает, но сообщает выбор.
- Если список источника не доказывает, что чего-то больше нет, потому что молча пропускает объекты,
  не заявляйте область, а спросите источник о каждом известном объекте, которого вы не нашли. Их отдаёт
  `ctx.previous.known()`: это то, что ваша стратегия видела по этому адресу не с большими правами, чем
  сейчас. Читайте его в отдельном потоке (`asyncio.to_thread`): сначала он может сравнивать прежние
  снимки. Если он выбросит `HistoryUnavailable`, продолжайте без него. Так работают `cms.wordpress.api`,
  `telegram.*` и `web.site.http`.
- `coverage["checked"]` может быть пустым списком: ни одна область не прочитана целиком, но `checked`
  называет всё известное, что не сохранено. Задайте `None`, если строки есть не обо всём; сами строки
  действуют и тогда.
- `checked` может быть генератором. Если строка или область неверна, запуск предупреждает, а снимок
  не показывает удалений.

### Инкрементальный снимок

При `maruvan run --incremental` стратегия с возможностью `incremental` не сохраняет снова то, что есть
в прежних снимках (FR-VER-02, FR-VER-08). Эти снимки находит раннер и проверяет, что они целы; если нет,
`ctx.previous.incremental` равно `False`, а снимок полный.

```python
earlier = {}
for capture_id, entity, whole in ctx.previous.saved(("file",)):  # сначала самая новая версия
    earlier.setdefault(entity["native_id"], (capture_id, entity, whole))
...
if whole and entity["extra"]["etag"] == listed.etag:
    checked.append(
        {"kind": "file", "native_id": native_id, "state": "same", "capture": capture_id,
         "title": listed.name, "size": listed.size}
    )
...
return RunOutput(
    entities=entities,
    checked=checked,
    parent_capture_id=ctx.previous.parent,
    mode=ctx.previous.mode,
)
```

- Сравнивайте только с самой новой версией объекта и только если её содержимое цело (`whole`): то, чего
  нет, что повреждено или обрезано, нужно сохранить снова.
- Сравнивайте то, что доказывает версию: контрольную сумму, ETag или размер вместе со временем изменения.
  Если источник этого не сообщает, объект прежним не считается. Добавьте путь, если `native_id`
  не меняется при переносе.
- Строке `same` нужен `capture`. `title`, `url`, `size`, `created_at` и `edited_at` — то, что источник
  говорит сейчас; с ними снимок можно читать и без более раннего.
- Папки и другие объекты без содержимого сохраняются в каждом снимке.
- Если версий может быть много, держите их на диске: у файловых стратегий для этого общий `Unchanged` из
  `maruvan_strategies/unchanged.py`, который переживает и продолжение снимка.
- Если списка у источника нет, о каждом объекте можно спросить, назвав известную версию: `web.site.http`
  посылает `If-None-Match` и `If-Modified-Since`, а при ответе 304 берёт содержимое прежнего снимка
  (`maruvan_strategies/site_unchanged.py`). Если это содержимое не читается, спросите ещё раз без них.
- Изменившийся объект с историей сохраняется целиком, чтобы никому не пришлось собирать его версии
  из нескольких снимков. Стратегии `wiki.*` сравнивают всё, что сущность говорит о странице, до запроса
  старых версий (`maruvan_strategies/wiki/unchanged.py`).
- Новый объект внутри неизменившегося, например вложение страницы, получает в `parent_id` идентификатор,
  который тот получил бы в этом снимке: `capture.ids.of(kind, native_id)`. Ядро найдёт его само. То же
  относится к `thread_id`, `reply_to_id`, `author.entity_id` и `attachments`.
- Если источник отдаёт всё одним списком, сравнивайте сущности: `cms.wordpress.api` строит их все
  и пропускает те, которые читатель не отличил бы от прежних
  (`maruvan_strategies/wordpress/unchanged.py`). То, что меняется само по себе, в сравнение не берите.
- Стратегия со своим параметром `incremental`, как `telegram.channel.mtproto`, решает по нему; раннер
  не просит у неё инкрементального снимка.

## Нормализатор

Нормализатор строит сущности законченного снимка заново из его исходных файлов для
[`maruvan normalize`](../reference/cli.md#maruvan-normalize) (FR-ENT-07,
[ADR-0036](../../adr/0036-normalizers.md)). Пишите его вместе со стратегией:

```python
class ExampleNormalizer:
    id = "example.forum"
    version = "1.0"
    plugin_api = "0.3"
    handles = frozenset({"example.forum"})  # ids of the strategies whose captures it reads

    def normalize(self, capture: CaptureReader) -> Iterator[dict[str, Any]]:
        for line, post in capture.rows("api/posts.jsonl"):
            native_id = str(post["id"])
            yield {
                "id": capture.ids.of("post", native_id),
                "project_id": capture.project_id,
                "kind": "post",
                "native_id": native_id,
                "raw_ref": capture.raw_ref("api/posts.jsonl", f"line:{line}"),
                # url, title, text, content_hash…
            }
```

`CaptureReader` (`maruvan_core.normalize`) даёт исходные файлы (`path`, `json`, `rows`,
`file_info`, `artifacts`), параметры (`options`) и манифест (`manifest`) снимка и временную
папку `tmp`. Правила:

- Результат зависит только от пакета: никаких запросов, текущего времени и случайных
  значений.
- Каждый идентификатор берётся из `capture.ids.of(kind, native_id)`, в том числе в ссылках
  между сущностями (`parent_id`, `media_ids`). Сущность получает тот же идентификатор, что
  в пакете, поэтому аннотации остаются при ней. Если у нескольких сущностей снимка один
  `native_id`, передайте их номер, начиная с 0, в `nth`.
- Отдавайте сущности в порядке снимка и не держите большой снимок в памяти.
- Повреждённый исходный файл — ошибка, а не более короткий список сущностей. `sound(name)`
  отдаёт путь к файлу, сверив его с SHA-256 из манифеста.

Стратегия, которая уже записала исходные файлы, может строить свои сущности тем же кодом,
и тогда они никогда не разойдутся:
`RunOutput(entities=ExampleNormalizer().normalize(CaptureReader.running(ctx, url)))`. Так
делают стратегии `wiki.*`, `telegram.*` и `cms.wordpress.api`. Стратегия, которая сохраняет
файлы, строит сущности по ходу снимка: второй проход по файлам WARC большого снимка слишком
дорог. Функции, которые собирают сущность, у неё общие с нормализатором (`s3/entities.py`).

Если исходный слой — WARC, записи в нём находит `WarcIndex` (`maruvan_core.warcindex`):

```python
with WarcIndex(capture) as index:
    listing = index.answer("https://example.org/api/files")  # after redirects
    if listing is not None and listing.ok:
        document = json.loads(index.body(listing))
```

Ответ, тело которого есть только в `data/files/` (`payload_policy: files-only`), выглядит так
же, как ответ с телом в WARC. Из нескольких записей одного адреса действует последняя:
возобновлённый снимок мог загрузить его дважды. Ищите нужные ответы, а не повторяйте обход:
иначе не прочитать снимок прежней версии, которая отправляла другие запросы. Имени копии
в `data/files/` в записи нет, его находит `SavedFiles`
(`maruvan_strategies/saved_files.py`).

В исходном слое должно быть всё, что говорят сущности. Что известно только в момент снимка,
например текст на экране или имя файла до замены недопустимых знаков, стратегия пишет
в небольшой файл JSON Lines в `data/raw/` со своим
[форматом](../concepts/capture-package.md): так делают `web.page.browser`, `import.mail`
и `import.google.takeout`. Если выпущенная версия стратегии этот файл не писала,
`capture.package_entities()` отдаёт сущности пакета, и нормализатор делает недостающие
строки из них.

## Ошибки и коды выхода

Выбрасывайте исключения из `maruvan_core.errors`; CLI сопоставляет их с кодами выхода:

| Исключение | Код выхода |
|---|---|
| `UsageError` | 2 `usage` — неверные параметры или выбор, который должен сделать пользователь |
| `AccessDenied` | 4 `needs_access` — нужен вход или доступ |
| `ConflictError` | 6 `conflict` |
| `Blocked` | 7 `blocked` — источник ограничивает частоту запросов или блокирует |
| `QuotaExceeded` | 7 `blocked` — исчерпана квота API (разновидность `Blocked`, класс `quota`) |
| `Unavailable` | 8 `unavailable` — удалено, не найдено, закрыто |
| `Unreachable` | 8 `unavailable` — нет соединения с сервером (класс `unreachable`) |
| `ConnectionLost` | 1 `error` — ответ оборвался или не пришёл вовремя (класс `network`) |
| `MaruvanError` | 1 `error` |

Ожидаемая ошибка (`MaruvanError` и её подклассы) отбрасывает новый снимок. `Blocked`, прерывание
или неожиданное исключение оставляет снимок `.partial` у стратегии с `resumable` для
следующего запуска. Если отказ пришёл на самый первый запрос, сохранять нечего: задайте
`nothing_saved` у ошибки `Blocked`. С остальными ожидаемыми ошибками наоборот: если ошибка случилась посреди
снимка, например завершился вход, источника больше нет или в списке отказано с HTTP 4xx, снимок остаётся,
когда стратегия задаёт у ошибки `nothing_saved = False`. Задавайте его каждой ошибке, которая выходит из `run`,
когда что-то уже сохранено.

Продолженный снимок остаётся при любой ошибке: сбой этого запуска ничего не говорит о том, что сохранил
предыдущий. Отбрасывает его только `Blocked` с `nothing_saved`, поэтому задавайте `nothing_saved` там, только
если ни один запуск ничего не сохранил.

`ctx.http` повторяет запрос, ответ на который оборвался, в том числе посреди тела, а затем
выбрасывает `ConnectionLost` или `Unreachable`, но никогда не ошибку httpx. С ними раннер тоже
оставляет снимок `.partial`, если только новый снимок не остался совсем без ответов. Стратегия
с другим протоколом выбрасывает их сама и задаёт их `nothing_saved`, как `storage.ftp` и `telegram.channel.mtproto`. Не
принимайте `ConnectionLost` за неверный адрес или параметр. Если один элемент из многих так и
не приходит целиком, пропустите его и продолжайте, иначе он остановит каждый запуск на том же
месте.

`WriteFailed` (`maruvan_core.writing`) означает, что файл снимка нельзя записать: диск полон или
путь слишком длинный. Это не `MaruvanError` и не `OSError`, чтобы никто не принял её за ошибку
одной страницы. Её выбрасывают рекордер, `ctx.http`, `package.save_file` и `package.move_file`.
Если стратегия сама пишет загрузку, как `storage.ftp`, открывайте её файл через
`package.writes.opened(path, "ab")`: он следит за диском и пропускает ошибки соединения. Пропускайте
`WriteFailed` дальше: поставьте `except WriteFailed: raise` перед
`except Exception`. Раннер завершит запуск ошибкой, даже если стратегия продолжит работу, но
элемент, который за это время отмечен как неудачный, пропадёт из продолженного снимка.

Для ответа 401, 403, 429 или 451 выбрасывайте то, что возвращает
`ctx.http.refusal(url, status)`: он отличает блокировку от отсутствия входа и советует прокси
там, где прокси поможет. Если API сам называет в ответе, какого права не хватает,
выбрасывайте `AccessDenied` с его словами.

## Стратегии с продолжением

Стратегия с возможностью `resumable` должна продолжать прерванный снимок:

1. Храните состояние в `package.tmp`, обычно в файле SQLite: `web.site.http` использует
   `frontier.sqlite`, `storage.ftp` — `ftp.sqlite`, `import.mail` — `mail.sqlite`.
2. Когда `ctx.resume` истинно, загрузите состояние и пропустите то, что уже сделано. Запуск
   могли убить между любыми двумя шагами, поэтому то, что относится к одному элементу,
   например его сущность и отметку о готовности, пишите одной транзакцией: иначе
   в продолженном снимке элемент окажется дважды.
3. Никогда не дописывайте в старый файл WARC. `ctx.start_warc` чинит последний файл
   и открывает новый со следующим порядковым номером.

Раннер продолжает снимок, только если идентификатор стратегии и параметры те же, что
в прерванном запуске. Когда `run` вернул результат и сущности записаны, раннер больше не
вызывает его для этого снимка: запуск, убитый после этого, только завершает пакет.

## Правила безопасности

Стратегии обеспечивают безопасность в коде (FR-AGT-07); см.
[Безопасность и этика](../concepts/safety-and-ethics.md):

- соблюдайте `network.per_host_rps`, `per_host_connections` и `robots_policy`, где они
  применимы, и задавайте `RunOutput.robots_policy`; выдерживайте паузы через `ctx.pace`,
  а не своим счётчиком, чтобы снимки, которые идут одновременно, делили скорость;
- не обходите входы, платный доступ, CAPTCHA и проверки на ботов: останавливайтесь
  с `AccessDenied` или `Blocked`;
- используйте только учётные данные из `ctx.credentials` тех видов, что объявлены в `permissions`;
- не пускайте секреты в WARC, сущности, логи и сообщения: пропускайте через `mask_url`
  каждый URL, который вы куда-либо кладёте.

## Детектор

Если ни один существующий детектор не распознаёт ваш ресурс, добавьте свой. Детектор
удовлетворяет протоколу `Detector`:

```python
from typing import ClassVar

from maruvan_core.detect import ProbeContext, make_candidate
from maruvan_core.plugin_api import ResourceCandidate


class FileDetector:
    id: ClassVar[str] = "file"
    priority: ClassVar[int] = 90      # higher runs first
    generic: ClassVar[bool] = False   # True only for fallbacks such as plain websites

    def match_url(self, url: str) -> float:
        """No network: 0 means not mine, 1.0 means the URL surely belongs to my platform."""
        ...

    async def probe(self, url: str, ctx: ProbeContext) -> list[ResourceCandidate]:
        response = await ctx.try_get(url, max_bytes=64 * 1024)
        if response is None or response.status >= 400:
            return []
        ...
        return [make_candidate("file", "file", response.url, confidence=0.95, title=name)]
```

- `match_url` должен быть дешёвым и работать без сети. Балл `1.0` вместе с найденными
  кандидатами делает распознавание исключительным: общие кандидаты страницы и сайта не
  добавляются.
- `probe` должен использовать `ctx` (`get`, `try_get`, `head`) и никогда — собственный
  HTTP-клиент. Контекст следит за общим бюджетом в 20 запросов и 15 секунд и кеширует
  ответы.
- Неудачная проба ничего не возвращает; она не должна ломать распознавание.

Настоящие детекторы лежат в `maruvan_strategies/detectors.py` и в подпакетах
(`wiki/detectors.py`, `ftp/detectors.py`, `s3/detectors.py`, `nextcloud/detectors.py`).

## Внешние инструменты

Стратегия может запускать проверенный инструмент как отдельную программу, а не
реализовывать его заново ([ADR-0009](../../adr/0009-external-tools.md)). Инструменты
с копилефтной лицензией всегда запускаются так ([ADR-0001](../../adr/0001-license.md)).
Адаптер — `maruvan_core.tools`:

1. Опишите инструмент через `ToolSpec`: имя, поддерживаемые версии (`">=1.0.8,<2"`), как
   узнать его версию, лицензию, домашнюю страницу, подсказку по установке и таблицу его
   кодов выхода. Зарегистрируйте его в группе точек входа `maruvan.tools`; встроенные
   описания лежат в `maruvan_strategies/external_tools.py`. Если Python-инструмент
   импортирует пакет, но не объявляет его в зависимостях, назовите этот пакет
   в `also_install`: `maruvan tools install` поставит его в окружение инструмента.
2. Назовите его в стратегии: `requires = ("tool:wparc",)` — для инструмента, без которого
   стратегия не может работать, или `optional_requires = ("tool:readpst",)` — для того,
   который она использует, если он есть.
3. Во время запуска `find_tool(spec)` ищет в папке управляемых инструментов, затем на
   `PATH`, и проверяет версию; `status.tool()` даёт `Tool`. `Tool.run` (async) или
   `run_sync` запускает его без оболочки, пишет его вывод в `data/logs/<tool>.log`
   с замаскированными секретами, сопоставляет коды выхода с ошибками, останавливает его
   при отмене и добавляет в `software` манифеста. `Tool.raw_dir(ctx)` — это
   `data/raw/<tool>/` для собственного вывода инструмента.

Инструмент может быть и образом контейнера (с версии 0.7, [ADR-0068](../../adr/0068-browsertrix.md)): укажите в `ToolSpec`
`image` (`ContainerImage`, репозиторий и digest его индекса) и `pinned`, его версию. Тогда `find_tool` ищет Docker или
Podman и этот образ, а `Tool.run_container` запускает его с папками, которые вы назвали, и больше ни с чем на
компьютере. Объявите возможность `needs_docker`. Настоящий пример — `maruvan_strategies/browsertrix/`; его тесты
используют поддельный движок из `tests/container_fixture.py`.

Maruvan никогда не устанавливает инструменты. Если обязательного инструмента нет,
стратегия недоступна в `describe`, а `maruvan run` завершается с кодом 4 и подсказкой по
установке. Настоящий пример — `maruvan_strategies/mail/readpst.py`. Тесты используют
поддельный инструмент из `tests/tool_fixture.py` и никогда — настоящий.

## Регистрация

Добавьте точки входа в `pyproject.toml` дистрибутива. Встроенные стратегии
регистрируются в `packages/maruvan-strategies/pyproject.toml`:

```toml
[project.entry-points."maruvan.strategies"]
"file.http" = "maruvan_strategies.file_http:FileHttp"

[project.entry-points."maruvan.detectors"]
file = "maruvan_strategies.detectors:FileDetector"

[project.entry-points."maruvan.normalizers"]
web_site = "maruvan_strategies.web_site_normalize:WebSiteNormalizer"
```

После `uv sync` (или `pip install` стороннего плагина) стратегия появляется в выводе:

```bash
uv run maruvan describe --json
```

Реестр пропускает с предупреждением класс, который не удаётся загрузить или у которого нет
обязательного атрибута. Если два дистрибутива регистрируют один и тот же идентификатор
стратегии, побеждает первый.

## Тестирование

Тестируйте стратегию целиком на локальном сервере, никогда — на настоящих сайтах.
Типичный тест пишет файл проекта, вызывает `run_project` и проверяет пакет:

```python
from http_server import serve
from maruvan_core.events import Emitter
from maruvan_core.runner import RunRequest, run_project


def test_download_creates_valid_package(tmp_path):
    with serve() as base_url:
        # write_project is a helper of the test module: it writes a project.yaml
        project = write_project(tmp_path, f"{base_url}/file.bin")
        result = run_project(
            RunRequest(path=project, storage_root=tmp_path / "storage",
                       events=Emitter(), http_backoff=0.0)
        )
    assert result.exit_code == 0
    # validate the bag, the manifest schema, WARC records, entities…
```

`tests/test_run_file_http.py` — полный пример.

Проверьте как минимум: код выхода, валидный пакет BagIt (`bagit`), `maruvan.json` по схеме
`manifest`, сущности по схеме `entity`, записи WARC, маскирование секретов и продолжение
после прерывания для стратегии с `resumable`. Фикстура в `tests/conftest.py` к тому же
проверяет каждый законченный снимок по `produces` его стратегии и то, что нормализатор
стратегии, если он есть, строит те же сущности заново. Локальные серверы и правила описаны на странице [Тестирование](testing.md).

## Документация

Когда стратегия работает:

1. Опишите `extra` в схеме стратегии в `maruvan-schemas`, а её сырые форматы — на странице
   [Пакет снимка](../concepts/capture-package.md#схемы-данных).
2. Заново сгенерируйте справку по стратегиям из кода:

   ```bash
   uv run python scripts/gen_strategy_reference.py
   ```

3. Добавьте или дополните страницу в [руководствах](../guides/README.md).
4. Добавьте стратегию в список источников в README и обновите
   [дорожную карту](../roadmap.md).
5. Если стратегия есть в каталоге, приведите её раздел в
   [`03-strategies.md`](../../03-strategies.md) в соответствие с тем, что построено.

Полный список проверок: [Документация](documentation.md#когда-вы-меняете-код).

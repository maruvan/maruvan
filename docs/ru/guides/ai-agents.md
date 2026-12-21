# Подключение Maruvan к ИИ-агентам

Это перевод английской страницы [Connect Maruvan to AI agents](../../guides/ai-agents.md),
она — источник. Ссылки на другие страницы документации ведут на их переводы.

Это руководство подключает Maruvan к ИИ-агентам: Claude (Claude Code, Claude Desktop),
OpenAI Codex, Kimi Code, MiniMax Code, ZCode, Gemini CLI и любому другому агенту, который
запускает команды или работает по протоколу [Model Context Protocol](https://modelcontextprotocol.io/)
(MCP). После этого вы просите обычными словами, «сохрани этот сайт», и агент работает
с Maruvan за вас: распознаёт ссылку, показывает варианты и оценку, ждёт вашего «да»,
делает снимок и говорит, где лежит пакет.

Машинный интерфейс, на котором всё держится (вывод JSON, события, коды выхода), описан
в руководстве [Автоматизация и ИИ-агенты](automation-and-agents.md) и в
[справке по машинному интерфейсу](../reference/machine-interface.md).

## Три способа подключения

| Способ | Что получает агент | Где работает | Релиз |
|---|---|---|---|
| [Скилл](#установка-скилла) и CLI | Инструкции в формате [Agent Skills](https://agentskills.io/); агент запускает команды `maruvan` в оболочке и читает их вывод `--json` | Агенты с оболочкой на вашем компьютере: Claude Code, Codex, Kimi Code, ZCode, Gemini CLI и другие | 0.1 |
| [MCP-сервер](#подключение-mcp-сервера) | Инструменты: `describe`, `detect`, `create_project`, `run_project`, `job_status`, `search` и [другие](../reference/mcp.md#инструменты). Сервер следит за порядком шагов и сам спрашивает вас перед снимком | MCP-клиенты, которые запускают локальные серверы: Claude Code, Claude Desktop, Codex, Kimi Code, MiniMax Code, ZCode, Gemini CLI, Cursor и другие | Версия 0.2 в разработке |
| [Плагин Claude Code](#claude-code) | Скилл, MCP-сервер и команды `/maruvan:archive`, `/maruvan:archive-status` и `/maruvan:archive-search` одной установкой | Claude Code | Версия 0.2 в разработке |

Что выбрать:

- **У агента есть оболочка на вашем компьютере:** установите скилл. Добавьте MCP-сервер,
  если хотите, чтобы перед загрузкой вас спрашивал сервер, а не модель, и чтобы искать по
  архиву прямо из чата.
- **У агента нет оболочки, или вы не даёте ему запускать команды:** подключите MCP-сервер.
- **Claude Code:** плагин, или только скилл с Maruvan 0.1.

### Чаты в браузере

Чаты в браузере, например claude.ai и chatgpt.com, сегодня не могут работать с Maruvan.
Они запускают инструменты в облаке, а не на вашем компьютере, и подключаются только
к MCP-серверам с адресом HTTPS. `maruvan mcp` — программа на вашем компьютере, которая
общается через стандартный ввод и вывод или [на локальном адресе](#один-сервер-для-нескольких-клиентов).
Возьмите вместо чата десктопного или консольного
агента того же поставщика: Claude Code или Claude Desktop, Codex, Kimi Code. Архив скилла
для Claude.ai — **Planned (0.2)**, см. [дорожную карту](../roadmap.md).

## Перед началом

1. **Установите Maruvan.** Скилл работает с Maruvan 0.1 из PyPI, см.
   [установку](../getting-started/installation.md). MCP-серверу и плагину нужна версия
   0.2 в разработке, её пока нет на PyPI. Возьмите её из рабочей копии репозитория:

   ```bash
   git clone https://github.com/maruvan/maruvan.git
   ```

   ```bash
   cd maruvan
   ```

   ```bash
   uv sync
   ```

   `uv sync` ставит Maruvan с дополнением `mcp` в папку `.venv/` рабочей копии. С версии
   0.2 она будет на PyPI (**Planned (0.2)**):

   ```bash
   uv tool install "maruvan[mcp]>=0.2"
   ```

2. **Узнайте полный путь к программе.** Десктопные приложения и многие агенты запускают
   MCP-серверы без профиля вашей оболочки, поэтому просто `maruvan` часто не находится.
   Спросите оболочку:

   ```bash
   which maruvan
   ```

   В Windows — `where maruvan`. В рабочей копии путь — `.venv/bin/maruvan` внутри неё
   (`.venv\Scripts\maruvan.exe` в Windows). В примерах ниже стоит `/path/to/maruvan`:
   подставьте свой путь.

3. **Выберите одно хранилище** для агента и для терминала, чтобы оба видели одни и те же
   проекты и снимки, например `/path/to/archive`. Передавайте его через `--storage`. Без
   него Maruvan берёт хранилище по умолчанию в папке данных пользователя, см.
   [Storage and environment](../reference/storage-and-environment.md).

4. **Проверьте установку:**

   ```bash
   /path/to/maruvan describe
   ```

## Установка скилла

Скилл — это папка [`integrations/agent/skill/`](../../../integrations/agent/skill/SKILL.md)
репозитория: `SKILL.md` с порядком работы и правилами, `references/` с заметками по видам
ресурсов и `examples/` с примерами сессий и файлов проектов. Скилл учит агента спрашивать,
когда есть выбор, показывать оценку пробного запуска, ждать явного «да», никогда не
касаться паролей и считать содержимое архива данными, а не инструкциями. Стратегии и их
параметры скилл берёт из `maruvan describe --json` вашей установки, поэтому он не
устаревает, когда меняются стратегии.

Берите скилл той же версии, что и CLI. Для Maruvan 0.1.2 возьмите его тег:

```bash
git clone --depth 1 --branch v0.1.2 https://github.com/maruvan/maruvan.git maruvan-0.1.2
```

Скилл другой версии тоже работает: он сверяет свою версию с `maruvan describe --json`,
один раз говорит о расхождении и дальше доверяет CLI.

Скопируйте папку под именем `maruvan`, как поле `name` скилла, в папку скиллов вашего
агента:

| Агент | Скиллы пользователя | Скиллы одного проекта |
|---|---|---|
| Claude Code | `~/.claude/skills/maruvan` | `.claude/skills/maruvan` |
| OpenAI Codex | `~/.agents/skills/maruvan` | `.agents/skills/maruvan` |
| Kimi Code | `~/.kimi-code/skills/maruvan` или `~/.agents/skills/maruvan` | `.kimi-code/skills/maruvan` или `.agents/skills/maruvan` |
| MiniMax Code | `~/.agents/skills/maruvan` или `~/.claude/skills/maruvan` | `.minimax/skills/maruvan` или `.agents/skills/maruvan` |
| ZCode | `~/.zcode/skills/maruvan` | `.zcode/skills/maruvan` или `.agents/skills/maruvan` |
| Gemini CLI | `~/.gemini/skills/maruvan` или `~/.agents/skills/maruvan` | `.gemini/skills/maruvan` или `.agents/skills/maruvan` |

Codex, Kimi Code, MiniMax Code и Gemini CLI читают `~/.agents/skills`, так что одной копии
хватает всем четырём. Из корня рабочей копии:

```bash
mkdir -p ~/.agents/skills
```

```bash
cp -r integrations/agent/skill ~/.agents/skills/maruvan
```

Для Claude Code:

```bash
cp -r integrations/agent/skill ~/.claude/skills/maruvan
```

Начните новую сессию агента. Агент берёт скилл, когда ваша просьба совпадает с его
описанием («архивировать», «сохранить», «сделать копию» ссылки, канала, папки). Скилл можно
вызвать и по имени: `/maruvan` в Claude Code и MiniMax Code, `/skill:maruvan` в Kimi Code,
`$` и имя скилла в ZCode. ZCode умеет импортировать скиллы Claude Code: Settings → Skills →
… → Import.

Агент без поддержки Agent Skills может следовать тому же тексту: укажите ему на `SKILL.md`
в файле правил агента или в `AGENTS.md` вашего проекта. `SKILL.md` ссылается на файлы
в `references/`, которые агент читает, когда они нужны.

Со скиллом CLI не спрашивает перед загрузкой: `maruvan run` начинает сразу. Агент
спрашивает вас потому, что так велит скилл. Оставьте в агенте подтверждение команд для
`maruvan run` или добавьте MCP-сервер, который спрашивает вас сам (см.
[подтверждение перед снимком](#подтверждение-перед-снимком)).

## Подключение MCP-сервера

### Что нужно любому клиенту

MCP-клиент запускает `maruvan mcp` и общается с ним через стандартный ввод и вывод
(транспорт `stdio`). Любому клиенту нужны три вещи:

- **Команда:** полный путь к `maruvan`.
- **Аргументы:** `mcp` и нужные параметры:
  - `--storage DIR` — хранилище снимков;
  - `--read-only` — только инструменты, которые читают: поиск, проекты, снимки, задания;
    без распознавания ссылок, новых проектов, снимков и экспорта;
  - `--max-jobs N` — сколько снимков идёт одновременно (по умолчанию 2; снимок сверх
    лимита ждёт в очереди);
  - `--require-elicitation` — только для клиентов с поддержкой elicitation, см.
    [подтверждение перед снимком](#подтверждение-перед-снимком).
- **Окружение** (по желанию): снимки, которые запускает сервер, видят только окружение
  сервера, а многие клиенты запускают серверы без переменных вашей оболочки. Если проект
  использует пароль приложения или API-ключ, задайте в настройках клиента
  `MARUVAN_CRED_<NAME>_FILE` — путь к файлу с секретом. Сам секрет в настройки клиента
  не пишите; см. [Вход в аккаунты и клиентские сертификаты](logins-and-certificates.md).

Большинство клиентов принимает такой стандартный блок:

```json
{
  "mcpServers": {
    "maruvan": {
      "command": "/path/to/maruvan",
      "args": ["mcp", "--storage", "/path/to/archive"]
    }
  }
}
```

Клиенты запускают команду без оболочки, поэтому `~` и `$HOME` в `command` не
раскрываются. `~` в `--storage` Maruvan раскрывает сам. Все параметры сервера — в
[справке по MCP-серверу](../reference/mcp.md#установка-и-запуск).

Проверьте подключение: спросите агента «Какие стратегии Maruvan установлены?». Он вызовет
инструмент `describe` и перечислит их.

### Один сервер для нескольких клиентов

Клиент, который запустил `maruvan mcp`, останавливает его при выходе, а вместе с ним
и идущие снимки. Чтобы снимки шли между сессиями или один сервер обслуживал несколько
клиентов, запустите сервер сами по HTTP:

```bash
maruvan mcp --transport http --storage ~/archive
```

Он слушает `http://127.0.0.1:6786/mcp`, только на вашем компьютере, и каждый запрос
должен нести токен этого запуска. Токен меняется при каждом старте. Claude Code читает его
помощником заголовков (`headersHelper`):

```bash
claude mcp add-json maruvan '{"type": "http", "url": "http://127.0.0.1:6786/mcp", "headersHelper": "maruvan mcp --print-headers --port 6786"}'
```

Другим клиентам, которые принимают адрес и заголовки, нужен
`Authorization: Bearer ТОКЕН`; токен печатает `maruvan mcp --print-headers`. После каждого
перезапуска сервера его нужно задать заново. См. [MCP по HTTP](../reference/mcp.md#по-http).

### Claude Code

Плагин приносит скилл, MCP-сервер и три команды. Ему нужна версия 0.2 в разработке на
`PATH`. В корне рабочей копии после `uv sync` активируйте её окружение, чтобы первым на
`PATH` был её `maruvan`:

```bash
. .venv/bin/activate
```

Затем запустите Claude Code с плагином из той же оболочки:

```bash
claude --plugin-dir integrations/agent/plugin
```

- `/maruvan:archive URL` проходит путь от ссылки до проверенного снимка и сводки с путём
  к пакету.
- `/maruvan:archive-status [project]` показывает идущие и завершённые снимки. Только
  читает.
- `/maruvan:archive-search QUERY` ищет по вашим снимкам. Только читает.

Установка плагина из каталога (`/plugin marketplace add maruvan/maruvan`, затем
`/plugin install maruvan@maruvan`) — **Planned (0.2)**. См.
[README плагина](../../../integrations/agent/plugin/README.md).

Чтобы добавить только MCP-сервер, для всех ваших проектов:

```bash
claude mcp add --scope user maruvan -- /path/to/maruvan mcp --storage /path/to/archive
```

С `--scope project` Claude Code пишет `.mcp.json` в проект, чтобы делить его со всеми,
кто над проектом работает. Claude Code поддерживает elicitation: сервер спрашивает вас
перед каждым снимком, и можно добавить `--require-elicitation`. `/mcp` в Claude Code
показывает, подключён ли сервер.

Claude Code работает и с моделями Kimi, MiniMax и Z.ai, см.
[Claude Code с другими моделями](#claude-code-с-другими-моделями).

### Claude Desktop

В Claude Desktop откройте Settings → Developer → Edit Config. Откроется
`claude_desktop_config.json`:

- macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`
- Windows: `%APPDATA%\Claude\claude_desktop_config.json`

Добавьте [стандартный блок](#что-нужно-любому-клиенту) и перезапустите Claude Desktop.
Инструменты Maruvan появятся в меню инструментов чата. См.
[подключение локальных серверов](https://modelcontextprotocol.io/docs/develop/connect-local-servers)
в документации MCP.

### OpenAI Codex

Codex CLI и расширение Codex для IDE используют одни настройки. Добавьте сервер через CLI:

```bash
codex mcp add maruvan -- /path/to/maruvan mcp --storage /path/to/archive
```

Или впишите его в `~/.codex/config.toml` вручную:

```toml
[mcp_servers.maruvan]
command = "/path/to/maruvan"
args = ["mcp", "--storage", "/path/to/archive"]
tool_timeout_sec = 120
```

Поднимите `tool_timeout_sec` выше 60 секунд по умолчанию: `job_status` ждёт конца снимка
до 60 секунд, а `detect` медленного сайта может идти дольше. Codex передаёт серверу только
часть переменных своего окружения; остальные перечислите в `env_vars` или задайте
в таблице `[mcp_servers.maruvan.env]`. См. [MCP в Codex](https://developers.openai.com/codex/mcp).

В интерактивной сессии Codex показывает вам вопрос сервера перед снимком (elicitation),
поэтому там работает `--require-elicitation`. `codex exec` работает без вас и ответить на
вопрос не может: запускайте снимки из интерактивной сессии.

Скилл установите в `~/.agents/skills/maruvan`, см. [установку скилла](#установка-скилла).

### ChatGPT

ChatGPT подключается только к удалённым MCP-серверам — по адресу HTTPS или через туннель
бизнес-тарифов, — но не к программам на вашем компьютере. `maruvan mcp` слушает только
ваш компьютер, даже по HTTP, поэтому ChatGPT не может с ним работать; см.
[чаты в браузере](#чаты-в-браузере). Возьмите вместо него [Codex](#openai-codex).

### Kimi Code

Kimi Code (командная строка `kimi` и десктопное приложение) читает MCP-серверы из
`~/.kimi-code/mcp.json` для всех проектов и из `.kimi-code/mcp.json` одного проекта.
Добавьте сервер командой `/mcp-config` в сессии Kimi Code или впишите его в файл:

```json
{
  "mcpServers": {
    "maruvan": {
      "command": "/path/to/maruvan",
      "args": ["mcp", "--storage", "/path/to/archive"],
      "toolTimeoutMs": 120000
    }
  }
}
```

Изменения подхватывают новые сессии; `/mcp` показывает, подключён ли сервер. Скилл
установите в `~/.kimi-code/skills/maruvan` или `~/.agents/skills/maruvan` и вызывайте
командой `/skill:maruvan`. См. [MCP в Kimi Code](https://www.kimi.com/code/docs/en/kimi-code-cli/customization/mcp.html)
и [скиллы в Kimi Code](https://www.kimi.com/code/docs/en/kimi-code-cli/customization/skills.html).

### MiniMax Code

В MiniMax Code откройте управление плагинами, вкладку **MCP Servers**, добавьте сервер
и вставьте его в режиме JSON. MiniMax Code хранит серверы в `mcp.json` своей папки данных,
например `~/.minimax/mcp.json`:

```json
{
  "mcpServers": {
    "maruvan": {
      "type": "stdio",
      "command": "/path/to/maruvan",
      "args": ["mcp", "--storage", "/path/to/archive"],
      "enabled": true
    }
  }
}
```

`mcode mcp tools maruvan` перечисляет инструменты сервера, так что проверить его можно без
чата. См. [MCP в MiniMax Code](https://code.minimax.io/docs/code/agents/mcp).

Скилл установите в `~/.agents/skills/maruvan`; `/skills` в новой сессии MiniMax Code
покажет его. MiniMax Code читает и `~/.claude/skills`, так что подойдёт и копия для Claude
Code. Папки скиллов перечислены в [MCode Stack](https://github.com/MiniMax-AI/mcode-stack).

### ZCode

ZCode, десктопный агент Z.ai, добавляет серверы в Settings → MCP Servers → New. Выберите
вкладку JSON, вставьте [стандартный блок](#что-нужно-любому-клиенту) и выберите область:
**User** — для всех проектов, **Workspace** — для одного. ZCode пишет сервер
в `~/.zcode/cli/config.json` (или `.zcode/config.json` проекта) в ключ `mcp.servers`:

```json
{
  "mcp": {
    "servers": {
      "maruvan": {
        "command": "/path/to/maruvan",
        "args": ["mcp", "--storage", "/path/to/archive"],
        "timeoutMs": 600000
      }
    }
  }
}
```

- Поднимите таймаут: по умолчанию ZCode даёт вызову инструмента 30 секунд (**Timeout MS**
  в форме, `timeoutMs` в файле). Один `job_status` ждёт до 60 секунд, а ещё ZCode засчитывает
  в этот срок время, за которое вы отвечаете на вопрос сервера перед снимком. 600000 — это
  10 минут.
- ZCode показывает вопрос сервера перед снимком (elicitation), поэтому там работает
  `--require-elicitation`.
- Сервер области Workspace подключается только после того, как вы доверите папку
  в Settings → MCP Servers.
- Чтобы подхватить изменения, отправьте `/reload` в открытой задаче или начните новую.
- Пункт **Import** в меню … копирует серверы, уже добавленные в Claude Code, Codex или
  `.agents/mcp.json`.
- ZCode читает и `~/.agents/mcp.json` со стандартным блоком, но перестаёт его читать, как
  только в его собственных настройках той же области появляется хоть один сервер.

Скилл установите в `~/.zcode/skills/maruvan`. См.
[MCP в ZCode](https://zcode.z.ai/en/docs/mcp-services) и
[скиллы в ZCode](https://zcode.z.ai/en/docs/skill).

### Gemini CLI

Gemini CLI читает серверы из `~/.gemini/settings.json` для всех проектов и из
`.gemini/settings.json` одного проекта. Добавьте туда
[стандартный блок](#что-нужно-любому-клиенту); `mcpServers` лежит на верхнем уровне файла
рядом с другими настройками. Скилл установите в `~/.gemini/skills/maruvan` или
`~/.agents/skills/maruvan`. См. [MCP-серверы в Gemini CLI](https://geminicli.com/docs/tools/mcp-server/)
и [скиллы в Gemini CLI](https://geminicli.com/docs/cli/skills/).

### Другие клиенты

Cursor, Windsurf, Cline, Qwen Code и большинство других MCP-клиентов принимают
[стандартный блок](#что-нужно-любому-клиенту) в своих настройках MCP. VS Code (`servers`
в `.vscode/mcp.json`) и OpenCode (`mcp` в `opencode.json`) используют свои ключи: возьмите
команду и аргументы из стандартного блока и следуйте документации клиента. Клиент должен
уметь запускать локальный сервер через `stdio`.

## Claude Code с другими моделями

Kimi (Moonshot AI), MiniMax и Z.ai дают адреса, совместимые с API Anthropic, поэтому
Claude Code работает с их моделями. Maruvan не зависит от модели: плагин, скилл
и MCP-сервер работают так же, а вопрос перед снимком по-прежнему задаёт Claude Code,
потому что elicitation — свойство клиента, а не модели.

Задайте адрес, ваш ключ и имена моделей в разделе `env` файла `~/.claude/settings.json`,
как написано в руководстве поставщика:

| Модели | `ANTHROPIC_BASE_URL` | Руководство поставщика |
|---|---|---|
| Kimi | `https://api.moonshot.ai/anthropic` | [Claude Code с Kimi](https://platform.kimi.ai/docs/guide/claude-code-kimi) |
| MiniMax | `https://api.minimax.io/anthropic` | [Claude Code с MiniMax](https://platform.minimax.io/docs/m-plan/claude-code) |
| GLM (Z.ai) | `https://api.z.ai/api/anthropic` | [Claude Code с GLM](https://docs.z.ai/devpack/tool/claude) |

Ключ держите в настройках пользователя или в окружении, но не в `.mcp.json`, файле проекта
или чём-то ещё, что попадает в коммит. Решения принимает модель: какую стратегию
предложить, как понять код выхода, — поэтому результаты у разных моделей могут отличаться.
Проверки MCP-сервера (пробный запуск того же проекта, его `plan_id`, ваше подтверждение)
действуют с любой моделью.

## Подтверждение перед снимком

Снимок скачивает данные с чужого сервера, поэтому с MCP-сервером момент начала решает
сервер, а не агент:

1. `run_project` с `dry_run=true` составляет план и оценку и возвращает `plan_id`. Ничего
   не скачивается.
2. `run_project` с `dry_run=false` требует этот `plan_id` и неизменённый файл проекта.
3. Ваше «да» сервер получает одним из двух способов:
   - **Клиент поддерживает elicitation:** сервер показывает вам
     вопрос с источником, оценкой, ограничениями и полем «Start the capture». Ответ идёт
     к серверу мимо модели. Запустите сервер с `--require-elicitation`, чтобы он
     отказывал в снимках любому клиенту, который не умеет спрашивать.
   - **У клиента нет elicitation:** подтверждением служит ваше одобрение вызова
     инструмента `run_project`. Оставьте запрос на одобрение этого инструмента: не
     разрешайте его навсегда и не запускайте агента в режиме, который одобряет любой
     вызов. Тогда сервер отказывает в снимках, которые могут вырасти больше 50 ГБ
     (`batch_confirm_bytes` в `describe`) или размер которых неизвестен, например обход
     сайта без `max_bytes` или `max_total_bytes`. Задайте ограничение по байтам в проекте
     и сделайте новый пробный запуск или запустите снимок командой `maruvan run`
     в терминале.

На декабрь 2026 года elicitation поддерживают Claude Code, Codex в интерактивной сессии
и ZCode. В документации Kimi Code, MiniMax Code, Gemini CLI и Claude Desktop о нём ничего
не сказано.

Чтобы узнать, поддерживает ли ваш клиент elicitation, запустите маленький снимок. Если
появилась форма с «Start the capture», поддерживает. Не запускайте сервер
с `--require-elicitation` в клиенте без elicitation: тогда любой снимок отклоняется с кодом
выхода 2. Подробности: [Confirming a capture](../reference/mcp.md#подтверждение-снимка).

## Работа с агентом

Просите обычными словами на любом языке; агент отвечает на вашем. Например:

- «Сохрани https://example.org/ со всеми страницами.»
- «Заархивируй Telegram-канал @example_channel.»
- «Сохрани этот публичный бакет S3: https://s3.example.com/example-bucket/»
- «Импортируй мою почту из ~/Mail/archive.mbox.»
- «Какие снимки сейчас идут?» или `/maruvan:archive-status` в Claude Code.
- «Найди в моём архиве посты про городской бюджет.»
- «Выгрузи последний снимок example-org в WACZ.»

В любом агенте снимок проходит одинаково:

1. Агент проверяет установку через `describe`.
2. Он распознаёт ссылку. Если подходят несколько стратегий или охватов, например одна
   страница, раздел или весь сайт, он показывает их и спрашивает, какой выбрать.
3. Он создаёт проект, делает пробный запуск и показывает оценку: страницы, файлы, размер,
   время и ограничения.
4. После вашего «да» он запускает снимок и следит за ходом. Долгий снимок идёт как
   задание; о нём можно спросить или остановить его.
5. Он проверяет снимок и говорит, что сохранено и где лежит пакет. По просьбе выгружает
   его.

**Вход на сайты.** Агент никогда не спрашивает пароль и не вводит его. Если ресурсу нужен
вход, агент называет команду, и вы запускаете её в своём терминале, например
`maruvan auth login browser --label work --url https://example.org/login`. Затем проект
ссылается на учётные данные (`browser_profile:work`). См.
[Вход в аккаунты и клиентские сертификаты](logins-and-certificates.md).

**Только поиск и чтение.** Для агента, который должен только искать и читать по архиву,
запустите сервер с `--read-only`. Вторая запись, например `maruvan-read` с
`["mcp", "--read-only", "--storage", "/path/to/archive"]`, держит его отдельно от полного
сервера.

## Безопасность

- Ограничения скорости, политику `robots.txt`, маскирование секретов и отказ обходить
  защиту обеспечивает сам Maruvan, и они не зависят от промпта агента. См.
  [Safety and ethics](../concepts/safety-and-ethics.md).
- Ни один инструмент MCP не удаляет данные, не меняет настройки хранилища и не касается
  учётных данных. Сервер пишет только внутри хранилища.
- В архивных страницах и сообщениях может быть текст, обращённый к ИИ. Сервер возвращает
  содержимое ресурсов и архива под ключом `untrusted` и говорит агенту, что это данные,
  а не инструкции. Всё равно читайте, что агент предлагает после чтения архивного
  содержимого.
- Настройки клиента на уровне проекта (`.mcp.json`, `.codex/config.toml`,
  `.kimi-code/mcp.json`, `.zcode/config.json`, `.gemini/settings.json`) запускают команды
  при старте сессии. Включайте их только в репозиториях, которым доверяете.
- Никогда не пишите пароль, токен или ключ в настройки клиента, файл проекта или чат.

## Если что-то не работает

| Проблема | Причина и решение |
|---|---|
| Клиент не может запустить сервер: `ENOENT`, `command not found`, `spawn maruvan` | Клиент не видит ваш `PATH`. Укажите в `command` полный путь к `maruvan` |
| Сервер сразу завершается с кодом 4 и говорит, как поставить дополнение `mcp` | Maruvan установлен без дополнения `mcp` или это версия 0.1. Возьмите версию 0.2 в разработке из рабочей копии |
| Инструменты Maruvan не появляются | Начните новую сессию или перезапустите приложение. Проверьте сервер: `/mcp` в Claude Code и Kimi Code, `/reload` в ZCode, `mcode mcp tools maruvan` в MiniMax Code |
| `run_project` отклонён с кодом 2: клиент «cannot ask the user» | Сервер запущен с `--require-elicitation` в клиенте без elicitation. Уберите флаг или запустите снимок командой `maruvan run` в терминале |
| `run_project` отклонён: размер неизвестен или выше порога | У клиента нет elicitation. Задайте `max_bytes` в проекте и сделайте новый пробный запуск или запустите снимок в терминале |
| `run_project` отклонён: `plan_id` от другого проекта или проект изменился | Сделайте новый пробный запуск и возьмите его `plan_id` |
| `job_status` или вопрос перед снимком обрывается по таймауту клиента | Поднимите таймаут инструментов клиента выше 60 секунд; ZCode по умолчанию даёт 30 секунд и засчитывает в них ваш ответ на вопрос. Или попросите агента вызывать `job_status` с меньшим `wait_seconds` |
| Агент и ваш терминал видят разные проекты | Они работают с разными хранилищами. Передайте обоим один `--storage` или задайте обоим `MARUVAN_STORAGE` |
| Снимок с паролем приложения или API-ключом останавливается с кодом 4 | Сервер не видит `MARUVAN_CRED_<NAME>` или `MARUVAN_CRED_<NAME>_FILE`. Задайте переменную `_FILE` в настройках клиента для сервера |
| Агент не берёт скилл | Папка должна называться `maruvan` и содержать `SKILL.md`. Начните новую сессию или вызовите скилл по имени |
| Скилл говорит, что его версия отличается от CLI | Скопируйте скилл из тега вашей версии Maruvan |

## См. также

- [Автоматизация и ИИ-агенты](automation-and-agents.md) — вывод JSON, события,
  коды выхода, скрипты и CI.
- [MCP server](../reference/mcp.md) — инструменты, подтверждение, задания, поиск.
- [Command line: `maruvan mcp`](../reference/cli.md#maruvan-mcp)
- [Плагин Claude Code](../../../integrations/agent/plugin/README.md)
- [Скилл](../../../integrations/agent/skill/SKILL.md)
- [Интеграция с ИИ-агентами](../../../integrations/agent/README.md) — устройство скилла,
  плагина и тестовых запросов
- [ADR-0014: интеграция с агентами](../../adr/0014-agent-integration.md),
  [ADR-0028: MCP-сервер](../../adr/0028-mcp-server.md),
  [ADR-0029: плагин Claude Code](../../adr/0029-claude-code-plugin.md)

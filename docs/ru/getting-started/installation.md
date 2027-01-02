# Установка

Это перевод английской страницы [Installation](../../getting-started/installation.md), она —
источник. Ссылки на другие страницы документации ведут на их переводы.

Maruvan — программа на Python. Она работает в macOS, Linux и Windows, и ей нужен
**Python 3.12 или новее**.

## Установка из PyPI

Установите команду `maruvan` через [uv](https://docs.astral.sh/uv/). Он держит её
в собственном окружении:

```bash
uv tool install maruvan
```

[pipx](https://pipx.pypa.io/) делает то же самое:

```bash
pipx install maruvan
```

Или установите её через pip в своё виртуальное окружение:

```bash
pip install maruvan
```

Когда понадобятся запись в браузере и Telegram через аккаунт, добавьте дополнения:

```bash
uv tool install "maruvan[browser,telegram]"
```

Дополнение `mcp` добавляет [MCP-сервер](../reference/mcp.md) для ИИ-агентов (с версии 0.2),
дополнение `view` — [просмотр сохранённых сайтов](#необязательно-просмотр-сохранённых-сайтов)
(с версии 0.3).

Проверьте, что всё работает:

```bash
maruvan describe
```

## Установка из рабочей копии

Получите исходный код:

```bash
git clone https://github.com/maruvan/maruvan.git
```

```bash
cd maruvan
```

Установите команду `maruvan` со всеми пакетами рабочего пространства в текущее окружение
Python. Виртуальное окружение держит её отдельно от системного Python:

```bash
python3 -m venv .venv && . .venv/bin/activate
```

```bash
pip install .
```

Проверьте, что всё работает:

```bash
maruvan version
```

```bash
maruvan describe
```

`maruvan describe` перечисляет установленные стратегии. Все 19 встроенных стратегий входят
в базовую установку. Стратегиям `web.page.browser` и `web.site.browser` нужна необязательная поддержка браузера
(см. ниже), стратегии `telegram.channel.mtproto` —
[библиотека Telegram](#необязательно-telegram-через-аккаунт); стратегиям `import.mail` для
файлов PST, `cms.wordpress.*` и `cloud.yandex_disk.public` нужны
[внешние инструменты](#внешние-инструменты).

## Работа из рабочей копии для разработки

С [uv](https://docs.astral.sh/uv/) ничего не нужно устанавливать в своё окружение.
`uv sync` создаёт `.venv/` с Maruvan, инструментами разработки и Playwright:

```bash
uv sync
```

```bash
uv run maruvan --help
```

Остальная настройка для разработчиков описана в разделе [Разработка](../development/README.md).

## Необязательно: запись в браузере

Стратегии `web.page.browser` и `web.site.browser` и `maruvan auth login browser` управляют настоящим браузером
через [Playwright](https://playwright.dev/python/). Установите его с дополнением `browser`:

```bash
uv tool install "maruvan[browser]"
```

В окружении pip используйте `pip install "maruvan[browser]"`.

Maruvan берёт уже установленный браузер: сначала Google Chrome, затем Microsoft Edge.
Сам он никогда не скачивает браузер. Если нет ни Chrome, ни Edge, один раз скачайте
Chromium для Playwright:

```bash
python -m playwright install chromium
```

В рабочей копии, подготовленной `uv sync`, Playwright уже установлен как зависимость для
разработки.

## Необязательно: просмотр сохранённых сайтов

`maruvan view` показывает сохранённый сайт как сайт с помощью
[ReplayWeb.page](https://replayweb.page) (с версии 0.3). Установите его с дополнением `view`:

```bash
uv tool install "maruvan[view]"
```

Дополнение ставит пакет `maruvan-replay`: ReplayWeb.page в том виде, в каком его публикуют
авторы, под AGPL-3.0-or-later. Остальные пакеты Maruvan остаются под MIT OR Apache-2.0. Другие
снимки открываются в `maruvan view` и без дополнения. В рабочей копии, подготовленной
`uv sync`, оно уже установлено.

## Необязательно: Telegram через аккаунт

`telegram.channel.mtproto` и `maruvan auth login telegram` работают с Telegram через
[Telethon](https://codeberg.org/Lonami/Telethon) (MIT). Установите его с дополнением
`telegram`:

```bash
uv tool install "maruvan[telegram]"
```

В рабочей копии, подготовленной `uv sync`, Telethon уже установлен как зависимость для
разработки. Как войти, см. в руководстве
[Telegram](../guides/telegram.md#через-ваш-аккаунт-telegramchannelmtproto).

## Необязательно: почтовые файлы PST

`import.mail` сам читает mbox, EML, EMLX и Maildir. Файлы Outlook PST и OST он читает
через `readpst` из libpst (GPL-2.0, запускается как отдельная программа). Установите его
менеджером пакетов, чтобы он был на `PATH`:

```bash
brew install libpst
```

```bash
sudo apt install pst-utils
```

```bash
sudo dnf install libpst
```

## Внешние инструменты

Некоторые стратегии запускают другие программы как отдельные процессы:

| Инструмент | Лицензия | Кто использует | Установка |
|---|---|---|---|
| `readpst` | GPL-2.0-or-later | `import.mail` для файлов PST и OST | см. [выше](#необязательно-почтовые-файлы-pst) |
| `wparc` | MIT | `cms.wordpress.api`, `cms.wordpress.hybrid` | `uv tool install wparc==1.0.10` или `pipx install wparc==1.0.10` |
| `ydiskarc` | MIT | `cloud.yandex_disk.public` | `uv tool install ydiskarc==1.1.0 --with tqdm` или `pipx install ydiskarc==1.1.0` и `pipx inject ydiskarc tqdm` |
| `browsertrix-crawler` | AGPL-3.0-or-later | `web.site.browsertrix` | Docker или Podman, затем `maruvan tools install browsertrix-crawler`, см. [руководство](../guides/websites.md#обход-большого-сайта-через-browsertrix-crawler-websitebrowsertrix) |

Посмотрите, какие инструменты установлены, их версии и какие стратегии их используют:

```bash
maruvan tools status
```

Maruvan никогда не устанавливает инструмент сам: вывод говорит, как установить
недостающий, а `maruvan tools install wparc` (или `ydiskarc`) устанавливает Python-инструмент
в папку управляемых инструментов, когда вы попросите, после подтверждения. Сначала он ищет
в этой папке, затем на `PATH`; см.
[Хранилище и окружение](../reference/storage-and-environment.md#папка-инструментов).

## Необязательно: скилл агента

Чтобы Claude Code архивировал по просьбе, сказанной обычными словами, скопируйте скилл
агента из рабочей копии в свою папку скиллов:

```bash
cp -r integrations/agent/skill ~/.claude/skills/maruvan
```

См. [Автоматизация и ИИ-агенты](../guides/automation-and-agents.md#скилл-агента). Папки
скиллов других агентов (Codex, Kimi Code, ZCode, Gemini CLI) и MCP-сервер описаны
в руководстве [Подключение Maruvan к ИИ-агентам](../guides/ai-agents.md).

## Где Maruvan хранит данные

Снимки попадают в папку хранилища:

| ОС | Папка хранилища по умолчанию |
|---|---|
| macOS | `~/Library/Application Support/maruvan/storage` |
| Linux | `~/.local/share/maruvan/storage` |
| Windows | `%LOCALAPPDATA%\maruvan\storage` |

Выберите другую папку командой `maruvan storage use DIR` (с версии 0.2), через
`--storage DIR` или переменную окружения `MARUVAN_STORAGE`. `maruvan storage move DIR`
переносит хранилище позже, в том числе на другой диск.
Подробности: [Хранилище и окружение](../reference/storage-and-environment.md).

## Дальше

Сохраните свой первый ресурс: [Быстрый старт](quickstart.md).

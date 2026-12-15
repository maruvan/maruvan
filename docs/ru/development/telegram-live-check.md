# Проверка Telegram на настоящем аккаунте

Это перевод английской страницы
[Telegram check on a real account](../../development/telegram-live-check.md), она — источник.
Ссылки на другие страницы документации ведут на их переводы.

`telegram.channel.mtproto` тестируется на имитации Telegram (`tests/telegram_fake.py`).
Эта страница — ручная проверка на настоящих серверах Telegram, которую требует приёмочный
сценарий AC-08. Релиз 0.1 выходит без неё, потому что my.telegram.org в то время не выдавал
API-ключи ([ADR-0025](../../adr/0025-telegram-live-check-after-0-1-0.md)).

Проверка охватывает четыре вещи:

- вход из терминала с кодом и паролем 2FA;
- сохранение канала с комментариями;
- обработку FloodWait;
- выход, который завершает сессию на стороне Telegram.

Настоящий FloodWait нельзя вызвать намеренно без риска для аккаунта, поэтому его покрывают
автоматические тесты с поддельным клиентом (шаг 5).

## 0. Подготовка

- **Тестовый аккаунт.** Используйте аккаунт с отдельным номером телефона, а не личный.
  Telegram может ограничить или заблокировать аккаунты, которые много читают через API.
- **API-ключи.** Нужны `api_id` и `api_hash` с my.telegram.org. Для официальных сборок это
  приложение проекта, зарегистрированное на номер телефона, которым распоряжается проект
  ([ADR-0003](../../adr/0003-telegram-client.md)). Никогда не вставляйте ключи, номер
  телефона и коды в чат, в файл проекта или в аргументы команды.
- **Тестовый канал.** Лучше всего — свой канал со связанной группой обсуждения, 5–10
  постами, несколькими комментариями и одним документом, чтобы проверка не читала
  чужих данных.
- **CLI с Telethon.** Из PyPI:

  ```bash
  uv tool install "maruvan[telegram]"
  ```

  Или из рабочей копии `main`. Корневой проект ставит четыре пакета из их папок; Telethon
  добавляется вручную:

  ```bash
  pip install . "telethon>=1.40,<2"
  ```

  `maruvan version` должна показать проверяемую версию.
- **Отдельное хранилище:**

  ```bash
  export MARUVAN_STORAGE=~/maruvan-ac08
  ```

## 1. Вход

```bash
maruvan auth login telegram --label test
```

Команда спрашивает `api_id` и `api_hash` (хеш не виден при вводе), затем номер телефона,
код, который присылает Telegram, и пароль 2FA. Вместо того чтобы вводить ключи, можно
задать `MARUVAN_TG_API_ID` и `MARUVAN_TG_API_HASH` в своей оболочке.

Проверьте:

```bash
maruvan auth list --json
```

- Список показывает `telegram:test`.
- Папку из её поля `path` можете читать только вы: `ls -ld PATH` показывает `drwx------`.

## 2. Файл проекта

```bash
maruvan detect https://t.me/CHANNEL --json
```

```bash
maruvan project new https://t.me/CHANNEL --strategy telegram.channel.mtproto --name ac08 -o ac08.yaml --set comments=true --set max_messages=300 --json
```

Добавьте вход на верхний уровень `ac08.yaml`:

```yaml
credentials: [telegram:test]
```

```bash
maruvan project validate ac08.yaml --json
```

## 3. Пробный запуск и снимок

```bash
maruvan run ac08.yaml --dry-run
```

План показывает название канала, оценку и предупреждения об аккаунте и условиях
использования API Telegram.

```bash
maruvan run ac08.yaml --progress json 2> ac08-events.jsonl
```

Код выхода (`echo $?`) — 0, или 3, если большие медиафайлы пропущены.

## 4. Проверка снимка

```bash
maruvan verify ac08 --json
```

`valid` равно `true`.

```bash
maruvan captures show ac08 --json
```

Счётчики `stats` показывают больше нуля сообщений и комментариев.

```bash
maruvan export ac08 --format html -o ac08-view
```

`ac08-view/index.html` показывает посты с их комментариями и документ.

```bash
find ~/maruvan-ac08 -name "*.session"
```

Команда ничего не находит: сессия никогда не попадает в снимок.

По желанию: остановите запуск канала побольше через Ctrl+C и запустите ту же команду снова.
Она продолжит с того места, где остановилась.

## 5. FloodWait

Из рабочей копии репозитория:

```bash
uv run pytest tests/test_telegram_mtproto.py -k floodwait
```

Если в `ac08-events.jsonl` есть событие `wait` (`grep '"wait"' ac08-events.jsonl`),
запишите, сколько секунд оно длилось и продолжилось ли задание. Не пытайтесь вызвать
FloodWait, например через `batch_delay: 0`.

## 6. Выход

```bash
maruvan auth logout telegram:test
```

Проверьте:

- В приложении Telegram, в Settings → Devices, сессии Maruvan больше нет.
- `maruvan auth list --json` больше не показывает `telegram:test`.
- Папка из шага 1 удалена.

## 7. Запись результата

Запишите:

- дату, `maruvan version` и операционную систему;
- код выхода каждого шага;
- число сообщений и комментариев;
- сработал ли выход.

Не записывайте номер телефона, ключи, коды и содержимое канала. Результат попадает
в [ADR-0025](../../adr/0025-telegram-live-check-after-0-1-0.md) и в
[дорожную карту](../roadmap.md); найденные ошибки исправляются в релизе 0.1.x.

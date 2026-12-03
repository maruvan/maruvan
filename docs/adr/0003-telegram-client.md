# ADR-0003. Клиент Telegram: Telethon за абстракцией

- Статус: Принято
- Дата: 2026-11-27
- Связанные требования: FR-AUTH-06, FR-STR-12, стратегия `telegram.channel.mtproto`

## Контекст

Стратегии `telegram.channel.mtproto` нужен клиент MTProto. Кандидаты:

| Кандидат | Состояние |
|---|---|
| Telethon (MIT, чистый Python) | 21 февраля 2026 года репозиторий на GitHub архивирован, разработка перенесена на Codeberg. v1 в режиме поддержки, но слои API продолжают обновляться |
| TDLib (BSL-1.0, C++) | Официальная библиотека Telegram. Нужны сборка под три ОС и Python-обёртка |
| Форки Pyrogram | Экосистема разрозненная, подробно не рассматривались |

Для приложений, распространяемых пользователям, Telegram требует:

- у каждого приложения должен быть собственный api_id; к одному номеру телефона
  привязывается один api_id;
- тестовый api_id из открытого кода не годится: на сервере он ограничен и даёт
  пользователям ошибку `API_ID_PUBLISHED_FLOOD`;
- приложение сообщает пользователям, что использует Telegram API;
- выявленные нарушения нужно исправить за 10 дней, иначе доступ к API прекращается;
- использование API подчиняется также условиям Telegram о лицензировании контента
  и скрейпинге для ИИ (Terms of Service for Content Licensing and AI Scraping).

## Решение

1. **Клиент — Telethon v1** из PyPI (`telethon`, исходный код на codeberg.org/Lonami/Telethon)
   с фиксированной версией в lock-файле.
2. **Весь доступ к Telegram идёт через интерфейс `TelegramClientPort`.** Код стратегии
   не импортирует Telethon напрямую. Адаптер TDLib — резерв. Его делают, если Telethon
   больше 3 месяцев не получает обновления слоёв при выходе новых слоёв Telegram
   или при критической поломке.
3. **api_id:**
   - проект регистрирует собственное приложение на my.telegram.org на номер телефона,
     который контролирует проект;
   - api_id и api_hash проекта подставляются в официальные сборки при сборке
     из секретов CI и не хранятся в репозитории;
   - сборки из исходников и форки используют собственные ключи: поле в настройках
     «Свой api_id / api_hash» или переменные `MARUVAN_TG_API_ID` и `MARUVAN_TG_API_HASH`.
     Это описывается в руководстве разработчика;
   - при регистрации указывается контактный адрес проекта, чтобы получать
     уведомления Telegram о нарушениях.
4. **Соответствие условиям:**
   - экран входа в Telegram и «О программе» сообщают, что Maruvan использует Telegram API;
   - до релиза 0.1 нужна юридическая оценка того, как условия о лицензировании контента
     и скрейпинге для ИИ применяются к архивированию пользователем доступных
     ему каналов.
5. **Ограничение частоты.** Ответ FloodWait любой реализации приводится к единому
   исключению `RateLimited(seconds)` и состоянию задания `waiting`
   ([каталог стратегий, 1.6](../03-strategies.md#16-telegramchannelmtproto--telegram-с-аккаунтом)).

Эскиз интерфейса:

```python
class TelegramClientPort(Protocol):
    async def connect(self, session: "SessionRef") -> None: ...
    async def login(self, phone: str, ask: "UserPrompt") -> "SessionRef":
        """Код и пароль 2FA запрашиваются через ask → состояние awaiting_input."""
    async def logout(self) -> None:
        """Завершает сессию на стороне Telegram."""
    async def resolve(self, ref: str) -> "ChatInfo":
        """@name, t.me/name, t.me/c/<id>, t.me/+<hash>."""
    async def join_by_invite(self, invite: str) -> "ChatInfo":
        """Вызывается только после явного подтверждения пользователя."""
    async def full_info(self, chat: "ChatInfo") -> dict: ...
    def iter_messages(self, chat: "ChatInfo", *, min_id: int = 0, max_id: int = 0,
                      reverse: bool = True) -> AsyncIterator["RawMessage"]: ...
    async def get_messages(self, chat: "ChatInfo", ids: list[int]) -> list["RawMessage | None"]:
        """None означает, что сообщение удалено."""
    def iter_replies(self, chat: "ChatInfo", post_id: int) -> AsyncIterator["RawMessage"]: ...
    async def download_media(self, msg: "RawMessage", dest: "Path", *, resume: bool = True,
                             progress: "ProgressCallback | None" = None) -> "Path | None": ...
```

`RawMessage` хранит сериализованный без потерь объект TL (для `raw/telegram/messages.jsonl`)
и общие поля, которые нормализатору нужны независимо от реализации.

## Реализация в 0.1

- Интерфейс — `TelegramClientPort` в `maruvan_strategies/telegram/client.py`, адаптер
  Telethon — `telegram/telethon_client.py`; только он импортирует Telethon. Эскиз выше
  уточнён: сессию получает фабрика `open_client(session)`, а методы истории, комментариев,
  приглашений и загрузки возвращают типы порта (`RawMessage`, `ChatInfo`, `MediaInfo`).
- Telethon ставится дополнением `maruvan[telegram]` (`telethon>=1.40,<2`); его зависимости
  `pyaes` (MIT), `rsa` (Apache-2.0) и `pyasn1` (BSD) входят в список ADR-0001.
- Встроенных ключей проекта пока нет: приложение не зарегистрировано, секретов CI нет.
  `maruvan auth login telegram` спрашивает `api_id` и `api_hash` пользователя в терминале
  или берёт их из `MARUVAN_TG_API_ID` и `MARUVAN_TG_API_HASH`. Ключи хранятся в папке
  сессии с правами 0700 и в снимки не попадают.
- Telethon создаётся с `flood_sleep_threshold=0`: любой FloodWait приходит к стратегии
  как `RateLimited(seconds)`, ожидание и паузу решает она.
- Живая проверка на настоящих серверах Telegram не проводилась: нужен тестовый аккаунт.

## Последствия

- MVP быстро собирается на зрелой Python-библиотеке без нативной сборки.
- Зависимость от одного сопровождающего Telethon смягчается абстракцией и резервным
  планом на TDLib.
- Проекту нужно сопровождать регистрацию приложения в Telegram, хранить ключи
  в секретах CI и отвечать на уведомления Telegram.
- Ключи проекта можно извлечь из бинарного файла. Это общая практика открытых клиентов,
  риск принимается.

## Рассмотренные варианты

| Вариант | Почему не выбран |
|---|---|
| TDLib сразу | Сборка под три ОС, Python-обёртка, больший порог входа в MVP |
| Оба адаптера в MVP | Заметно больше работы в первом релизе без пользы для пользователя |
| Только ключи пользователя | Неспециалист не сможет получить api_id сам. Это противоречит цели продукта |

## Источники

- Telegram API Terms of Service: https://core.telegram.org/api/terms
- Creating your Telegram Application: https://core.telegram.org/api/obtaining_api_id
- Telegram Desktop, API credentials: https://sources.debian.org/src/telegram-desktop/4.6.5%2Bds-2/docs/api_credentials.md
- Telethon на GitHub (архивирован): https://github.com/LonamiWebs/Telethon
- Telethon на Codeberg: https://codeberg.org/lonami/telethon

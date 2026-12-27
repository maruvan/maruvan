"""Russian texts of the static view (NFR-I18N-01). The English ones are in ``view.py``, where
they are also the keys, here and in the catalogs of the other languages (:mod:`.languages`): a
text without a translation fails ``tests/test_view.py``."""

from __future__ import annotations

from datetime import datetime

from .languages import Language, translated

RU = {
    "Overview": "Обзор",
    "Contents": "Содержание",
    "Posts": "Записи",
    "Messages": "Сообщения",
    "Comments": "Комментарии",
    "Videos": "Видео",
    "Pages": "Страницы",
    "Files": "Файлы",
    "Other entities": "Другое",
    "Warning": "Внимание",
    "this capture was made with credentials and may contain personal data of other people "
    "(FR-EXP-08); check before sharing": "снимок сделан со входом, в нём могут быть персональные "
    "данные других людей (FR-EXP-08); проверьте его, прежде чем делиться",
    "this capture is an import of a personal archive and contains personal data of other people "
    "(FR-EXP-08); check before sharing": "это импорт личного архива, в нём есть персональные "
    "данные других людей (FR-EXP-08); проверьте его, прежде чем делиться",
    "Source": "Источник",
    "Project": "Проект",
    "Collection": "Коллекция",
    "Strategy": "Стратегия",
    "Capture": "Снимок",
    "Started": "Начат",
    "Finished": "Закончен",
    "Status": "Состояние",
    "complete": "полный",
    "partial": "неполный",
    "failed": "ошибка",
    "Coverage": "Полнота",
    "incomplete: some items were not captured": "неполная: часть материалов не сохранена",
    "Operator": "Кто сохранил",
    "Entities": "Содержимое",
    "none": "нет",
    "This capture has no normalized entities to show.": "В этом снимке нет записей, которые "
    "можно показать.",
    "of": "из",
    "subscribers": "подписчиков",
    "to": "кому",
    "cc": "копия",
    "edited": "изменено",
    "deleted (detected": "удалено (обнаружено",
    "original": "оригинал",
    "reply to": "ответ на",
    "thread": "обсуждение",
    "in": "в",
    "source file": "исходный файл",
    "attachment": "вложение",
    "not in this capture": "нет в этом снимке",
    "not downloaded": "не загружен",
    "in the WARC files": "в файлах WARC",
    "not changed since the capture": "не изменился со снимка",
    "not changed since a capture that is not here:": "не изменился со снимка, которого здесь нет:",
    "Mode": "Режим",
    "incremental: what did not change is in the captures before": "инкрементальный: неизменное — "
    "в прежних снимках",
    "mismatch": "не совпадает",
    "Name": "Имя",
    "Size": "Размер",
    "Type": "Тип",
    "Date": "Дата",
    "Original": "Оригинал",
    "Part of": "Где лежит",
    "Kind": "Вид",
    "Title": "Название",
    "Native id": "ID в источнике",
    "Details": "Подробнее",
    "previous": "назад",
    "next": "дальше",
    "page": "страница",
    "post": "запись",
    "message": "сообщение",
    "comment": "комментарий",
    "media": "медиафайл",
    "file": "файл",
    "folder": "папка",
    "account": "аккаунт",
    "channel": "канал",
    "video": "видео",
    "playlist": "плейлист",
    "taxonomy": "рубрика",
    "B": "Б",
    "KB": "кБ",
    "MB": "МБ",
    "GB": "ГБ",
    "TB": "ТБ",
}


def translate(text: str, language: Language) -> str:
    found = RU.get(text) if language == "ru" else translated(text, language)
    return found or text


def local_time(value: str) -> str:
    """A time of a capture on the clock of this computer: ``2026-12-23 18:45:27 UTC+3``
    (NFR-I18N-03). A time without a zone stays as the source wrote it."""
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return value
    if moment.tzinfo is None:
        return value.replace("T", " ")
    moment = moment.astimezone()
    offset = moment.utcoffset()
    minutes = round(offset.total_seconds() / 60) if offset is not None else 0
    hours, rest = divmod(abs(minutes), 60)
    zone = f"{'-' if minutes < 0 else '+'}{hours}{f':{rest:02d}' if rest else ''}"
    return f"{moment:%Y-%m-%d %H:%M:%S} UTC{zone if minutes else ''}"

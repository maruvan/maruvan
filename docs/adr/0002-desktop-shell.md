# ADR-0002. Десктоп-оболочка: Electron

- Статус: Принято
- Дата: 2026-11-27
- Связанные требования: FR-VIEW-10, FR-VIEW-14, FR-JOB-11, FR-JOB-12, FR-SCH-05, FR-TOOL-08, NFR-SEC-01, NFR-SEC-02, NFR-SEC-06, NFR-SEC-09, NFR-PORT-01

## Контекст

Веб-копии воспроизводятся через ReplayWeb.page, а ему нужен Service Worker.
Окно десктоп-приложения должно поддерживать Service Worker на всех трёх ОС.

Tauri использует системные движки: WebView2 на Windows, WKWebView на macOS,
WebKitGTK на Linux. По материалам WebKit и Apple, WKWebView не поддерживает
Service Worker. Исключения — приложения с entitlement браузера или App-Bound Domains.
Запрос на Service Worker для пользовательских схем в WebKit открыт.
Значит, ReplayWeb.page в окне Tauri на macOS работать не будет.

## Решение

Десктоп-оболочка — **Electron** с Python sidecar.

1. **Главный процесс Electron** на TypeScript отвечает за:
   - блокировку второго экземпляра;
   - запуск sidecar на случайном порту 127.0.0.1 с токеном сессии через переменную
     окружения или канал, ожидание готовности (health check), корректную остановку;
   - окно `BrowserWindow`, которое загружает `http://127.0.0.1:<порт>/`;
   - трей, системные уведомления, диалоги выбора папок, автозапуск, запрет сна
     при активных заданиях (`powerSaveBlocker`);
   - автообновление (electron-updater) с проверкой подписи.
2. **Sidecar** — сервер Maruvan, собранный PyInstaller со встроенным Python.
   Альтернатива — python-build-standalone. Решение принимается на этапе 0.
3. **Усиление безопасности Electron** (NFR-SEC-09):
   - `contextIsolation: true`, `nodeIntegration: false`, `sandbox: true`,
     `nodeIntegrationInSubFrames: false`, `webSecurity: true`;
   - preload открывает через `contextBridge` минимальный API: выбор папки,
     уведомление, «показать в Finder/Проводнике», открытие внешней ссылки по белому
     списку схем. Только для главного фрейма origin UI;
   - `setWindowOpenHandler` и `will-navigate`: навигация разрешена только в пределах
     origin UI. Внешние ссылки открываются в системном браузере;
   - обработчик запросов разрешений отклоняет всё: камеру, микрофон, геолокацию,
     уведомления от веб-содержимого;
   - Electron Fuses: выключены `RunAsNode` и `EnableNodeCliInspectArguments`,
     включены `OnlyLoadAppFromAsar` и `EnableEmbeddedAsarIntegrityValidation`;
   - Replay-origin (NFR-SEC-02) загружается только во вложенном iframe без preload.
4. **Браузер для захвата** (Playwright) — отдельный от Electron. Если в системе есть
   Chrome или Edge, используются они (`channel: "chrome"` / `"msedge"`). Иначе по согласию
   пользователя загружается Chromium для Playwright (FR-TOOL-08).
   Встроенный Chromium Electron для захвата не используется.
5. **Серверный режим и CLI** оболочки не требуют. Интерфейс работает в любом
   современном браузере. `maruvan serve --open` открывает интерфейс в системном браузере.

## Последствия

- ReplayWeb.page работает одинаково на всех ОС. Один движок воспроизведения
  вместо двух.
- Серверный replay через pywb больше не нужен для десктопа. FR-VIEW-14 понижен
  до приоритета C (релиз 0.3) для особых случаев.
- Установщик больше примерно на 100–150 МБ, расход памяти выше, чем у Tauri.
- Electron выпускает мажорные версии примерно раз в 8 недель и поддерживает
  три последние. Обновление Electron входит в регламент релизов: не реже одного
  мажорного обновления за цикл поддержки и срочно — при критических уязвимостях Chromium.
- Пункт этапа 0 «Service Worker в WebView» снимается. Остаётся проверка
  виртуального WACZ с Range в Electron.

## Рассмотренные варианты

| Вариант | Почему не выбран |
|---|---|
| Tauri 2 + ReplayWeb.page | Не работает на macOS: нет Service Worker в WKWebView |
| Tauri 2 + серверный replay pywb | Две реализации воспроизведения (ReplayWeb.page в браузерах, pywb в оболочке) — двойная поддержка и разное поведение |
| Без оболочки: системный браузер + трей | Проще всего, но хуже как «приложение» для неспециалиста. Сохраняется как режим `maruvan serve --open` |
| pywebview | Те же системные движки, что у Tauri, с той же проблемой |

## Источники

- WebKit Bug 206741, WKWebView support for Service Workers: https://bugs.webkit.org/show_bug.cgi?id=206741
- Apple Developer Forums, ServiceWorker Support in iOS WKWebView: https://developer.apple.com/forums/thread/773539
- Apple Developer Forums, Services Worker in WKWebView: https://developer.apple.com/forums/thread/745615
- WebKit Bug 227589: https://bugs.webkit.org/show_bug.cgi?id=227589
- Tauri localhost plugin: https://v2.tauri.app/plugin/localhost/
- ReplayWeb.page, встраивание: https://replayweb.page/docs/embedding/

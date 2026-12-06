# Архитектура

## Общая схема

```text
Телефон / браузер
       │  HTTP (LAN) или HTTP поверх Tailscale
       ▼
┌──────────────────────────────────────────────┐
│ server.py                                    │
│                                              │
│  ThreadingHTTPServer (:8765)                 │
│   ├─ статика web/                            │
│   ├─ /api/state, /api/info, /api/art, /qr.svg│
│   └─ /api/command ──────────────┐            │
│                                 │            │
│  MediaService (поток + asyncio) │            │
│   └─ WinRT SMTC ────────────────┼──► Яндекс Музыка
│      play/pause/next/prev/seek  │            │
│      title/artist/album/art     │            │
│                                 │            │
│  VolumeService (COM-поток)      │            │
│   └─ pycaw / WASAPI ────────────┴──► аудиосессия приложения
└──────────────────────────────────────────────┘
```

Сервер не использует официальный API Яндекса. Он работает с тем, что предоставляет сама Windows:

- **SMTC** (System Media Transport Controls) — метаданные и команды текущей медиасессии;
- **WASAPI / Windows Audio Session API** — громкость конкретной аудиосессии приложения.

## Файлы

| Путь | Назначение |
| --- | --- |
| `server.py` | HTTP-сервер, медиасервис, сервис громкости, авторизация, запуск приложения |
| `web/index.html` | Разметка пульта |
| `web/style.css` | Тёмная мобильная тема, адаптивная сетка, состояния контролов |
| `web/app.js` | Опрос API, отрисовка состояния, команды, QR, PWA-мелочи |
| `web/icon.svg` | Иконка и favicon |
| `web/manifest.webmanifest` | PWA-манифест |
| `start.bat` | Создание `.venv`, установка зависимостей, запуск |
| `setup-firewall.bat` | Правило входящего TCP-порта для частной сети |
| `requirements.txt` | Python-зависимости |
| `auth.json` | Генерируемый PIN для внешнего доступа (не коммитится) |

## Потоки

### HTTP-поток

`ThreadingHTTPServer` создаёт отдельный поток на каждый запрос. Состояние читается из потокобезопасных снимков, поэтому долгие команды не блокируют отрисовку страницы.

Особенности:

- `protocol_version = "HTTP/1.1"`, у всех ответов есть `Content-Length`;
- статические файлы отдаются только из фиксированного словаря `STATIC_FILES`;
- запросы к `/api/state` и `/api/art` не логируются, чтобы не засорять консоль;
- тело POST ограничено 64 КБ;
- ошибки возвращаются JSON-ом.

### MediaService

Отдельный поток создаёт свой asyncio event loop и живёт всё время работы сервера.

1. `GlobalSystemMediaTransportControlsSessionManager.request_async()`.
2. Поиск сессии:
   - сначала точное совпадение AUMID `ru.yandex.desktop.music`;
   - затем запасной вариант — AUMID, содержащий `yandex`.
3. Раз в 0,7 с (если сессия есть) или 1,2 с (если нет) читаются:
   - `try_get_media_properties_async()` — title, artist, album, thumbnail;
   - `get_playback_info()` — статус и доступные команды;
   - `get_timeline_properties()` — позиция, длительность, время последнего обновления.
4. Команды выполняются в том же loop через `asyncio.run_coroutine_threadsafe`, чтобы не создавать гонку с опросом.

#### Позиция трека

Яндекс Музыка обновляет timeline в SMTC нерегулярно. Поэтому сервер делает поправку:

```text
position = timeline.position - timeline.start_time
if status == playing:
    position += now_utc - timeline.last_updated_time
position = clamp(position, 0, duration)
```

Клиент дополнительно экстраполирует позицию между опросами, чтобы полоса двигалась плавно. При перемотке позиция сразу выставляется локально, а затем подтверждается опросом.

#### Обложка

- Читается через `thumbnail.open_read_async()` и `DataReader`.
- Ограничение размера — 10 МБ.
- Кэш привязан к ключу `title + artist`.
- При смене трека увеличивается `art_version`; клиент запрашивает `/api/art?v=<version>`.
- Если обложки нет, UI показывает заглушку.

#### Команды

| Действие | Что делает |
| --- | --- |
| `playpause` | `try_toggle_play_pause_async()` |
| `play` | переключает, только если статус не `playing` |
| `pause` | переключает, только если статус `playing` |
| `next` / `prev` | `try_skip_next_async()` / `try_skip_previous_async()` |
| `seek` | позиция в секундах, преобразуется в Int64-тики .NET |
| `launch` | ищет exe и запускает `subprocess.Popen` |

`seek` принимает секунды с плавающей точкой. WinRT ожидает `Int64` в 100-наносекундных тиках, поэтому сервер делает `int(round(seconds * 10_000_000))`, а не передаёт `timedelta`.

После play/pause сервер ждёт ожидаемый статус до 1,5 с, чтобы ответ уже содержал новое состояние. Для next/prev делается короткая пауза 0,2 с: SMTC не всегда обновляет флаги мгновенно.

### VolumeService

pycaw/COM инициализируется в отдельном потоке. Раз в 0,4 с сервис перебирает `AudioUtilities.GetAllSessions()` и оставляет сессии, чей процесс:

- совпадает с найденным exe Яндекс Музыки, или
- находится в папке установки приложения.

Для каждой сессии берётся `SimpleAudioVolume`. Команды `set` и `mute` применяются ко всем найденным сессиям сразу. Если сессий нет, `volume = null`, `available = false`; ползунок в UI становится неактивным.

Это важно: **системная громкость Windows не меняется**, и другие приложения не затрагиваются.

### Запуск приложения

`find_yandex_exe()` проверяет:

- `%LOCALAPPDATA%\Programs\YandexMusic`;
- `%LOCALAPPDATA%\Programs\Yandex Music`;
- `%PROGRAMFILES%\Yandex Music`;
- `%PROGRAMFILES(X86)%\Yandex Music`.

Выбирается `.exe` размером больше 50 МБ, кроме `uninstall`. Результат кэшируется; при нажатии «Запустить на ПК» кэш обновляется. Это эвристика: портативные сборки и нестандартные пути могут не найтись — тогда приложение нужно открыть вручную.

## HTTP API

### `GET /api/state`

Возвращает объединённое состояние медиасервиса и сервиса громкости.

```json
{
  "has_session": true,
  "status": "playing",
  "title": "Название трека",
  "artist": "Исполнитель",
  "album": "Альбом",
  "position": 42.3,
  "duration": 215.0,
  "can_seek": true,
  "can_next": true,
  "can_prev": true,
  "has_art": true,
  "art_version": 3,
  "volume": 60,
  "muted": false,
  "available": true,
  "app_installed": true,
  "version": "1.0.0",
  "port": 8765,
  "server_time": 1760000000.0
}
```

`status`: `closed`, `opened`, `changing`, `stopped`, `playing`, `paused`, `none`, `unknown`.

`position` и `duration` — секунды. `server_time` — Unix time снимка; клиент использует его вместе с `performance.now()` для плавной экстраполяции.

### `GET /api/info`

```json
{
  "version": "1.0.0",
  "port": 8765,
  "hostname": "DESKTOP-NAME",
  "lan_urls": ["http://192.168.1.10:8765/"],
  "local_url": "http://localhost:8765/",
  "app_installed": true
}
```

### `GET /api/art`

- 200 + `image/*`, `ETag`, `Cache-Control: public, max-age=86400`;
- 304 при совпадении `If-None-Match`;
- 404 `{"error":"no_art"}`, если обложки нет.

### `GET /qr.svg?ip=...`

SVG с QR-кодом на `http://<ip>:<port>/`. `ip` должен совпадать с одним из локальных адресов сервера; иначе берётся первый. Если локальных адресов нет — 404.

### `POST /api/command`

Тело:

```json
{ "action": "seek", "value": 42.5 }
```

Для громкости:

```json
{ "action": "volume", "value": 60 }
```

Ответ:

```json
{ "ok": true, "state": { "...": "..." } }
```

Ошибки: `no_session`, `timeout`, `bad_value`, `bad_action`, `app_not_found`, `launch_failed`, `unknown_action`, `unauthorized`.

## Авторизация

По умолчанию локальная сеть и Tailscale работают без пароля.

`auth.json` создаётся при первом запуске:

```json
{
  "username": "music",
  "password": "123456"
}
```

Пароль требуется, если:

- в запросе есть `CF-Connecting-IP` или `X-Forwarded-For`;
- `Host` не является локальным IP/localhost (например, публичный домен).

Проверка — HTTP Basic Auth, сравнение через `hmac.compare_digest`. Ответ без авторизации — 401 и `WWW-Authenticate`.

Локальным считается Host, который:

- `localhost`, `127.0.0.1` или `::1`;
- IP-адрес, для которого `ipaddress.is_global` равно `False` (включая `192.168.x.x`, `10.x.x.x`, `100.64.0.0/10` Tailscale).

Это pragmatic-защита от случайного публичного доступа, а не полноценная система аутентификации. Для интернета используйте Tailscale или HTTPS-прокси с собственной авторизацией.

## Веб-интерфейс

- Опрос `/api/state` раз в 1 с; при скрытой вкладке — раз в 3 с.
- `applyState()` обновляет текст, кнопки, прогресс, громкость и обложку.
- Кнопка play/pause оптимистично переключает иконку, затем отправляет команду; при ошибке следующий опрос исправляет состояние.
- Перемотка: `input` показывает позицию, `change` отправляет `seek`.
- Громкость: debounce 110 мс при движении, затем команда; после отпускания — hold 900 мс, чтобы не откатывать значение ответом.
- Обложка: `?v=art_version`, `onerror` больше не пытается загрузить тот же URL.
- PWA: manifest, theme-color, safe-area, wake lock (где поддерживается), вибрация.
- Клавиатура: `Space` — play/pause, если фокус не в поле ввода.

## Обработка ошибок

| Ситуация | Поведение |
| --- | --- |
| Яндекс Музыка закрыта | `has_session=false`, офлайн-блок и кнопка запуска |
| Приложение не найдено | кнопка запуска скрыта, показано сообщение |
| Нет аудиосессии | `volume=null`, ползунок неактивен |
| Нет обложки | заглушка |
| SMTC-сессия пропала | сервер сбрасывает состояние и продолжает опрос |
| Ошибка COM/WinRT | ошибка логируется, менеджер пересоздаётся после нескольких неудач |
| Порт занят | сообщение и предложение `--port` |

## Тестирование

Автотестов пока нет. CI проверяет синтаксис:

```bat
python -m compileall -q server.py
node --check web\app.js
```

Ручной smoke-тест описан в [CONTRIBUTING.md](../CONTRIBUTING.md): локальная страница, Tailscale, команды, громкость, офлайн-режим, консоль браузера.

## Ограничения

- Только Windows: SMTC и WASAPI.
- Только приложение Яндекс Музыки, не веб-плеер в браузере.
- Нет официального API: обновление приложения может сломать интеграцию.
- Громкость привязана к аудиосессии; если приложение не выводит звук, сессии может не быть.
- Флаги next/prev и timeline зависят от того, что отдаёт приложение.
- Позиция экстраполируется, поэтому возможна небольшая рассинхронизация.
- Один экземпляр сервера на порт.

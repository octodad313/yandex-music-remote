# Публикация на GitHub

## 1. Проверьте, что в папке нет личного

Перед первым коммитом:

```bat
dir /a
```

В репозиторий **не должны** попасть:

- `.venv/` — локальное окружение;
- `auth.json` — логин и PIN;
- `__pycache__/`, `*.pyc`;
- `*.log`, `cloudflared.exe`, `remote_url.txt`;
- скриншоты с вашими IP, именами устройств, перепиской или чужими треками.

`.gitignore` уже исключает перечисленное. После установки git проверьте:

```bat
git check-ignore -v auth.json
git status --short
```

Если `auth.json` уже попал в индекс:

```bat
git rm --cached auth.json
```

Затем удалите сам файл и перезапустите сервер — создастся новый PIN. Если секрет уже ушёл в публичную историю, недостаточно удалить файл новым коммитом: PIN нужно сменить, а историю очистить через `git filter-repo` или BFG Repo-Cleaner.

## 2. Название и описание репозитория

Рекомендации:

- **Name:** `yandex-music-remote`
- **Description:** `Локальный веб-пульт для Яндекс Музыки на Windows: управление с телефона по Wi-Fi или Tailscale.`
- **Topics:** `yandex-music`, `remote-control`, `windows`, `python`, `smtc`, `wasapi`, `pwa`, `tailscale`, `media-control`
- **License:** MIT (файл `LICENSE` уже добавлен).

## 3. Вариант A — через git

Установите [Git for Windows](https://git-scm.com/download/win), откройте терминал в папке проекта:

```bat
git init
git add .
git commit -m "Initial commit: Yandex Music remote"
git branch -M main
```

Создайте пустой репозиторий на GitHub (без README и .gitignore, они уже есть) и выполните:

```bat
git remote add origin https://github.com/<USERNAME>/yandex-music-remote.git
git push -u origin main
```

Если git ещё не настроен:

```bat
git config --global user.name "Ваше Имя"
git config --global user.email "you@example.com"
```

## 4. Вариант B — без git

1. На GitHub нажмите **New repository**.
2. Заполните имя и описание, выберите **Public** или **Private**.
3. Не добавляйте README, .gitignore и лицензию — они уже в проекте.
4. На странице пустого репозитория выберите **uploading an existing file**.
5. Перетащите файлы и папки, **кроме** `.venv`, `auth.json`, `__pycache__`.
6. Напишите commit message и нажмите **Commit changes**.

GitHub Desktop — более удобная альтернатива: добавьте папку как локальный репозиторий, проверьте список файлов, сделайте commit и **Publish repository**.

## 5. Настройки после публикации

- В **About** вставьте описание и topics.
- Включите **Issues**.
- В **Actions** разрешите workflows, чтобы заработал CI из `.github/workflows/ci.yml`.
- В **Security** включите **Private vulnerability reporting** — на него ссылается `SECURITY.md`.
- Создайте релиз `v1.0.0` и приложите ZIP без `.venv` и `auth.json`, если хотите распространять готовую папку.
- Не включайте GitHub Pages: сервер должен работать на вашем ПК, а не на статическом хостинге.

## 6. Что проверить перед push

```bat
.venv\Scripts\python.exe -m compileall -q server.py
node --check web\app.js
```

И вручную:

- `start.bat` запускается на чистой папке (без `.venv`);
- страница открывается на компьютере;
- телефон подключается по LAN или Tailscale;
- play/pause, next/prev, seek и громкость работают;
- при закрытом приложении виден офлайн-блок;
- в консоли браузера нет ошибок;
- `auth.json` не в `git status`.

## 7. Лицензия и товарные знаки

Проект распространяется по MIT. Если хотите другую лицензию, замените `LICENSE` до публикации.

В README уже есть дисклеймер: проект не связан с Яндексом, а «Яндекс» и «Яндекс Музыка» — товарные знаки соответствующих правообладателей. Не используйте официальный логотип Яндекса в оформлении репозитория без разрешения.

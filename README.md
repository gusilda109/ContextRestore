# ContextRestore

Десктопное приложение для восстановления контекста локального Git-проекта. Интерфейс на русском языке.

## Быстрый старт на macOS

Скачайте архив в [GitHub Releases](../../releases/latest). Распакуйте `ContextRestore-macOS-arm64.zip` и откройте `ContextRestore.app`. Для сборки нужны macOS 14 или новее, Apple Silicon и доступный Git. Если macOS блокирует первый запуск, используйте раздел «Конфиденциальность и безопасность» в системных настройках. Сборка для пилота подписана локальной подписью и не прошла нотариализацию Apple.

## Запуск из исходников

Понадобятся Python 3.10+ и Git.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python run.py
```

В Windows вместо `.venv/bin/python` используется `.venv\Scripts\python.exe`. Готовая сборка проверена на macOS Apple Silicon.

## Работа с проектом

1. Подключите корневую папку Git-репозитория. В пилотной версии доступно три проекта.
2. Во вкладке «Сессия» изучите Git status, staged/unstaged diff, коммиты и README/TODO. Добавьте короткую заметку, где остановились, что мешает и какой шаг следующий.
3. Нажмите «Закончить сессию», проверьте пять полей черновика и сохраните его. Связанные файлы указываются относительными путями, по одному в строке.
4. После возвращения откройте «Восстановить контекст». Последний подтверждённый checkpoint и ссылки на файлы доступны сразу. Двойной щелчок по файлу во вкладке сессии открывает его системным приложением.

SQLite хранит проекты, заметки и подтверждённые сессии в папке данных приложения. На macOS это `~/Library/Application Support/ContextRestore/ContextRestore/`. Сравнение ведётся с Git-снимком последнего подтверждённого checkpoint. При первом подключении отображаются текущие изменения, последние коммиты и файлы последнего коммита. Git-утилита может сокращать большие diff; содержимое untracked-файлов в diff не включается.

### AI по желанию

Укажите базовый URL OpenAI-compatible API, модель и при необходимости ключ. Ключ остаётся в памяти приложения. Альтернатива для запуска из терминала — переменная `CONTEXTRESTORE_API_KEY`. Перед запросом приложение показывает цель, заметку, ветку, ограниченный список имён файлов и заголовки коммитов. Когда вы подтверждаете отправку, модель уточняет поле «Что изменилось». Остальные поля остаются под вашим контролем. При отказе от отправки или ошибке API используется локальный черновик. Diff и README/TODO остаются локальными.

## Сборка и лендинг

Для сборки на macOS из корня проекта:

```sh
.venv/bin/python -m pip install 'pyinstaller>=6.12,<7'
.venv/bin/python -m PyInstaller --noconfirm --clean ContextRestore.spec
stage=$(mktemp -d)
ditto --norsrc --noextattr dist/ContextRestore.app "$stage/ContextRestore.app"
codesign --force --deep --sign - "$stage/ContextRestore.app"
codesign --verify --deep --strict "$stage/ContextRestore.app"
ditto -c -k --norsrc --noextattr --keepParent "$stage/ContextRestore.app" ContextRestore-macOS-arm64.zip
```

Лендинг в `landing/ContextRestore.html` можно открыть локально или разместить на статическом хостинге рядом с архивом приложения и архивом `ContextRestore-source.zip`.

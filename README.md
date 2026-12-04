# Instagram Direct → Telegram

FastAPI получает сообщения Instagram Direct через Meta Webhooks и пересылает текст в личный чат Telegram. Чтобы ответить клиенту, нужно нажать **Reply** на пересланном сообщении. Бот сопоставит Telegram-сообщение с Instagram-отправителем и отправит ответ через Instagram Messaging API.

## Требования

- Python 3.10 или новее.
- Instagram Professional аккаунт и настроенный Meta App с доступом к Instagram Messaging API.
- Telegram бот, созданный через `@BotFather`.
- Публичный HTTPS URL для Meta Webhook. Для локальной разработки подойдёт ngrok.

Telegram использует long polling и работает в том же процессе, что и FastAPI. Второй ngrok-туннель не нужен.

## Установка

В PowerShell, из каталога проекта:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Если `.env` уже содержит Instagram настройки, не перезаписывайте его: добавьте в существующий файл только Telegram переменные.

## Настройка `.env`

Заполните Telegram настройки и сохраните существующие Instagram значения:

```dotenv
INSTAGRAM_ACCESS_TOKEN=ваш_существующий_токен
INSTAGRAM_USER_ID=ваш_instagram_user_id
META_APP_ID=ваш_meta_app_id
META_APP_SECRET=app_secret_из_meta_developers
INSTAGRAM_VERIFY_TOKEN=ваш_токен_проверки_webhook
GRAPH_API_VERSION=v27.0

TELEGRAM_BOT_TOKEN=токен_от_BotFather
TELEGRAM_ADMIN_CHAT_ID=ваш_числовой_telegram_chat_id
```

`META_APP_SECRET` — App Secret приложения Meta, которое отправляет webhook. Он не совпадает с `INSTAGRAM_VERIFY_TOKEN` или токеном Instagram. Не публикуйте `.env` и не отправляйте секреты в чат.

Чтобы узнать `TELEGRAM_ADMIN_CHAT_ID`, напишите `@userinfobot` в Telegram и скопируйте свой числовой ID. Бот принимает команды и ответы только из личного чата этого ID.

## Запуск

```powershell
uvicorn main:app --host 0.0.0.0 --port 8000 --reload
```

В другом окне PowerShell запустите туннель, если публичный HTTPS URL ещё не настроен:

```powershell
ngrok http 8000
```

Укажите в Meta Webhooks callback URL вида:

```text
https://ВАШ-ПУБЛИЧНЫЙ-ДОМЕН/webhook/instagram
```

В поле Verify Token укажите то же значение, что и `INSTAGRAM_VERIFY_TOKEN`. GET `/webhook/instagram` используется для проверки callback; POST получает события сообщений.

## Использование бота

1. Откройте Telegram-бота и отправьте `/start`.
2. Проверьте состояние через `/status`; список команд доступен через `/help`.
3. Напишите сообщение Instagram аккаунту с другого аккаунта.
4. Дождитесь пересланного сообщения в настроенном Telegram-чате.
5. Нажмите Reply на нём, напишите ответ и отправьте.
6. Бот подтвердит отправку или покажет ошибку Meta API. Убедиться в доставке можно в Direct переписке клиента.

Отправлять сообщения можно в разрешённое Meta messaging window; для обычного входящего Direct сообщения обычно действует окно 24 часа. Вне окна API может отклонить ответ.

## Хранение и дубли

`messages.sqlite3` создаётся автоматически в каталоге проекта. В нём сохраняется связь между ID входящего Instagram сообщения, Telegram-сообщением и чатом, Instagram отправителем и временем. Повторные webhook события с тем же Instagram message ID не пересылаются повторно. Файл базы данных включён в `.gitignore`.

Поддерживаются входящие текстовые сообщения. Эхо-события и события без текста игнорируются, поэтому бот не отвечает на собственные сообщения и не создаёт цикл.

## Проверки

Запустить автоматические тесты с подменой внешних API:

```powershell
python -m pytest -q
```

Для отдельной ручной проверки реальной отправки:

```powershell
python manual_instagram_reply.py
```

Скрипт запросит Instagram sender ID и текст, а затем потребует ввести `SEND`. Без этого подтверждения сообщение не отправляется. Используйте ID из входящего webhook и соблюдайте messaging window.

## Meta конфигурация

- Callback должен быть публично доступен по HTTPS, а Verify Token должен совпадать с `INSTAGRAM_VERIFY_TOKEN`.
- В Webhooks для Instagram должна быть включена подписка на события сообщений (`messages`), а приложение и Instagram аккаунт должны быть связаны с нужными разрешениями.
- Для отправки ответа используются существующие `INSTAGRAM_ACCESS_TOKEN`, `INSTAGRAM_USER_ID`, `GRAPH_API_VERSION` и recipient ID из входящего события.
- Если Meta возвращает ошибку отправки, проверьте срок действия и тип токена, разрешение `instagram_manage_messages`, ID получателя, messaging window и настройки доступа приложения.

## Важное замечание о подписи webhook

Текущая версия POST `/webhook/instagram` принимает JSON напрямую и выводит весь payload через `print`. Проверка `X-Hub-Signature-256` сейчас **не выполняется**. Это помогает диагностировать приём событий, но оставляет публичный endpoint открытым для поддельных запросов и записывает тексты Direct сообщений в консоль. Перед рабочим использованием удалите вывод payload и включите проверку HMAC-SHA256 по сырому телу запроса с правильным `META_APP_SECRET`; не обходите проверку для публичного endpoint.

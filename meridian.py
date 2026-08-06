import asyncio
import json
import logging
import os
from datetime import date, timedelta
from typing import List
from urllib.parse import quote_plus

import aiohttp
from aiohttp import web  # Необходим для создания веб-сервера на Render

from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BotCommand,
    ForceReply,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    KeyboardButton,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
    WebAppInfo,
)
# Если вы решите в будущем отказаться от кастомного handler-а 
# и использовать официальный метод интеграции aiogram с aiohttp:
# from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application


# ====================== НАСТРОЙКА ЛОГИРОВАНИЯ ======================
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ====================== CONFIG ======================
BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    raise ValueError("❌ Критическая ошибка: Переменная окружения BOT_TOKEN не найдена!")

WEB_APP_URL = os.getenv("WEB_APP_URL", "https://visero-svg.github.io/caravan_hikes_bot/Caravan_Hikes.html")

# Безопасный парсинг списков из переменных окружения
try:
    ALLOWED_USER_IDS = {int(uid) for uid in os.getenv("ALLOWED_USER_IDS", "").split(",") if uid.strip()}
except ValueError:
    logger.error("❌ Ошибка парсинга ALLOWED_USER_IDS. Убедитесь, что ID указаны через запятую без букв.")
    ALLOWED_USER_IDS = set()

CHANNELS = [ch.strip() for ch in os.getenv("CHANNELS", "").split(",") if ch.strip()]

# Инициализация глобальных объектов aiogram
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

# Флаг холодного старта функции
startup_done = False

# ====================== STATES ======================
class HikePublishState(StatesGroup):
    waiting_for_photos = State()

# ====================== HELPER: безопасный HTML ======================
def escape_html(text: str) -> str:
    """Заменяет спецсимволы — обязательно для Telegram HTML"""
    if not text:
        return ""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

# ====================== GOOGLE CALENDAR ======================
def create_google_calendar_link(
    title: str, start_date: str, n_days: int, description: str = ""
) -> str:
    try:
        start = date.today()
        if start_date and str(start_date).strip():
            try:
                start = date.fromisoformat(str(start_date).strip())
            except ValueError:
                logger.warning(f"⚠️ Неверный формат даты: {start_date}, используем сегодня")
        
        # Защита от пустых значений или некорректного типа n_days
        try:
            n_days = max(1, int(n_days) if str(n_days).strip() else 1)
        except ValueError:
            n_days = 1
            
        end = start + timedelta(days=n_days)
        start_str = start.strftime("%Y%m%d")
        end_str = end.strftime("%Y%m%d")
        
        # Короткое чистое название события с обрезкой
        clean_title = title.split('\n')[0][:100] if title else "Поход"
        event_title = f"Поход: {clean_title}"
        
        # Безопасное кодирование параметров URL
        link = (
            f"https://www.google.com/calendar/render?action=TEMPLATE"
            f"&text={quote_plus(event_title)}"
            f"&dates={start_str}/{end_str}"
        )
        logger.info(f"✅ Сгенерирована ссылка календаря: {link}")
        return link
    except Exception as e:
        logger.error(f"❌ Ошибка генерации ссылки календаря: {e}", exc_info=True)
        return "https://calendar.google.com"

# ====================== КОМАНДЫ ======================
BOT_COMMANDS = [
    BotCommand(command="start", description="Запустить бота"),
    BotCommand(command="form", description="Открыть форму создания похода"),
    BotCommand(command="testpublish", description="Проверить права публикации"),
    BotCommand(command="weather", description="Прогноз погоды"),
]

async def on_startup():
    """Срабатывает один раз при ленивой инициализации контейнера"""
    try:
        await bot.set_my_commands(BOT_COMMANDS)
        logger.info("✅ Команды успешно установлены в Telegram")
    except Exception as e:
        logger.error(f"❌ Ошибка установки команд: {e}")

# ====================== ХЭНДЛЕРЫ БОТА ======================
@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    await message.answer(
        "👋 Привет! Я бот для публикации походов.\n\n"
        "Нажми кнопку ниже или используй /form",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="Открыть форму 🚀", web_app=WebAppInfo(url=WEB_APP_URL))
        ]])
    )

@dp.message(Command("form"))
async def cmd_form(message: types.Message, state: FSMContext):
    if message.from_user.id not in ALLOWED_USER_IDS:
        await message.answer("❌ Доступ запрещён.")
        return
        
    await state.clear()
    await message.answer(
        "Нажмите кнопку ниже для открытия формы.",
        reply_markup=ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="Открыть форму 🚀", web_app=WebAppInfo(url=WEB_APP_URL))]],
            resize_keyboard=True
        )
    )

# ====================== ДЕЙСТВИЯ ПРИ СТАРТЕ ======================
async def on_startup():
    """Срабатывает один раз при холодном старте приложения"""
    logger.info("🤖 Бот успешно инициализирован в контейнере Render.")
    # При желании сюда можно добавить установку вебхука через bot.set_webhook()

# ====================== ТОЧКА ВХОДА ДЛЯ SERVERLESS (WEBHOOK) ======================
async def handler(event, context):
    global startup_done
    
    # 1. Запуск on_startup при холодном старте
    if not startup_done:
        await on_startup()
        startup_done = True
        
    # 2. Валидация входящего тела
    body = event.get("body", "")
    if not body:
        return {"statusCode": 400, "body": "Empty body"}
        
    try:
        # 3. Парсинг и обработка апдейта через aiogram 3.x
        data = json.loads(body)
        update = types.Update.model_validate(data, context={"bot": bot})
        await dp.feed_update(bot, update)
    except Exception as e:
        logger.error(f"🔥 Ошибка обработки вебхука: {e}", exc_info=True)
        return {"statusCode": 200, "body": f"Error: {str(e)}"}
        
    # ПРИМЕЧАНИЕ: На Render сессию бота (bot.session.close()) закрывать НЕЛЬЗЯ, 
    # так как процесс работает постоянно, и при следующем сообщении бот упадет.
    return {"statusCode": 200, "body": "ok"}

# ====================== ОБЕРТКА ДЛЯ ХОСТИНГА (RENDER) ======================
async def render_http_to_serverless_adapter(request):
    """Принимает обычный HTTP POST-запрос от Telegram и трансформирует его в формат event"""
    try:
        body_text = await request.text()
    except Exception:
        body_text = ""

    # Имитируем структуру event из Яндекс.Облака
    mock_event = {
        "body": body_text,
        "headers": dict(request.headers),
        "queryStringParameters": dict(request.query)
    }
    mock_context = {}

    # Вызываем ваш оригинальный обработчик
    response_data = await handler(mock_event, mock_context)
    
    return web.Response(
        text=response_data.get("body", "ok"), 
        status=response_data.get("statusCode", 200)
    )

def run_render_server():
    """Запуск веб-сервера на порту, назначенном платформой Render"""
    app = web.Application()
    
    # Поддерживаем запросы как в корень, так и на путь /webhook
    app.router.add_post('/', render_http_to_serverless_adapter)
    app.router.add_post('/webhook', render_http_to_serverless_adapter)
    
    # Render автоматически передает порт в переменную окружения PORT
    port = int(os.environ.get("PORT", 8080))
    web.run_app(app, host="0.0.0.0", port=port)

if __name__ == "__main__":
    run_render_server()

# ====================== ПОГОДА (Open-Meteo) ======================
WEATHER_CODES = {
    0: "Ясно ☀",
    1: "Преимущественно ясно 🌤",
    2: "Переменная облачность ⛅",
    3: "Пасмурно ☁",
    45: "Туман 🌫",
    48: "Иней 🌫",
    51: "Лёгкая морось 🌦",
    53: "Морось 🌧",
    55: "Сильная морось 🌧",
    61: "Небольшой дождь 🌦",
    63: "Дождь 🌧",
    65: "Сильный дождь 🌧",
    71: "Небольшой снег ❄",
    73: "Снег ❄",
    75: "Сильный снег ❄",
    95: "Гроза ⛈",
    96: "Гроза с градом ⛈",
    99: "Гроза с сильным градом ⛈",
}

LOCATION_KEYBOARD = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text="Отправить местоположение 📍", request_location=True)]],
    resize_keyboard=True,
    one_time_keyboard=True
)

@dp.message(Command("weather"))
async def cmd_weather(message: types.Message):
    await message.answer(
        "Отправьте ваше местоположение, чтобы получить прогноз погоды на 5 дней.",
        reply_markup=LOCATION_KEYBOARD
    )

@dp.message(F.location)
async def handle_location(message: types.Message):
    lat = message.location.latitude
    lon = message.location.longitude
    
    # В Serverless лучше создавать сессию на один запрос, чтобы не удерживать сокеты
    async with aiohttp.ClientSession() as session:
        url = (
            f"https://api.open-meteo.com/v1/forecast?"
            f"latitude={lat}&longitude={lon}"
            f"&current=temperature_2m,apparent_temperature,weather_code,cloud_cover,precipitation,wind_speed_10m"
            f"&daily=weather_code,temperature_2m_max,temperature_2m_min,precipitation_sum,precipitation_probability_max,cloud_cover_mean"
            f"&timezone=auto"
        )
        try:
            async with session.get(url, timeout=5) as resp:
                if resp.status != 200:
                    await message.answer("❌ Не удалось получить данные о погоде от сервиса.")
                    return
                data = await resp.json()
        except Exception as e:
            logger.error(f"Ошибка запроса погоды: {e}")
            await message.answer("❌ Произошла ошибка при подключении к сервису погоды.")
            return

    current = data["current"]
    temp = current["temperature_2m"]
    feels_like = current["apparent_temperature"]
    description = WEATHER_CODES.get(current["weather_code"], "Неизвестно")
    cloud_cover = current["cloud_cover"]
    precipitation = current["precipitation"]
    wind = current["wind_speed_10m"]
    
    weather_text = (
        f"🌍 <b>Погода по вашим координатам сейчас:</b>\n\n"
        f"🌡 Температура: {temp}°C (ощущается как {feels_like}°C)\n"
        f"📝 Описание: {description}\n"
        f"☁ Облачность: {cloud_cover}%\n"
        f"🌧 Осадки: {precipitation} мм/ч\n"
        f"💨 Ветер: {wind} м/с\n\n"
        f"📅 <b>Прогноз на 5 дней:</b>\n\n"
    )
    
    daily = data["daily"]
    for i in range(min(5, len(daily["time"]))):
        # ИСПРАВЛЕНО: переменная переименована в day_date, чтобы не затирать импорт `date`
        day_date = daily["time"][i]
        day_temp = daily["temperature_2m_max"][i]
        night_temp = daily["temperature_2m_min"][i]
        code = daily["weather_code"][i]
        desc = WEATHER_CODES.get(code, "Неизвестно")
        precip_sum = daily["precipitation_sum"][i]
        precip_prob = daily["precipitation_probability_max"][i]
        cloud_mean = daily["cloud_cover_mean"][i]
        
        weather_text += (
            f"📅 <b>{day_date}</b>:\n"
            f" 🌤 {desc}\n"
            f" 🌡 Днём: {day_temp}°C | Ночью: {night_temp}°C\n"
            f" ☁ Облачность: {cloud_mean}%\n"
            f" 💧 Осадки: {precip_sum} мм (вероятность {precip_prob}%)\n\n"
        )
        
    await message.answer(weather_text, parse_mode="HTML", reply_markup=ReplyKeyboardRemove())

# ====================== /testpublish — ПРОВЕРКА ПРАВ ======================
@dp.message(Command("testpublish"))
async def cmd_testpublish(message: types.Message):
    if message.from_user.id not in ALLOWED_USER_IDS:
        await message.answer("❌ Доступ запрещён.")
        return
        
    await message.answer("🔍 Проверяю права публикации в каналах...")
    bot_me = await bot.get_me()
    results = []

    # ИСПРАВЛЕНО: Вместо asyncio.gather делаем последовательный безопасный перебор.
    # В Serverless параллельные задачи могут прерываться из-за особенностей жизненного цикла контейнера.
    for ch in CHANNELS:
        report = f"📢 <b>Канал</b>: <code>{ch}</code>\n"
        try:
            chat = await bot.get_chat(ch)
            report += f"✅ Чат: {chat.title or chat.username or '—'}\n"
            
            member = await bot.get_chat_member(chat.id, bot_me.id)
            if member.status == "administrator":
                report += "✅ Бот — администратор\n"
                # ИСПРАВЛЕНО: Безопасное чтение прав админа в aiogram 3.x
                can_post = getattr(member, "can_post_messages", False)
                can_media = getattr(member, "can_send_media_messages", True)
                can_delete = getattr(member, "can_delete_messages", False)
                
                report += f" • Публиковать: {'✅' if can_post else '❌'}\n"
                report += f" • Медиа: {'✅' if can_media else '❌'}\n"
                report += f" • Удалять: {'✅' if can_delete else '⚠️'}\n"
                
                if can_post:
                    test_msg = await bot.send_message(chat.id, "🧪 Тест прав бота", parse_mode="HTML")
                    await test_msg.delete()
                    report += "✅ Тест отправка+удаление — ОК!\n"
            else:
                report += f"❌ Статус: {member.status} (не админ)\n"
        except Exception as e:
            err = str(e).lower()
            if "not found" in err or "forbidden" in err:
                report += "❌ Бот не добавлен в канал или указан неверный ID/username\n"
            else:
                report += f"❌ Ошибка API: {str(e)[:120]}\n"
        
        results.append(report)
        # Небольшая пауза, чтобы не поймать лимиты Telegram при проверке нескольких каналов
        await asyncio.sleep(0.2)

    # ИСПРАВЛЕНО: Весь итоговый отчет переведен strictly на HTML-теги для parse_mode="HTML"
    final_report = "\n".join(results)
    await message.answer(f"📋 <b>Проверка завершена</b>\n\n{final_report}", parse_mode="HTML")

# ====================== WEB APP & PUBLISH ======================

async def send_post(chat_id: str, text: str, media: List[InputMediaPhoto] = None):
    """Публикация строго одним сообщением с закрытием сессии внутри, если необходимо"""
    try:
        if not media:
            await bot.send_message(
                chat_id, 
                text, 
                parse_mode="HTML", 
                disable_web_page_preview=True
            )
        else:
            # Вынимаем ID фото из первого элемента
            photo_to_send = media[0].media
            await bot.send_photo(
                chat_id, 
                photo_to_send, 
                caption=text, 
                parse_mode="HTML"
            )
    except Exception as e:
        logger.error(f"❌ Ошибка при отправке в чат {chat_id}: {e}")

# --- ОБРАБОТЧИКИ ---

@dp.message(F.web_app_data)
async def handle_web_app(message: types.Message, state: FSMContext):
    if message.from_user.id not in ALLOWED_USER_IDS:
        await message.answer("❌ Доступ запрещён.")
        return

    try:
        payload = json.loads(message.web_app_data.data)
    except (Exception, ValueError):
        await message.answer("❌ Ошибка данных формы.")
        return

    raw_text = payload.get("text", "").strip()
    if not raw_text:
        await message.answer("❌ Текст пустой.")
        return

    # 1. Ограничиваем длину сырого текста под лимиты подписей Telegram (1024 символа)
    if len(raw_text) > 800:
        raw_text = raw_text[:797] + "..."

    # 2. Экранируем пользовательский ввод
    safe_text = escape_html(raw_text)

    # 3. Формируем ссылки
    calendar_title = "Поход: " + (raw_text.split('\n')[0][:50])
    calendar_link = create_google_calendar_link(
        title=calendar_title,
        start_date=payload.get("startDate"),
        n_days=payload.get("nDays", 1),
        description=raw_text
    )

    footer = "\n\n<a href='https://t.me/velotravelru'>Официальный чат велогруппы Меридиан</a>\n#veloMERIDIAN"
    cal_button = f'\n\n<a href="{calendar_link}">📅 Добавить в Google Calendar</a>'
    
    # Итоговый сформированный пост
    post_preview = safe_text + footer + cal_button

    # Вместо state.update_data отправляем готовый текст прямо в интерфейс.
    # Флаг selective=True заставит клавиатуру "Ответить" открыться только у этого юзера.
    await message.answer(
        f"📝 <b>Макет вашего поста сформирован ниже:</b>\n"
        f"=========================\n\n"
        f"{post_preview}\n\n"
        f"=========================\n"
        f"▲ <b>ПРАВИЛА ПУБЛИКАЦИИ:</b> ▲\n"
        f"1. Нажмите пальцем на текст выше и выберите <b>«Ответить» (Reply)</b>.\n"
        f"2. Прикрепите к ответу <b>одно фото</b> или отправьте <b>любой текст</b> для публикации без фото.",
        reply_markup=ForceReply(selective=True),
        parse_mode="HTML",
        disable_web_page_preview=True
    )
    
    # Переводим в стейт (опционально, для фильтрации, но данные там не храним!)
    await state.set_state(HikePublishState.waiting_for_photos)


@dp.message(HikePublishState.waiting_for_photos)
async def handle_publish(message: types.Message, state: FSMContext):
    # Проверка на то, что пользователь действительно ответил на сообщение бота
    if not message.reply_to_message:
        await message.answer("⚠️ Пожалуйста, используйте функцию <b>«Ответить»</b> на сообщение с макетом поста.")
        return

    raw_reply_text = message.reply_to_message.text or ""
    
    # Защитная проверка: проверяем, что это сообщение действительно макет нашего бота
    if "=========================" not in raw_reply_text:
        await message.answer("⚠️ Вы ответили не на сообщение с макетом поста.")
        return

    # Вытаскиваем HTML-текст оригинального макета, отсекая системные инструкции бота.
    # aiogram автоматически сохраняет HTML разметку в .html_text
    original_html = message.reply_to_message.html_text
    try:
        # Извлекаем текст, находящийся строго между разделителями
        parts = original_html.split("=========================\n\n")
        actual_post_html = parts[1].split("\n\n=========================")[0]
    except Exception:
        await message.answer("❌ Не удалось распознать макет поста. Попробуйте открыть форму заново.")
        return

    media = None
    if message.photo:
        # Берем фото максимального качества
        media = [InputMediaPhoto(media=message.photo[-1].file_id)]

    success_count = 0
    for channel_id in CHANNELS:
        await send_post(channel_id, actual_post_html, media)
        success_count += 1
        await asyncio.sleep(0.1)  # Пауза против спам-фильтра Telegram

    await message.answer(
        f"🚀 Успешно опубликовано в {success_count} канал(ах)!", 
        reply_markup=ReplyKeyboardRemove()
    )
    await state.clear()



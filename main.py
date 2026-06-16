import asyncio
from aiogram import Bot, Dispatcher, types
from aiogram.filters import Command
from config import BOT_TOKEN

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

# /start
@dp.message(Command("start"))
async def start(message: types.Message):
    keyboard = types.ReplyKeyboardMarkup(
        keyboard=[
            [types.KeyboardButton(text="🍽️ اختيار مطعم")],
            [types.KeyboardButton(text="🛒 السلة")],
            [types.KeyboardButton(text="📞 مساعدة")]
        ],
        resize_keyboard=True
    )

    await message.answer(
        "مرحبا بك في FoodoralQ 🍔\nاختر من القائمة:",
        reply_markup=keyboard
    )

# زر مساعدة
@dp.message(lambda message: message.text == "📞 مساعدة")
async def help_btn(message: types.Message):
    await message.answer("للمساعدة تواصل مع الإدارة 📩")

# تشغيل البوت
async def main():
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
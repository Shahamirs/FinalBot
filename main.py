from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.types import Message, ReplyKeyboardMarkup, KeyboardButton
from mistralai import Mistral
import asyncio
import logging
import sqlite3
import re
import os
import subprocess
import speech_recognition as sr
from pydub import AudioSegment
from datetime import datetime, date

# ================== ТОКЕНЫ ==================
TOKEN = '8290633374:AAHC23d70BY_7ruOMkEctAnl4YSxkOOrC8k'
MISTRAL_API_KEY = "L1bXIfKxwnrEnooRZZ9ImueMapIOKYBa"

logging.basicConfig(level=logging.INFO)
bot = Bot(TOKEN)
dp = Dispatcher()

client = Mistral(api_key=MISTRAL_API_KEY)
model = "mistral-large-latest"

CURRENCY = "сом"
CURRENCY_SYMBOL = "с"

# ===================== БАЗА =====================
def init_db():
    conn = sqlite3.connect('finance.db')
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS expenses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                category TEXT,
                amount REAL,
                description TEXT,
                type TEXT,
                date TIMESTAMP DEFAULT CURRENT_TIMESTAMP)''')
    conn.commit()
    conn.close()

class FinanceManager:
    def __init__(self, user_id): self.user_id = user_id

    def add_multiple(self, items, type_='expense'):
        conn = sqlite3.connect('finance.db')
        c = conn.cursor()
        for item in items:
            c.execute("INSERT INTO expenses (user_id, category, amount, description, type) VALUES (?, ?, ?, ?, ?)",
                      (self.user_id, item['category'], item['amount'], item['description'], type_))
        conn.commit()
        conn.close()

    def get_detailed_expenses(self, period="current_month"):
        conn = sqlite3.connect('finance.db')
        c = conn.cursor()
        where = "date >= date('now', 'start of month')" if period == "current_month" else "1=1"
        c.execute(f"""SELECT date, category, amount, description, type 
                      FROM expenses WHERE user_id=? AND {where} AND type='expense' 
                      ORDER BY date DESC""", (self.user_id,))
        rows = c.fetchall()
        conn.close()
        return rows

    def get_summary(self):
        conn = sqlite3.connect('finance.db')
        c = conn.cursor()

        c.execute("""SELECT SUM(amount) FROM expenses 
                     WHERE user_id=? AND type='income' 
                     AND date >= date('now', 'start of month')""", (self.user_id,))
        income = c.fetchone()[0] or 0

        c.execute("""SELECT SUM(amount), COUNT(*) FROM expenses 
                     WHERE user_id=? AND type='expense' 
                     AND date >= date('now', 'start of month')""", (self.user_id,))
        row = c.fetchone()
        expenses = row[0] or 0
        exp_count = row[1] or 0

        today = date.today()
        days_passed = today.day
        avg_per_day = expenses / days_passed if days_passed > 0 else 0

        days_in_month = (date(today.year, today.month % 12 + 1, 1) - date(today.year, today.month, 1)).days
        days_left = days_in_month - days_passed
        forecast_expenses = avg_per_day * days_left
        forecast_balance = income - (expenses + forecast_expenses)

        c.execute("""SELECT category, SUM(amount) FROM expenses 
                     WHERE user_id=? AND type='expense' 
                     AND date >= date('now', 'start of month')
                     GROUP BY category ORDER BY 2 DESC LIMIT 5""", (self.user_id,))
        top_cat = c.fetchall()

        conn.close()
        return {
            "income": income, "expenses": expenses, "balance": income - expenses,
            "avg_per_day": avg_per_day, "forecast_balance": forecast_balance,
            "days_left": days_left, "top_cat": top_cat, "exp_count": exp_count
        }

# ===================== ГОЛОС И ПАРСЕР =====================
# (тот же рабочий код, что и раньше — без изменений)

class VoiceProcessor:
    def __init__(self): self.r = sr.Recognizer()
    async def process(self, path):
        try:
            wav = path.replace(".ogg", ".wav")
            subprocess.run(["ffmpeg", "-y", "-i", path, wav, "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
            with sr.AudioFile(wav) as source:
                text = self.r.recognize_google(self.r.record(source), language="ru-RU")
            for f in [path, wav]:
                if os.path.exists(f): os.remove(f)
            return text.lower()
        except: return ""

class TextAnalyzer:
    @staticmethod
    def extract_amounts(text: str):
        text = re.sub(r'\s*(сом|с|kgs)\b', '', text, flags=re.I)
        matches = re.finditer(r'\b\d{1,3}(?:[.\s]\d{3})*(?:[.,]\d+)?\b', text)
        amounts = []
        used = set()
        for m in matches:
            start = m.start()
            if any(start > p and start < p + 15 for p in used): continue
            num = m.group().replace(' ', '').replace('.', '')
            if ',' in num: num = num.replace(',', '.', 1)
            try:
                val = float(num)
                if 1 <= val <= 10_000_000:
                    amounts.append({"amount": val, "pos": start})
                    used.add(start)
            except: pass
        return sorted(amounts, key=lambda x: x["pos"])

    @staticmethod
    def get_category(text, pos):
        window = text[max(0, pos-40):pos+40].lower()
        cats = {
            "еда": ["обед","ужин","кафе","кофе","пицца","ресторан"],
            "продукты": ["продукты","магазин","супермаркет","рынок"],
            "транспорт": ["такси","бензин","автобус","яндекс"],
            "развлечения": ["кино","клуб","игра"],
            "жилье": ["аренда","квартплата","коммуналка","интернет"],
        }
        for cat, words in cats.items():
            if any(w in window for w in words): return cat
        return "прочее"

    async def parse_expenses(self, text):
        amounts = self.extract_amounts(text)
        res = []
        for a in amounts:
            cat = self.get_category(text, a["pos"])
            desc = text[max(0,a["pos"]-30):a["pos"]+30].strip()
            res.append({"category": cat, "amount": a["amount"], "description": desc})
        return res

    async def parse_incomes(self, text):
        amounts = self.extract_amounts(text)
        res = []
        for a in amounts:
            cat = "зарплата" if "зарплат" in text.lower() else "прочее"
            desc = text[max(0,a["pos"]-30):a["pos"]+30].strip()
            res.append({"category": cat, "amount": a["amount"], "description": desc})
        return res

# ===================== КЛАВИАТУРЫ =====================
def main_kb():
    return ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="Статистика"), KeyboardButton(text="Финансовый совет")],
        [KeyboardButton(text="Подробно за месяц")],
        [KeyboardButton(text="Добавить расход"), KeyboardButton(text="Добавить доход")]
    ], resize_keyboard=True)

# ===================== ХЕНДЛЕРЫ =====================
@dp.message(Command("start"))
async def start(msg: Message):
    init_db()
    await msg.answer("Привет! Твой лучший финансовый бот готов\n"
                     "Новые фичи:\n"
                     "• Прогноз до конца месяца\n"
                     "• Полный список всех трат\n"
                     "Просто говори или пиши — я всё пойму",
                     reply_markup=main_kb())

@dp.message(F.text == "Статистика")
async def stats(msg: Message):
    s = FinanceManager(msg.from_user.id).get_summary()
    text = f"За текущий месяц:\n\n"
    text += f"Доходы: {s['income']:.0f} {CURRENCY_SYMBOL}\n"
    text += f"Расходы: {s['expenses']:.0f} {CURRENCY_SYMBOL}\n"
    text += f"Текущий баланс: {s['balance']:.0f} {CURRENCY_SYMBOL}\n\n"
    text += f"Средний расход в день: {s['avg_per_day']:.0f} {CURRENCY_SYMBOL}\n"
    text += f"Осталось дней: {s['days_left']}\n"
    text += f"Прогноз до конца месяца: {s['forecast_balance']:+.0f} {CURRENCY_SYMBOL}\n\n"
    if s['top_cat']:
        text += "Топ трат:\n"
        for cat, amt in s['top_cat']:
            text += f"• {cat}: {amt:.0f} {CURRENCY_SYMBOL}\n"
    await msg.answer(text)

@dp.message(F.text == "Подробно за месяц")
async def detailed(msg: Message):
    rows = FinanceManager(msg.from_user.id).get_detailed_expenses()
    if not rows:
        await msg.answer("Пока нет расходов за этот месяц")
        return

    text = f"Все расходы за месяц ({len(rows)} шт):\n\n"
    total = 0
    for dt, cat, amt, desc, _ in rows[:40]:
        date_str = dt[:10]
        clean_desc = (desc or "").strip()[:50]
        text += f"{date_str} • {cat} • {amt:.0f} {CURRENCY_SYMBOL}"
        if clean_desc: text += f" — {clean_desc}"
        text += "\n"
        total += amt
    text += f"\nИтого: {total:.0f} {CURRENCY_SYMBOL}"
    if len(rows) > 40: text += f"\n…и ещё {len(rows)-40} записей"
    await msg.answer(text)

@dp.message(F.text == "Финансовый совет")
async def advice(msg: Message):
    await msg.answer("Анализирую твои финансы…")
    summary = FinanceManager(msg.from_user.id).get_summary()
    prompt = f"""Ты финансовый советчик для Кыргызстана. Валюта — сом.
Текущий месяц:
Доходы: {summary['income']:.0f}
Расходы: {summary['expenses']:.0f}
Средний расход в день: {summary['avg_per_day']:.0f}
Прогноз к концу месяца: {summary['forecast_balance']:+.0f}

Дай короткий и мотивирующий совет на русском (3–5 предложений)."""
    try:
        resp = client.chat.complete(model=model, messages=[{"role": "user", "content": prompt}])
        await msg.answer(f"Совет:\n\n{resp.choices[0].message.content.strip()}")
    except Exception as e:
        logging.error(e)
        await msg.answer("Mistral сейчас отдыхает. Попробуй позже")

@dp.message(F.text.in_(["Добавить расход", "Добавить доход"]))
async def add_help(msg: Message):
    if msg.text == "Добавить расход":
        await msg.answer("Просто напиши или скажи голосом:\n\n• Такси 350\n• Обед 680, кофе 250\n• 1.500 на продукты")
    else:
        await msg.answer("Напиши или скажи:\n\n• Зарплата 52000\n• Фриланс 15000")


@dp.message(F.voice)
async def voice(msg: Message):
    await msg.answer("Слушаю голосовое…")
    file = await bot.get_file(msg.voice.file_id)
    path = f"v_{msg.from_user.id}.ogg"
    await bot.download_file(file.file_path, path)

    text = await VoiceProcessor().process(path)
    if not text:
        await msg.answer("Не понял речь")
        return

    # Чистим текст от мусора, который ломает парсер
    text = text.strip().lower()
    text = re.sub(r'[.,;]?\s*(и|а|ещё|потом)\s*', ', ', text)  # "обед 500 и такси 300" → "обед 500, такси 300"
    text = re.sub(r'\s+', ' ', text)

    await msg.answer(f"Распознано: {text}")
    await process_text(msg, text)  # ← теперь точно обработает ВСЁ

@dp.message(F.text)
async def text(msg: Message):
    # Список всех кнопок — если нажали на кнопку, не обрабатываем как ввод суммы
    buttons = ["Статистика", "Финансовый совет", "Подробно за месяц", "Добавить расход", "Добавить доход"]
    if msg.text in buttons:
        return
    await process_text(msg, msg.text.lower())


async def process_text(msg: Message, text: str):
    analyzer = TextAnalyzer()

    # Более умная проверка на доход
    income_keywords = ["зарплат", "доход", "получил", "пришел", "пришли", "аванс", "перевод", "зачислили", "фриланс"]
    if any(word in text for word in income_keywords):
        items = await analyzer.parse_incomes(text)
        if items:
            FinanceManager(msg.from_user.id).add_multiple(items, "income")
            total = sum(i["amount"] for i in items)
            await msg.answer(f"Доходы +{total:.0f} {CURRENCY_SYMBOL}\n" +
                             "\n".join(f"• {i['category']}: {i['amount']:.0f} с" for i in items))
            return

    # Если не доход — то расход (или несколько)
    items = await analyzer.parse_expenses(text)
    if not items:
        await msg.answer("Не нашёл ни одной суммы")
        return

    FinanceManager(msg.from_user.id).add_multiple(items, "expense")
    total = sum(i["amount"] for i in items)
    await msg.answer(f"Расходы +{total:.0f} {CURRENCY_SYMBOL}\n" +
                     "\n".join(f"• {i['category']}: {i['amount']:.0f} с" for i in items))

# ===================== ЗАПУСК =====================
async def main():
    init_db()
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
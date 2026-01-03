import asyncio
import logging
import csv
import os
import sqlite3
from datetime import datetime, timedelta
from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery, FSInputFile

# --- Функция для экранирования Markdown ---
def escape_markdown(text):
    """Экранирует специальные символы для Markdown"""
    if text is None:
        return ""
    # Экранируем основные символы Markdown
    escape_chars = r'_*[]()~`>#+-=|{}.!'
    for char in escape_chars:
        text = text.replace(char, f'\\{char}')
    return text

# --- КЛАСС БАЗЫ ДАННЫХ ---

class Database:
    def __init__(self, db_file):
        self.connection = sqlite3.connect(db_file, check_same_thread=False)
        self.cursor = self.connection.cursor()
        self.create_tables()
        self.patch_database()

    def create_tables(self):
        with self.connection:
            self.cursor.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    user_id INTEGER PRIMARY KEY,
                    username TEXT,
                    balance REAL DEFAULT 0.0,
                    priority INTEGER DEFAULT 0,
                    total_numbers INTEGER DEFAULT 0,
                    is_banned INTEGER DEFAULT 0
                )
            """)
            self.cursor.execute("""
                CREATE TABLE IF NOT EXISTS tariffs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT,
                    price REAL,
                    duration_min INTEGER DEFAULT 25,
                    is_active INTEGER DEFAULT 1
                )
            """)
            self.cursor.execute("""
                CREATE TABLE IF NOT EXISTS numbers (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER,
                    phone TEXT,
                    tariff_id INTEGER,
                    status TEXT DEFAULT 'Ожидание', 
                    is_priority INTEGER DEFAULT 0,
                    created_at TIMESTAMP,
                    started_at TIMESTAMP,
                    finished_at TIMESTAMP,
                    FOREIGN KEY (user_id) REFERENCES users (user_id)
                )
            """)
            self.cursor.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
            self.cursor.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('priority_price', '5.0')")
            self.cursor.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('priority_name', 'ПРИОРИТЕТ')")
            self.cursor.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('fake_queue', '0')")
            self.cursor.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('night_mode', '0')")
            self.cursor.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('weekend_mode', '0')")
            self.cursor.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('system_message', '')")

            self.cursor.execute("SELECT COUNT(*) FROM tariffs")
            if self.cursor.fetchone()[0] == 0:
                default_tariffs = [('ХОЛД', 16.0, 60, 1), ('БХ', 7.0, 15, 1), ('БХУШКА', 8.0, 30, 1)]
                self.cursor.executemany(
                    "INSERT INTO tariffs (name, price, duration_min, is_active) VALUES (?, ?, ?, ?)", 
                    default_tariffs
                )

    def patch_database(self):
        try: self.cursor.execute("ALTER TABLE users ADD COLUMN is_banned INTEGER DEFAULT 0")
        except: pass
        try: self.cursor.execute("ALTER TABLE tariffs ADD COLUMN is_active INTEGER DEFAULT 1")
        except: pass
        try: self.cursor.execute("ALTER TABLE numbers ADD COLUMN is_priority INTEGER DEFAULT 0")
        except: pass
        # Исправляем тип tariff_id если он TEXT
        try: 
            self.cursor.execute("ALTER TABLE numbers ADD COLUMN tariff_id_new INTEGER")
            self.cursor.execute("UPDATE numbers SET tariff_id_new = CAST(tariff_id AS INTEGER) WHERE tariff_id IS NOT NULL")
            self.cursor.execute("ALTER TABLE numbers DROP COLUMN tariff_id")
            self.cursor.execute("ALTER TABLE numbers RENAME COLUMN tariff_id_new TO tariff_id")
        except: 
            pass

    # Режимы работы
    def get_night_mode(self):
        """Получить статус ночного режима"""
        res = self.cursor.execute("SELECT value FROM settings WHERE key = 'night_mode'").fetchone()
        return int(res[0]) if res else 0

    def set_night_mode(self, status):
        """Включить/выключить ночной режим"""
        with self.connection:
            self.cursor.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('night_mode', ?)", (str(status),))

    def get_weekend_mode(self):
        """Получить статус режима выходных"""
        res = self.cursor.execute("SELECT value FROM settings WHERE key = 'weekend_mode'").fetchone()
        return int(res[0]) if res else 0

    def set_weekend_mode(self, status):
        """Включить/выключить режим выходных"""
        with self.connection:
            self.cursor.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('weekend_mode', ?)", (str(status),))

    def get_system_message(self):
        """Получить системное сообщение"""
        res = self.cursor.execute("SELECT value FROM settings WHERE key = 'system_message'").fetchone()
        return res[0] if res else ""

    def set_system_message(self, message):
        """Установить системное сообщение"""
        with self.connection:
            self.cursor.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('system_message', ?)", (str(message),))

    def is_system_closed(self):
        """Проверить, закрыта ли система"""
        night_mode = self.get_night_mode()
        weekend_mode = self.get_weekend_mode()
        
        # Если включен режим выходных
        if weekend_mode == 1:
            return True, "🚫 **СИСТЕМА ЗАКРЫТА: Режим выходных**\n\n📅 Прием номеров временно приостановлен. Следите за обновлениями в канале."
        
        # Если включен ночной режим
        if night_mode == 1:
            current_hour = datetime.now().hour
            if current_hour >= 22 or current_hour < 10:  # Ночь с 22:00 до 10:00
                return True, "🌙 **СИСТЕМА ЗАКРЫТА: Ночной режим**\n\n⏰ Прием номеров возобновится в 10:00. Хороших снов!"
        
        return False, ""

    # Фейковая очередь
    def get_fake_queue(self):
        """Получить текущее значение фейковой очереди"""
        res = self.cursor.execute("SELECT value FROM settings WHERE key = 'fake_queue'").fetchone()
        return int(res[0]) if res else 0

    def set_fake_queue(self, count):
        """Установить значение фейковой очереди"""
        with self.connection:
            self.cursor.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('fake_queue', ?)", (str(count),))

    def get_queue_count(self):
        """Получить общее количество (реальное + фейковое)"""
        real_res = self.cursor.execute("SELECT COUNT(*) FROM numbers WHERE status = 'Ожидание'").fetchone()
        real_count = real_res[0] if real_res else 0
        
        fake_count = self.get_fake_queue()
        
        return real_count + fake_count

    def get_real_queue_count(self):
        """Получить только реальное количество (без фейкового)"""
        res = self.cursor.execute("SELECT COUNT(*) FROM numbers WHERE status = 'Ожидание'").fetchone()
        return res[0] if res else 0

    def toggle_ban(self, user_id, ban_status):
        with self.connection:
            self.cursor.execute("UPDATE users SET is_banned = ? WHERE user_id = ?", (ban_status, user_id))

    def is_user_banned(self, user_id):
        res = self.cursor.execute("SELECT is_banned FROM users WHERE user_id = ?", (user_id,)).fetchone()
        return res and res[0] == 1

    def toggle_tariff_status(self, tariff_id):
        with self.connection:
            self.cursor.execute("UPDATE tariffs SET is_active = 1 - is_active WHERE id = ?", (tariff_id,))

    def get_active_tariffs(self):
        """Получить активные тарифы с учетом режимов"""
        is_closed, _ = self.is_system_closed()
        if is_closed:
            return []  # Возвращаем пустой список, если система закрыта
        return self.cursor.execute("SELECT id, name, price, duration_min FROM tariffs WHERE is_active = 1").fetchall()

    def get_all_tariffs_admin(self):
        return self.cursor.execute("SELECT id, name, price, duration_min, is_active FROM tariffs").fetchall()

    def get_priority_settings(self):
        price = self.cursor.execute("SELECT value FROM settings WHERE key = 'priority_price'").fetchone()
        name = self.cursor.execute("SELECT value FROM settings WHERE key = 'priority_name'").fetchone()
        return (float(price[0]) if price else 5.0, name[0] if name else "ПРИОРИТЕТ")

    def set_priority_price(self, price):
        with self.connection:
            self.cursor.execute("UPDATE settings SET value = ? WHERE key = 'priority_price'", (str(price),))

    def set_priority_name(self, name):
        with self.connection:
            self.cursor.execute("UPDATE settings SET value = ? WHERE key = 'priority_name'", (str(name),))

    def add_user(self, user_id, username):
        with self.connection:
            self.cursor.execute("INSERT OR IGNORE INTO users (user_id, username) VALUES (?, ?)", (user_id, username))
            self.cursor.execute("UPDATE users SET username = ? WHERE user_id = ?", (username, user_id))

    def get_user_stats(self, user_id):
        res = self.cursor.execute("SELECT total_numbers, balance FROM users WHERE user_id = ?", (user_id,)).fetchone()
        return res if res else (0, 0.0)

    def get_all_users_ids(self):
        res = self.cursor.execute("SELECT user_id FROM users").fetchall()
        return [row[0] for row in res]

    def is_admin(self, user_id):
        """Проверяет, является ли пользователь оператором (priority >= 1)"""
        res = self.cursor.execute("SELECT priority FROM users WHERE user_id = ?", (user_id,)).fetchone()
        return res and res[0] >= 1
    
    def add_admin(self, user_id):
        with self.connection:
            # Проверяем, не является ли уже оператором
            res = self.cursor.execute("SELECT priority FROM users WHERE user_id = ?", (user_id,)).fetchone()
            if res and res[0] >= 1:
                return False  # Уже оператор
            
            # Сначала добавляем пользователя, если его нет
            self.cursor.execute("INSERT OR IGNORE INTO users (user_id, priority) VALUES (?, 1)", (user_id,))
            # Затем устанавливаем приоритет
            self.cursor.execute("UPDATE users SET priority = 1 WHERE user_id = ?", (user_id,))
            return True

    def remove_admin(self, user_id):
        with self.connection:
            self.cursor.execute("UPDATE users SET priority = 0 WHERE user_id = ?", (user_id,))

    def get_admins_list(self):
        return self.cursor.execute("SELECT user_id, username FROM users WHERE priority >= 1").fetchall()

    def update_tariff_full(self, tariff_id, new_name, new_price, new_duration):
        with self.connection:
            self.cursor.execute(
                "UPDATE tariffs SET name = ?, price = ?, duration_min = ? WHERE id = ?", 
                (new_name, new_price, new_duration, tariff_id)
            )

    def add_number(self, user_id, phone, tariff_id, is_priority=0):
        with self.connection:
            now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            # Преобразуем tariff_id в int
            tariff_id_int = int(tariff_id) if tariff_id else 0
            self.cursor.execute(
                "INSERT INTO numbers (user_id, phone, tariff_id, status, is_priority, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (user_id, phone, tariff_id_int, 'Ожидание', is_priority, now)
            )
            self.cursor.execute("UPDATE users SET total_numbers = total_numbers + 1 WHERE user_id = ?", (user_id,))

    def clear_all_queue(self):
        with self.connection:
            self.cursor.execute("DELETE FROM numbers WHERE status = 'Ожидание'")

    def get_next_number_from_queue(self):
        result = self.cursor.execute("""
            SELECT n.id, n.phone, n.user_id, u.username, n.is_priority 
            FROM numbers n 
            LEFT JOIN users u ON n.user_id = u.user_id 
            WHERE n.status = 'Ожидание' 
            ORDER BY n.is_priority DESC, n.created_at ASC LIMIT 1
        """).fetchone()
        
        # Для отладки
        # if result:
        #     print(f"DEBUG: Найден номер - ID: {result[0]}, Phone: {result[1]}")
        # else:
        #     print("DEBUG: Очередь пуста")
        
        return result

    def set_number_vstal(self, number_id):
        with self.connection:
            now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            self.cursor.execute("UPDATE numbers SET status = 'В работе', started_at = ? WHERE id = ?", (now, number_id))
            # Получаем полную информацию о номере для обновления интерфейса
            res = self.cursor.execute("""
                SELECT n.phone, n.user_id, u.username, n.is_priority 
                FROM numbers n 
                LEFT JOIN users u ON n.user_id = u.user_id 
                WHERE n.id = ?
            """, (number_id,)).fetchone()
            return res if res else None

    def set_number_slet(self, number_id):
        with self.connection:
            res = self.cursor.execute("""
                SELECT n.started_at, n.user_id, t.duration_min 
                FROM numbers n 
                JOIN tariffs t ON n.tariff_id = t.id 
                WHERE n.id = ?
            """, (number_id,)).fetchone()
            
            if not res or not res[0]: return None
            
            start_time = datetime.strptime(str(res[0]).split('.')[0], '%Y-%m-%d %H:%M:%S')
            target_dur = res[2]
            diff_seconds = (datetime.now() - start_time).total_seconds()
            minutes = int(diff_seconds // 60)
            seconds = int(diff_seconds % 60)
            
            time_str = f"{minutes}м {seconds}с"
            final_status = f"ОТСТОЯЛ ({time_str})" if minutes >= target_dur else f"СЛЕТ ({time_str})"
            finish_now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            
            self.cursor.execute("UPDATE numbers SET status = ?, finished_at = ? WHERE id = ?", (final_status, finish_now, number_id))
            return {"user_id": res[1], "status": final_status, "time": time_str}

    def delete_number_with_error(self, number_id):
        with self.connection:
            res = self.cursor.execute("SELECT user_id FROM numbers WHERE id = ?", (number_id,)).fetchone()
            self.cursor.execute("DELETE FROM numbers WHERE id = ?", (number_id,))
            return res[0] if res else None

    def get_user_archive(self, user_id):
        return self.cursor.execute("""
            SELECT n.phone, n.status, n.finished_at, t.name
            FROM numbers n
            LEFT JOIN tariffs t ON n.tariff_id = t.id
            WHERE n.user_id = ? AND (n.status LIKE 'ОТСТОЯЛ%' OR n.status LIKE 'СЛЕТ%')
            ORDER BY n.id DESC LIMIT 15
        """, (user_id,)).fetchall()

    def get_all_numbers_raw(self):
        return self.cursor.execute("""
            SELECT n.id, n.phone, u.username, n.status, t.name, n.created_at, n.finished_at
            FROM numbers n 
            LEFT JOIN users u ON n.user_id = u.user_id
            LEFT JOIN tariffs t ON n.tariff_id = t.id
            ORDER BY n.created_at DESC
        """).fetchall()

    def get_all_numbers_limit(self, limit=10):
        return self.cursor.execute("""
            SELECT n.phone, u.username, n.status, t.name 
            FROM numbers n
            LEFT JOIN users u ON n.user_id = u.user_id
            LEFT JOIN tariffs t ON n.tariff_id = t.id
            ORDER BY n.created_at DESC
            LIMIT ?
        """, (limit,)).fetchall()

    def get_user_position(self, user_id):
        target = self.cursor.execute("""
            SELECT created_at, is_priority 
            FROM numbers 
            WHERE user_id = ? AND status = 'Ожидание' 
            ORDER BY is_priority DESC, created_at ASC LIMIT 1
        """, (user_id,)).fetchone()
        
        if not target: return None
            
        t_created, t_priority = target

        if t_priority == 1:
            res = self.cursor.execute("""
                SELECT COUNT(*) FROM numbers 
                WHERE status = 'Ожидание' AND is_priority = 1 AND created_at < ?
            """, (t_created,)).fetchone()
        else:
            res = self.cursor.execute("""
                SELECT COUNT(*) FROM numbers 
                WHERE status = 'Ожидание' AND (is_priority = 1 OR (is_priority = 0 AND created_at < ?))
            """, (t_created,)).fetchone()
        
        fake_count = self.get_fake_queue()
        
        if t_priority == 0:
            return res[0] + 1 + fake_count if res else 1 + fake_count
        else:
            return res[0] + 1 if res else 1

# --- КОНФИГУРАЦИЯ БОТА ---

TOKEN = "8168150477:AAGX0s9L3KTIBB0X-wuFke7AIVUPcXaBigU"
ADMIN_IDS = [8260066747] 

bot = Bot(token=TOKEN)
dp = Dispatcher()
db = Database("bot_database.db")

class Form(StatesGroup):
    waiting_for_number = State()
    waiting_for_new_admin_id = State()
    waiting_for_broadcast_text = State()
    waiting_for_tariff_price = State()
    waiting_for_reply_text = State()
    waiting_for_tariff_name = State()
    waiting_for_tariff_duration = State()
    waiting_for_priority_price = State()
    waiting_for_priority_name = State()
    waiting_for_ban_id = State()
    waiting_for_fake_queue_count = State()
    waiting_for_system_message = State()

# --- КЛАВИАТУРЫ ---

def get_main_menu():
    is_closed, message = db.is_system_closed()
    system_message = db.get_system_message()
    
    if is_closed:
        return InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="❌ Система временно закрыта", callback_data="system_closed_info")],
            [InlineKeyboardButton(text="👤 Мой профиль", callback_data="profile")],
            [InlineKeyboardButton(text="📂 Архив", callback_data="archive")],
            [InlineKeyboardButton(text="📞 Техподдержка", url="https://t.me/magic_work_official")]
        ])
    
    buttons = [
        [InlineKeyboardButton(text="📱 Сдать номер 😁", callback_data="give_number")],
        [InlineKeyboardButton(text="📊 Текущая очередь", callback_data="queue"),
         InlineKeyboardButton(text="📂 Архив", callback_data="archive")],
        [InlineKeyboardButton(text="👤 Мой профиль", callback_data="profile")],
        [InlineKeyboardButton(text="💰 Тарифы", callback_data="show_tariffs")],
        [InlineKeyboardButton(text="📞 Техподдержка", url="https://t.me/magic_work_official")]
    ]
    
    if system_message:
        buttons.insert(0, [InlineKeyboardButton(text="📢 Важно!", callback_data="show_system_message")])
    
    return InlineKeyboardMarkup(inline_keyboard=buttons)

def get_admin_keyboard(is_super_admin: bool):
    buttons = [
        [InlineKeyboardButton(text="🚀 ВЗЯТЬ НОМЕР", callback_data="admin_take_fast")],
        [InlineKeyboardButton(text="📂 База номеров", callback_data="admin_base")],
        [InlineKeyboardButton(text="⚙️ Управление тарифами", callback_data="admin_tariffs")]
    ]
    if is_super_admin:
        buttons.append([InlineKeyboardButton(text="🌙 Управление режимами", callback_data="admin_modes")])
        buttons.append([InlineKeyboardButton(text="🎭 Управление фейковой очередью", callback_data="admin_fake_queue")])
        buttons.append([InlineKeyboardButton(text="⭐ Настройка Приоритета", callback_data="admin_edit_priority")])
        buttons.append([InlineKeyboardButton(text="🚫 Управление банами", callback_data="admin_ban_menu")])
        buttons.append([InlineKeyboardButton(text="📊 Сколько очереди", callback_data="admin_count_queue"),
                        InlineKeyboardButton(text="🗑 Очистить очередь", callback_data="admin_clear_queue_start")])
        buttons.append([InlineKeyboardButton(text="📢 Рассылка", callback_data="admin_broadcast")])
        buttons.append([
            InlineKeyboardButton(text="➕ Добавить оператора", callback_data="admin_add_new"),
            InlineKeyboardButton(text="➖ Снять оператора", callback_data="admin_remove_start")
        ])
        buttons.append([InlineKeyboardButton(text="📋 Список админов", callback_data="admin_list")])
    
    buttons.append([InlineKeyboardButton(text="⬅️ Назад в меню", callback_data="back_to_main")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)

# ============================================
# КОМАНДЫ И ОБРАБОТЧИКИ ДЛЯ ПОЛЬЗОВАТЕЛЕЙ
# ============================================

@dp.message(CommandStart())
async def start_cmd(message: types.Message):
    """Обработчик команды /start"""
    if db.is_user_banned(message.from_user.id): 
        return
    
    db.add_user(message.from_user.id, message.from_user.username)
    
    is_closed, closed_message = db.is_system_closed()
    system_message = db.get_system_message()
    
    welcome_text = "👋 **Добро пожаловать в Magic Work Team!**\n\nЗдесь вы можете сдавать номера для проверки. Выберите действие:"
    
    if is_closed:
        welcome_text = f"{closed_message}\n\n{welcome_text}"
    elif system_message:
        welcome_text = f"📢 **Важное сообщение:**\n{system_message}\n\n{welcome_text}"
    
    await message.answer(welcome_text, reply_markup=get_main_menu(), parse_mode="Markdown")

@dp.message(Command("menu"))
async def menu_cmd(message: types.Message):
    """Команда /menu - показать главное меню"""
    if db.is_user_banned(message.from_user.id): 
        return
    
    is_closed, closed_message = db.is_system_closed()
    system_message = db.get_system_message()
    
    welcome_text = "🏠 **Главное меню**\n\nВыберите действие:"
    
    if is_closed:
        welcome_text = f"{closed_message}\n\n{welcome_text}"
    elif system_message:
        welcome_text = f"📢 **Важное сообщение:**\n{system_message}\n\n{welcome_text}"
    
    await message.answer(welcome_text, reply_markup=get_main_menu(), parse_mode="Markdown")

@dp.message(Command("profile"))
async def profile_cmd(message: types.Message):
    """Команда /profile - показать профиль"""
    if db.is_user_banned(message.from_user.id): 
        return
    
    stats = db.get_user_stats(message.from_user.id)
    text = (f"👤 **Ваш профиль**\n\n"
            f"📝 **Имя:** @{message.from_user.username or 'User'}\n"
            f"🆔 **ID:** `{message.from_user.id}`\n\n"
            f"📊 **Статистика:**\n"
            f"• Сдано номеров: **{stats[0]}**\n"
            f"• Баланс: **${stats[1]}**")
    
    await message.answer(text, reply_markup=get_main_menu(), parse_mode="Markdown")

@dp.message(Command("archive"))
async def archive_cmd(message: types.Message):
    """Команда /archive - показать архив номеров"""
    if db.is_user_banned(message.from_user.id): 
        return
    
    data = db.get_user_archive(message.from_user.id)
    
    if not data:
        text = "📂 **Архив пуст**\n\nУ вас пока нет завершенных номеров."
    else:
        text = "📂 **История номеров** (последние 15):\n\n"
        for i in data:
            emo = "✅" if "ОТСТОЯЛ" in i[1] else "❌"
            time_part = i[2].split()[1][:5] if i[2] else "—"
            text += f"{emo} `{i[0]}` | {i[3]} | {i[1]} | {time_part}\n"
    
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ Назад в меню", callback_data="back_to_main")]
    ])
    
    await message.answer(text, reply_markup=kb, parse_mode="Markdown")

@dp.message(Command("queue"))
async def queue_cmd(message: types.Message):
    """Команда /queue - показать текущую очередь"""
    if db.is_user_banned(message.from_user.id): 
        return
    
    user_id = message.from_user.id
    total_count = db.get_queue_count()
    user_pos = db.get_user_position(user_id)
    user_numbers_count = db.cursor.execute("SELECT COUNT(*) FROM numbers WHERE user_id = ? AND status = 'Ожидание'", (user_id,)).fetchone()[0]
    
    text = f"📊 **Текущая очередь**\n\n"
    text += f"🔢 **Всего номеров в ожидании:** {total_count}\n\n"
    
    if user_numbers_count > 0:
        text += f"👤 **Ваших номеров в очереди:** {user_numbers_count}\n"
        text += f"📍 **Позиция ближайшего номера:** {user_pos}-й\n\n"
        text += f"⏳ **Ожидайте уведомления от оператора.**"
    else:
        text += "📭 **Ваших номеров сейчас нет в очереди.**"
    
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📱 Сдать номер", callback_data="give_number")],
        [InlineKeyboardButton(text="⬅️ Назад в меню", callback_data="back_to_main")]
    ])
    
    await message.answer(text, reply_markup=kb, parse_mode="Markdown")

@dp.message(Command("give"))
async def give_cmd(message: types.Message):
    """Команда /give - сдать номер"""
    if db.is_user_banned(message.from_user.id): 
        return
    
    is_closed, closed_message = db.is_system_closed()
    if is_closed:
        await message.answer(closed_message, reply_markup=get_main_menu(), parse_mode="Markdown")
        return
    
    tariffs = db.get_active_tariffs()
    p_price, p_name = db.get_priority_settings()
    
    if not tariffs:
        await message.answer("❌ На данный момент нет доступных тарифов.", reply_markup=get_main_menu())
        return
    
    buttons = []
    for t in tariffs:
        buttons.append([InlineKeyboardButton(text=f"{t[1]} ({t[3]}м/${t[2]})", callback_data=f"tariff_{t[0]}_0")])
        total_p_price = t[2] + p_price
        buttons.append([InlineKeyboardButton(text=f"⭐ {p_name} (${total_p_price})", callback_data=f"tariff_{t[0]}_1")])
    
    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="back_to_main")])
    
    await message.answer("💰 **Выберите тип сдачи номера:**", 
                        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))

@dp.message(Command("tariffs"))
async def tariffs_cmd(message: types.Message):
    """Команда /tariffs - показать доступные тарифы"""
    if db.is_user_banned(message.from_user.id): 
        return
    
    is_closed, closed_message = db.is_system_closed()
    if is_closed:
        await message.answer(closed_message, reply_markup=get_main_menu(), parse_mode="Markdown")
        return
    
    tariffs = db.get_active_tariffs()
    p_price, p_name = db.get_priority_settings()
    
    if not tariffs:
        await message.answer("❌ На данный момент нет доступных тарифов.", reply_markup=get_main_menu())
        return
    
    text = "💰 **Доступные тарифы:**\n\n"
    for t in tariffs:
        text += f"📱 **{t[1]}**\n"
        text += f"   ⏱ Время: {t[3]} минут\n"
        text += f"   💰 Цена: ${t[2]}\n"
        text += f"   ⭐ {p_name}: ${t[2] + p_price}\n\n"
    
    buttons = [
        [InlineKeyboardButton(text="📱 Сдать номер", callback_data="give_number")],
        [InlineKeyboardButton(text="⬅️ Назад в меню", callback_data="back_to_main")]
    ]
    
    await message.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons), parse_mode="Markdown")

@dp.message(Command("help"))
async def help_cmd(message: types.Message):
    """Команда /help - помощь"""
    if db.is_user_banned(message.from_user.id): 
        return
    
    help_text = (
        "🆘 **Помощь по командам**\n\n"
        "📋 **Основные команды:**\n"
        "• /start - Начать работу с ботом\n"
        "• /menu - Главное меню\n"
        "• /profile - Мой профиль\n"
        "• /give - Сдать номер\n"
        "• /queue - Текущая очередь\n"
        "• /archive - История номеров\n"
        "• /tariffs - Доступные тарифы\n"
        "• /help - Эта справка\n\n"
        "📞 **Техподдержка:** @magic_work_official\n\n"
        "⚡ **Быстрые действия через кнопки:**\n"
        "Используйте кнопки меню для быстрого доступа ко всем функциям!"
    )
    
    await message.answer(help_text, reply_markup=get_main_menu(), parse_mode="Markdown")

# ============================================
# КОМАНДЫ ДЛЯ АДМИНИСТРАТОРОВ
# ============================================

@dp.message(Command("admin"))
async def admin_cmd(message: types.Message):
    """Команда /admin - админ-панель"""
    user_id = message.from_user.id
    is_super = user_id in ADMIN_IDS
    if is_super or db.is_admin(user_id):
        await message.answer("🔧 **Админ-панель**", reply_markup=get_admin_keyboard(is_super), parse_mode="Markdown")
    else:
        await message.answer("❌ У вас нет прав доступа.")

@dp.message(Command("number"))
async def number_cmd(message: types.Message):
    """Команда /number - взять следующий номер из очереди"""
    user_id = message.from_user.id
    
    # Проверяем права: супер-админ или оператор
    if user_id not in ADMIN_IDS and not db.is_admin(user_id):
        await message.answer("❌ У вас нет прав доступа к этой команде.")
        return

    number = db.get_next_number_from_queue()
    if not number:
        await message.answer("📭 **Очередь пуста.**", parse_mode="Markdown")
        return

    n_id, phone, u_id, username, is_prio = number
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Встал", callback_data=f"vstal_{n_id}"),
         InlineKeyboardButton(text="❌ Слет / Отстоял", callback_data=f"slet_{n_id}")],
        [InlineKeyboardButton(text="💬 Ответить", callback_data=f"reply_{n_id}"),
         InlineKeyboardButton(text="⏭ Ошибка / Удалить", callback_data=f"err_{n_id}")]
    ])
    
    _, p_name = db.get_priority_settings()
    prio_label = f"⭐ [{p_name}] " if is_prio else ""
    
    # Экранируем спецсимволы
    safe_phone = escape_markdown(phone)
    safe_username = escape_markdown(username or 'User')
    
    text = f"{prio_label}📱 **Номер:** `{safe_phone}`\n👤 От: @{safe_username} (ID: `{u_id}`)"
    
    # ИСПРАВЛЕНО: parse_mode вместо parse_modes
    await message.answer(text, reply_markup=kb, parse_mode="Markdown")

@dp.message(Command("stats"))
async def stats_cmd(message: types.Message):
    """Команда /stats - статистика системы"""
    user_id = message.from_user.id
    if user_id not in ADMIN_IDS and not db.is_admin(user_id):
        await message.answer("❌ У вас нет прав доступа.")
        return
    
    total_count = db.get_queue_count()
    real_count = db.get_real_queue_count()
    fake_count = db.get_fake_queue()
    
    # Статистика по пользователям
    total_users = db.cursor.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    active_users = db.cursor.execute("SELECT COUNT(DISTINCT user_id) FROM numbers WHERE created_at > datetime('now', '-7 days')").fetchone()[0]
    
    # Статистика по номерам
    today = datetime.now().strftime('%Y-%m-%d')
    numbers_today = db.cursor.execute("SELECT COUNT(*) FROM numbers WHERE DATE(created_at) = ?", (today,)).fetchone()[0]
    numbers_total = db.cursor.execute("SELECT COUNT(*) FROM numbers").fetchone()[0]
    
    text = (
        f"📊 **Статистика системы**\n\n"
        f"👥 **Пользователи:**\n"
        f"   • Всего: {total_users}\n"
        f"   • Активных (7 дней): {active_users}\n\n"
        f"📱 **Номера:**\n"
        f"   • Сегодня: {numbers_today}\n"
        f"   • Всего: {numbers_total}\n\n"
        f"⏳ **Очередь:**\n"
        f"   • Всего: {total_count}\n"
        f"   • Реальных: {real_count}\n"
        f"   • Фейковых: {fake_count}\n\n"
        f"⚙️ **Режимы:**\n"
        f"   • Ночной: {'✅ ВКЛ' if db.get_night_mode() else '❌ ВЫКЛ'}\n"
        f"   • Выходные: {'✅ ВКЛ' if db.get_weekend_mode() else '❌ ВЫКЛ'}"
    )
    
    await message.answer(text, parse_mode="Markdown")

@dp.message(Command("base"))
async def base_cmd(message: types.Message):
    """Команда /base - показать базу номеров"""
    user_id = message.from_user.id
    if user_id not in ADMIN_IDS and not db.is_admin(user_id):
        await message.answer("❌ У вас нет прав доступа.")
        return
    
    nums = db.get_all_numbers_limit(10)
    text = "📂 **Последние 10 номеров:**\n\n"
    for n in nums:
        safe_phone = escape_markdown(n[0])
        safe_username = escape_markdown(n[1] or '—')
        text += f"📞 `{safe_phone}` | 👤 @{safe_username} | 📊 {n[2]} | 📦 {n[3]}\n"
    
    kb = [
        [InlineKeyboardButton(text="📥 Скачать полную базу", callback_data="csv")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="admin_panel_back")]
    ]
    await message.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb), parse_mode="Markdown")

# ============================================
# ОБРАБОТЧИКИ КНОПОК ПОЛЬЗОВАТЕЛЕЙ
# ============================================

@dp.callback_query(F.data == "back_to_main")
async def back_to_main_handler(callback: CallbackQuery):
    """Кнопка возврата в главное меню"""
    if db.is_user_banned(callback.from_user.id): 
        return
    
    is_closed, closed_message = db.is_system_closed()
    system_message = db.get_system_message()
    
    welcome_text = "🏠 **Главное меню**\n\nВыберите действие:"
    
    if is_closed:
        welcome_text = f"{closed_message}\n\n{welcome_text}"
    elif system_message:
        welcome_text = f"📢 **Важное сообщение:**\n{system_message}\n\n{welcome_text}"
    
    await callback.message.edit_text(welcome_text, reply_markup=get_main_menu(), parse_mode="Markdown")

@dp.callback_query(F.data == "system_closed_info")
async def system_closed_info_handler(callback: CallbackQuery):
    """Информация о закрытии системы"""
    is_closed, closed_message = db.is_system_closed()
    if is_closed:
        await callback.answer(closed_message, show_alert=True)
    else:
        await callback.answer("✅ Система открыта", show_alert=True)

@dp.callback_query(F.data == "show_system_message")
async def show_system_message_handler(callback: CallbackQuery):
    """Показать системное сообщение"""
    system_message = db.get_system_message()
    if system_message:
        await callback.answer(f"📢 {system_message}", show_alert=True)
    else:
        await callback.answer("Нет системных сообщений", show_alert=True)

@dp.callback_query(F.data == "show_tariffs")
async def show_tariffs_handler(callback: CallbackQuery):
    """Показать тарифы через кнопку"""
    if db.is_user_banned(callback.from_user.id): 
        return
    
    is_closed, closed_message = db.is_system_closed()
    if is_closed:
        await callback.message.edit_text(closed_message, reply_markup=get_main_menu(), parse_mode="Markdown")
        return
    
    tariffs = db.get_active_tariffs()
    p_price, p_name = db.get_priority_settings()
    
    if not tariffs:
        await callback.answer("❌ На данный момент нет доступных тарифов.", show_alert=True)
        return
    
    text = "💰 **Доступные тарифы:**\n\n"
    for t in tariffs:
        text += f"📱 **{t[1]}**\n"
        text += f"   ⏱ Время: {t[3]} минут\n"
        text += f"   💰 Цена: ${t[2]}\n"
        text += f"   ⭐ {p_name}: ${t[2] + p_price}\n\n"
    
    buttons = [
        [InlineKeyboardButton(text="📱 Сдать номер", callback_data="give_number")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="back_to_main")]
    ]
    
    await callback.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons), parse_mode="Markdown")

@dp.callback_query(F.data == "profile")
async def profile_button_handler(callback: CallbackQuery):
    """Обработчик кнопки профиля"""
    if db.is_user_banned(callback.from_user.id): 
        return
    
    stats = db.get_user_stats(callback.from_user.id)
    text = (f"👤 **Ваш профиль**\n\n"
            f"📝 **Имя:** @{callback.from_user.username or 'User'}\n"
            f"🆔 **ID:** `{callback.from_user.id}`\n\n"
            f"📊 **Статистика:**\n"
            f"• Сдано номеров: **{stats[0]}**\n"
            f"• Баланс: **${stats[1]}**")
    
    await callback.message.edit_text(text, reply_markup=get_main_menu(), parse_mode="Markdown")

@dp.callback_query(F.data == "archive")
async def archive_button_handler(callback: CallbackQuery):
    """Обработчик кнопки архива"""
    if db.is_user_banned(callback.from_user.id): 
        return
    
    data = db.get_user_archive(callback.from_user.id)
    
    if not data:
        text = "📂 **Архив пуст**\n\nУ вас пока нет завершенных номеров."
    else:
        text = "📂 **История номеров** (последние 15):\n\n"
        for i in data:
            emo = "✅" if "ОТСТОЯЛ" in i[1] else "❌"
            time_part = i[2].split()[1][:5] if i[2] else "—"
            safe_phone = escape_markdown(i[0])
            text += f"{emo} `{safe_phone}` | {i[3]} | {i[1]} | {time_part}\n"
    
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="back_to_main")]
    ])
    
    await callback.message.edit_text(text, reply_markup=kb, parse_mode="Markdown")

@dp.callback_query(F.data == "queue")
async def queue_button_handler(callback: CallbackQuery):
    """Обработчик кнопки очереди"""
    if db.is_user_banned(callback.from_user.id): 
        return
    
    user_id = callback.from_user.id
    total_count = db.get_queue_count()
    user_pos = db.get_user_position(user_id)
    user_numbers_count = db.cursor.execute("SELECT COUNT(*) FROM numbers WHERE user_id = ? AND status = 'Ожидание'", (user_id,)).fetchone()[0]
    
    text = f"📊 **Текущая очередь**\n\n"
    text += f"🔢 **Всего номеров в ожидании:** {total_count}\n\n"
    
    if user_numbers_count > 0:
        text += f"👤 **Ваших номеров в очереди:** {user_numbers_count}\n"
        text += f"📍 **Позиция ближайшего номера:** {user_pos}-й\n\n"
        text += f"⏳ **Ожидайте уведомления от оператора.**"
    else:
        text += "📭 **Ваших номеров сейчас нет в очереди.**"
    
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📱 Сдать номер", callback_data="give_number")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="back_to_main")]
    ])
    
    await callback.message.edit_text(text, reply_markup=kb, parse_mode="Markdown")

@dp.callback_query(F.data == "give_number")
async def give_number_button_handler(callback: CallbackQuery):
    """Обработчик кнопки сдать номер"""
    if db.is_user_banned(callback.from_user.id): 
        return
    
    is_closed, closed_message = db.is_system_closed()
    if is_closed:
        await callback.message.edit_text(closed_message, reply_markup=get_main_menu(), parse_mode="Markdown")
        return
    
    tariffs = db.get_active_tariffs()
    p_price, p_name = db.get_priority_settings()
    
    if not tariffs:
        await callback.answer("❌ На данный момент нет доступных тарифов.", show_alert=True)
        return
    
    buttons = []
    for t in tariffs:
        buttons.append([InlineKeyboardButton(text=f"{t[1]} ({t[3]}м/${t[2]})", callback_data=f"tariff_{t[0]}_0")])
        total_p_price = t[2] + p_price
        buttons.append([InlineKeyboardButton(text=f"⭐ {p_name} (${total_p_price})", callback_data=f"tariff_{t[0]}_1")])
    
    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="back_to_main")])
    
    await callback.message.edit_text("💰 **Выберите тип сдачи номера:**", 
                                   reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))

# ============================================
# ОБРАБОТЧИКИ КНОПОК АДМИН-ПАНЕЛИ
# ============================================

@dp.callback_query(F.data == "admin_panel_back")
async def back_adm(callback: CallbackQuery):
    """Кнопка возврата в админ-панель"""
    user_id = callback.from_user.id
    is_super = user_id in ADMIN_IDS
    if is_super or db.is_admin(user_id):
        await callback.message.edit_text("🔧 **Админ-панель**", reply_markup=get_admin_keyboard(is_super), parse_mode="Markdown")
    else:
        await callback.answer("❌ У вас нет прав доступа", show_alert=True)

@dp.callback_query(F.data == "admin_take_fast")
async def admin_take_fast_handler(callback: CallbackQuery):
    """Кнопка взять номер в админ-панели"""
    user_id = callback.from_user.id
    
    # Проверяем права: супер-админ или оператор
    if user_id not in ADMIN_IDS and not db.is_admin(user_id):
        await callback.answer("❌ У вас нет прав доступа", show_alert=True)
        return

    number = db.get_next_number_from_queue()
    if not number:
        await callback.answer("📭 Очередь пуста", show_alert=True)
        return

    n_id, phone, u_id, username, is_prio = number
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Встал", callback_data=f"vstal_{n_id}"),
         InlineKeyboardButton(text="❌ Слет / Отстоял", callback_data=f"slet_{n_id}")],
        [InlineKeyboardButton(text="💬 Ответить", callback_data=f"reply_{n_id}"),
         InlineKeyboardButton(text="⏭ Ошибка / Удалить", callback_data=f"err_{n_id}")]
    ])
    
    _, p_name = db.get_priority_settings()
    prio_label = f"⭐ [{p_name}] " if is_prio else ""
    
    # Экранируем спецсимволы
    safe_phone = escape_markdown(phone)
    safe_username = escape_markdown(username or 'User')
    
    text = f"{prio_label}📱 **Номер:** `{safe_phone}`\n👤 От: @{safe_username} (ID: `{u_id}`)"
    
    # Отправляем новое сообщение с номером
    await callback.message.answer(text, reply_markup=kb, parse_mode="Markdown")
    await callback.answer()

@dp.callback_query(F.data == "admin_base")
async def admin_base_handler(callback: CallbackQuery):
    """Кнопка базы номеров в админ-панели"""
    user_id = callback.from_user.id
    if user_id not in ADMIN_IDS and not db.is_admin(user_id):
        await callback.answer("❌ У вас нет прав доступа", show_alert=True)
        return
    
    nums = db.get_all_numbers_limit(10)
    text = "📂 **Последние 10 номеров:**\n\n"
    for n in nums:
        safe_phone = escape_markdown(n[0])
        safe_username = escape_markdown(n[1] or '—')
        text += f"📞 `{safe_phone}` | 👤 @{safe_username} | 📊 {n[2]} | 📦 {n[3]}\n"
    
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📥 Скачать полную базу (TXT)", callback_data="csv")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="admin_panel_back")]
    ])
    
    await callback.message.edit_text(text, reply_markup=kb, parse_mode="Markdown")

@dp.callback_query(F.data == "csv")
async def csv_handler(callback: CallbackQuery):
    """Скачать базу номеров"""
    user_id = callback.from_user.id
    if user_id not in ADMIN_IDS and not db.is_admin(user_id):
        await callback.answer("❌ У вас нет прав доступа", show_alert=True)
        return
    
    data = db.get_all_numbers_raw()
    path = "base.txt"
    with open(path, "w", encoding="utf-8") as f:
        f.write("ID | Номер | Пользователь | Статус | Тариф | Создан | Завершен\n" + "-"*50 + "\n")
        for row in data: 
            f.write(" | ".join(map(str, row)) + "\n")
    
    try:
        await callback.message.answer_document(FSInputFile(path), caption="📂 База номеров (TXT)")
    except Exception as e:
        await callback.answer(f"❌ Ошибка: {str(e)}", show_alert=True)
    
    if os.path.exists(path): 
        os.remove(path)

# ============================================
# ОБРАБОТЧИКИ УПРАВЛЕНИЯ ТАРИФАМИ
# ============================================

@dp.callback_query(F.data == "admin_tariffs")
async def admin_tariffs_handler(callback: CallbackQuery):
    """Кнопка управления тарифами"""
    user_id = callback.from_user.id
    if user_id not in ADMIN_IDS and not db.is_admin(user_id):
        await callback.answer("❌ У вас нет прав доступа", show_alert=True)
        return
    
    tariffs = db.get_all_tariffs_admin()
    buttons = []
    for t in tariffs:
        status_emo = "🟢" if t[4] == 1 else "🔴"
        status_text = " (Открыт)" if t[4] == 1 else " (Закрыт)"
        buttons.append([InlineKeyboardButton(text=f"{status_emo} {t[1]} - ${t[2]}{status_text}", 
                                           callback_data=f"manage_t_{t[0]}")])
    
    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="admin_panel_back")])
    
    text = "⚙️ **Управление тарифами**\n\n🟢 - Тариф открыт\n🔴 - Тариф закрыт\n\nВыберите тариф для управления:"
    
    await callback.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons), parse_mode="Markdown")

@dp.callback_query(F.data.startswith("manage_t_"))
async def manage_tariff_handler(callback: CallbackQuery):
    """Управление конкретным тарифом"""
    user_id = callback.from_user.id
    if user_id not in ADMIN_IDS and not db.is_admin(user_id):
        await callback.answer("❌ У вас нет прав доступа", show_alert=True)
        return
    
    t_id = callback.data.split("_")[2]
    
    # Получаем информацию о тарифе
    tariff = db.cursor.execute("SELECT name, price, duration_min, is_active FROM tariffs WHERE id = ?", (t_id,)).fetchone()
    if not tariff:
        await callback.answer("❌ Тариф не найден", show_alert=True)
        return
    
    name, price, duration, is_active = tariff
    status_text = "🟢 ОТКРЫТ" if is_active == 1 else "🔴 ЗАКРЫТ"
    
    text = f"📊 **Тариф:** {name}\n💰 **Цена:** ${price}\n⏱ **Длительность:** {duration} мин\n📊 **Статус:** {status_text}\n\nВыберите действие:"
    
    kb = InlineKeyboardMarkup(inline_keyboard=[])
    
    # Супер-админы видят больше опций
    if user_id in ADMIN_IDS:
        kb.inline_keyboard.append([
            InlineKeyboardButton(text="🔄 Сменить статус", callback_data=f"toggle_t_{t_id}"),
            InlineKeyboardButton(text="✏️ Редактировать", callback_data=f"edit_t_{t_id}")
        ])
    
    kb.inline_keyboard.append([InlineKeyboardButton(text="⬅️ Назад к списку", callback_data="admin_tariffs")])
    
    await callback.message.edit_text(text, reply_markup=kb, parse_mode="Markdown")

@dp.callback_query(F.data.startswith("toggle_t_"))
async def toggle_tariff_handler(callback: CallbackQuery):
    """Переключить статус тарифа"""
    if callback.from_user.id not in ADMIN_IDS: 
        await callback.answer("❌ Только для главного админа", show_alert=True)
        return
    
    t_id = callback.data.split("_")[2]
    db.toggle_tariff_status(t_id)
    await callback.answer("✅ Статус тарифа изменен", show_alert=True)
    await admin_tariffs_handler(callback)

@dp.callback_query(F.data.startswith("edit_t_"))
async def edit_tariff_start_handler(callback: CallbackQuery, state: FSMContext):
    """Начать редактирование тарифа"""
    if callback.from_user.id not in ADMIN_IDS: 
        await callback.answer("❌ Только для главного админа", show_alert=True)
        return
    
    t_id = callback.data.split("_")[2]
    await state.update_data(edit_t_id=t_id)
    await state.set_state(Form.waiting_for_tariff_name)
    
    await callback.message.edit_text(
        "✏️ **Редактирование тарифа**\n\nВведите НОВОЕ НАЗВАНИЕ для тарифа:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="❌ Отмена", callback_data="admin_tariffs")]
        ]),
        parse_mode="Markdown"
    )

@dp.message(Form.waiting_for_tariff_name)
async def process_tariff_name(message: types.Message, state: FSMContext):
    """Обработка нового названия тарифа"""
    if message.from_user.id not in ADMIN_IDS: 
        await message.answer("❌ У вас нет прав доступа")
        await state.clear()
        return
    
    await state.update_data(new_name=message.text.strip())
    await state.set_state(Form.waiting_for_tariff_price)
    await message.answer(f"✅ Название сохранено: '{message.text.strip()}'\n\nТеперь введите НОВУЮ ЦЕНУ ($):")

@dp.message(Form.waiting_for_tariff_price)
async def process_tariff_price(message: types.Message, state: FSMContext):
    """Обработка новой цены тарифа"""
    if message.from_user.id not in ADMIN_IDS: 
        await message.answer("❌ У вас нет прав доступа")
        await state.clear()
        return
    
    try:
        price = float(message.text.replace(',', '.'))
        await state.update_data(new_price=price)
        await state.set_state(Form.waiting_for_tariff_duration)
        await message.answer(f"✅ Цена сохранена: ${price}\n\nТеперь введите НОВУЮ ДЛИТЕЛЬНОСТЬ (в минутах):")
    except ValueError:
        await message.answer("❌ Введите число! Например: 15.5 или 20")

@dp.message(Form.waiting_for_tariff_duration)
async def process_tariff_duration(message: types.Message, state: FSMContext):
    """Обработка новой длительности тарифа"""
    if message.from_user.id not in ADMIN_IDS: 
        await message.answer("❌ У вас нет прав доступа")
        await state.clear()
        return
    
    try:
        duration = int(message.text)
        data = await state.get_data()
        
        # Обновляем тариф в базе данных
        db.update_tariff_full(data['edit_t_id'], data['new_name'], data['new_price'], duration)
        
        await message.answer(f"✅ Тариф успешно обновлен!\n\n📊 **Новые данные:**\n"
                           f"• Название: {data['new_name']}\n"
                           f"• Цена: ${data['new_price']}\n"
                           f"• Длительность: {duration} мин",
                           reply_markup=get_admin_keyboard(True),
                           parse_mode="Markdown")
        
        await state.clear()
    except ValueError:
        await message.answer("❌ Введите целое число! Например: 30")

# ============================================
# ОБРАБОТЧИКИ УПРАВЛЕНИЯ РЕЖИМАМИ
# ============================================

@dp.callback_query(F.data == "admin_modes")
async def admin_modes_handler(callback: CallbackQuery):
    """Кнопка управления режимами"""
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("❌ Только для главного админа", show_alert=True)
        return
    
    night_mode = db.get_night_mode()
    weekend_mode = db.get_weekend_mode()
    system_message = db.get_system_message()
    
    night_status = "✅ ВКЛЮЧЕН" if night_mode == 1 else "❌ ВЫКЛЮЧЕН"
    weekend_status = "✅ ВКЛЮЧЕН" if weekend_mode == 1 else "❌ ВЫКЛЮЧЕН"
    system_status = "📢 УСТАНОВЛЕНО" if system_message else "❌ НЕТ"
    
    text = (f"⚙️ **Управление режимами работы**\n\n"
            f"🌙 **Ночной режим** (22:00-10:00): {night_status}\n"
            f"📅 **Режим выходных:** {weekend_status}\n"
            f"💬 **Системное сообщение:** {system_status}\n\n"
            f"Выберите действие:")
    
    buttons = [
        [InlineKeyboardButton(text=f"🌙 {'❌ ВЫКЛЮЧИТЬ' if night_mode == 1 else '✅ ВКЛЮЧИТЬ'} ночной режим", 
                              callback_data=f"toggle_night_{1 if night_mode == 0 else 0}")],
        [InlineKeyboardButton(text=f"📅 {'❌ ВЫКЛЮЧИТЬ' if weekend_mode == 1 else '✅ ВКЛЮЧИТЬ'} режим выходных", 
                              callback_data=f"toggle_weekend_{1 if weekend_mode == 0 else 0}")],
        [InlineKeyboardButton(text="💬 Установить системное сообщение", callback_data="set_system_message")],
        [InlineKeyboardButton(text="🗑 Очистить системное сообщение", callback_data="clear_system_message")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="admin_panel_back")]
    ]
    
    await callback.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons), parse_mode="Markdown")

@dp.callback_query(F.data.startswith("toggle_night_"))
async def toggle_night_mode_handler(callback: CallbackQuery):
    """Переключить ночной режим"""
    if callback.from_user.id not in ADMIN_IDS: 
        return
    
    new_status = int(callback.data.split("_")[2])
    db.set_night_mode(new_status)
    
    action = "включен" if new_status == 1 else "выключен"
    await callback.answer(f"✅ Ночной режим {action}", show_alert=True)
    await admin_modes_handler(callback)

@dp.callback_query(F.data.startswith("toggle_weekend_"))
async def toggle_weekend_mode_handler(callback: CallbackQuery):
    """Переключить режим выходных"""
    if callback.from_user.id not in ADMIN_IDS: 
        return
    
    new_status = int(callback.data.split("_")[2])
    db.set_weekend_mode(new_status)
    
    action = "включен" if new_status == 1 else "выключен"
    await callback.answer(f"✅ Режим выходных {action}", show_alert=True)
    await admin_modes_handler(callback)

@dp.callback_query(F.data == "admin_fake_queue")
async def admin_fake_queue_handler(callback: CallbackQuery):
    """Управление фейковой очередью"""
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("❌ Только для главного админа", show_alert=True)
        return
    
    fake_count = db.get_fake_queue()
    real_count = db.get_real_queue_count()
    total = real_count + fake_count
    
    text = (f"⚙️ **Управление фейковой очередью**\n\n"
            f"📊 **Реальная очередь:** {real_count} номеров\n"
            f"🎭 **Фейковая очередь:** {fake_count} номеров\n"
            f"📈 **Итоговое отображение:** {total} номеров\n\n"
            f"Выберите действие:")
    
    buttons = [
        [InlineKeyboardButton(text="➕ Добавить фейковые", callback_data="fake_queue_add")],
        [InlineKeyboardButton(text="➖ Убрать фейковые", callback_data="fake_queue_remove")],
        [InlineKeyboardButton(text="🎯 Установить точное число", callback_data="fake_queue_set")],
        [InlineKeyboardButton(text="🔄 Сбросить (0)", callback_data="fake_queue_reset")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="admin_panel_back")]
    ]
    
    await callback.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons), parse_mode="Markdown")

@dp.callback_query(F.data == "admin_edit_priority")
async def admin_edit_priority_handler(callback: CallbackQuery):
    """Настройка приоритета"""
    if callback.from_user.id not in ADMIN_IDS: 
        return
    
    price, name = db.get_priority_settings()
    
    text = (f"⭐ **Настройки приоритетного режима**\n\n"
            f"🏷 **Название:** {name}\n"
            f"💰 **Наценка:** ${price}\n\n"
            f"Что вы хотите изменить?")
    
    buttons = [
        [InlineKeyboardButton(text="✏️ Изменить название", callback_data="adm_pri_name")],
        [InlineKeyboardButton(text="💰 Изменить наценку", callback_data="adm_pri_price")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="admin_panel_back")]
    ]
    
    await callback.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons), parse_mode="Markdown")

@dp.callback_query(F.data == "admin_ban_menu")
async def admin_ban_menu_handler(callback: CallbackQuery):
    """Меню управления банами"""
    if callback.from_user.id not in ADMIN_IDS: 
        return
    
    text = "🚫 **Управление банами пользователей**\n\nВыберите действие:"
    
    buttons = [
        [InlineKeyboardButton(text="🚫 Забанить пользователя", callback_data="ban_user_start")],
        [InlineKeyboardButton(text="✅ Разбанить пользователя", callback_data="unban_user_start")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="admin_panel_back")]
    ]
    
    await callback.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons), parse_mode="Markdown")

@dp.callback_query(F.data == "admin_count_queue")
async def admin_count_queue_handler(callback: CallbackQuery):
    """Статистика очереди"""
    user_id = callback.from_user.id
    if user_id not in ADMIN_IDS and not db.is_admin(user_id):
        await callback.answer("❌ У вас нет прав доступа", show_alert=True)
        return
    
    total_count = db.get_queue_count()
    real_count = db.get_real_queue_count()
    fake_count = db.get_fake_queue()
    
    text = (f"📊 **Статистика очереди:**\n\n"
            f"🔢 **Всего отображается:** {total_count} номеров\n"
            f"📊 **Из них реальных:** {real_count}\n"
            f"🎭 **Фейковых:** {fake_count}")
    
    await callback.answer(text, show_alert=True)

@dp.callback_query(F.data == "admin_clear_queue_start")
async def admin_clear_queue_start_handler(callback: CallbackQuery):
    """Подтверждение очистки очереди"""
    if callback.from_user.id not in ADMIN_IDS: 
        return
    
    text = "⚠️ **Очистка очереди**\n\nВы уверены, что хотите полностью очистить текущую очередь?\n\nЭта операция необратима!"
    
    buttons = [
        [InlineKeyboardButton(text="✅ ДА, ОЧИСТИТЬ", callback_data="admin_clear_queue_confirm")],
        [InlineKeyboardButton(text="❌ ОТМЕНА", callback_data="admin_panel_back")]
    ]
    
    await callback.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons), parse_mode="Markdown")

@dp.callback_query(F.data == "admin_clear_queue_confirm")
async def admin_clear_queue_confirm_handler(callback: CallbackQuery):
    """Очистка очереди"""
    if callback.from_user.id not in ADMIN_IDS: 
        return
    
    db.clear_all_queue()
    await callback.answer("✅ Очередь полностью очищена!", show_alert=True)
    await admin_cmd(types.Message(chat=callback.message.chat, from_user=callback.from_user))

@dp.callback_query(F.data == "admin_broadcast")
async def admin_broadcast_handler(callback: CallbackQuery, state: FSMContext):
    """Рассылка сообщений"""
    if callback.from_user.id not in ADMIN_IDS: 
        return
    
    await state.set_state(Form.waiting_for_broadcast_text)
    
    text = "📢 **Рассылка сообщений**\n\nОтправьте текст, фото, видео или документ для рассылки всем пользователям:"
    
    buttons = [
        [InlineKeyboardButton(text="❌ Отмена", callback_data="admin_panel_back")]
    ]
    
    await callback.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons), parse_mode="Markdown")

@dp.callback_query(F.data == "admin_add_new")
async def admin_add_new_handler(callback: CallbackQuery, state: FSMContext):
    """Добавление оператора"""
    if callback.from_user.id not in ADMIN_IDS: 
        return
    
    await state.set_state(Form.waiting_for_new_admin_id)
    
    text = "➕ **Добавление оператора**\n\nВведите Telegram ID нового оператора:"
    
    buttons = [
        [InlineKeyboardButton(text="❌ Отмена", callback_data="admin_panel_back")]
    ]
    
    await callback.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons), parse_mode="Markdown")

@dp.callback_query(F.data == "admin_remove_start")
async def admin_remove_start_handler(callback: CallbackQuery):
    """Снятие оператора"""
    if callback.from_user.id not in ADMIN_IDS: 
        return
    
    admins = db.get_admins_list()
    
    if not admins:
        text = "📋 **Список операторов пуст**"
        buttons = [[InlineKeyboardButton(text="⬅️ Назад", callback_data="admin_panel_back")]]
    else:
        text = "❌ **Снятие оператора**\n\nВыберите оператора для снятия:"
        buttons = []
        for a in admins:
            buttons.append([InlineKeyboardButton(text=f"👤 {a[1] or a[0]}", callback_data=f"rem_adm_{a[0]}")])
        buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="admin_panel_back")])
    
    await callback.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons), parse_mode="Markdown")

@dp.callback_query(F.data == "admin_list")
async def admin_list_handler(callback: CallbackQuery):
    """Список операторов"""
    user_id = callback.from_user.id
    if user_id not in ADMIN_IDS and not db.is_admin(user_id):
        await callback.answer("❌ У вас нет прав доступа", show_alert=True)
        return
    
    admins = db.get_admins_list()
    
    if not admins:
        text = "📋 **Список операторов пуст**"
    else:
        text = "📋 **Список операторов:**\n\n"
        for i, a in enumerate(admins, 1):
            text += f"{i}. 👤 @{a[1] or '—'} (ID: `{a[0]}`)\n"
    
    buttons = [[InlineKeyboardButton(text="⬅️ Назад", callback_data="admin_panel_back")]]
    
    await callback.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons), parse_mode="Markdown")

# ============================================
# ОБРАБОТЧИКИ УДАЛЕНИЯ АДМИНА
# ============================================

@dp.callback_query(F.data.startswith("rem_adm_"))
async def remove_admin_handler(callback: CallbackQuery):
    """Удаление оператора"""
    if callback.from_user.id not in ADMIN_IDS: 
        await callback.answer("❌ Только для главного админа", show_alert=True)
        return
    
    user_id_to_remove = int(callback.data.split("_")[2])
    
    # Не позволяем удалить самого себя
    if user_id_to_remove == callback.from_user.id:
        await callback.answer("❌ Нельзя снять самого себя", show_alert=True)
        return
    
    # Не позволяем удалить другого супер-админа (из ADMIN_IDS)
    if user_id_to_remove in ADMIN_IDS:
        await callback.answer("❌ Нельзя снять главного администратора", show_alert=True)
        return
    
    # Удаляем оператора
    db.remove_admin(user_id_to_remove)
    
    # Получаем информацию об удаленном операторе для сообщения
    removed_admin = db.cursor.execute(
        "SELECT username FROM users WHERE user_id = ?", 
        (user_id_to_remove,)
    ).fetchone()
    
    username = removed_admin[0] if removed_admin else str(user_id_to_remove)
    
    await callback.answer(f"✅ Оператор @{username} снят", show_alert=True)
    await admin_remove_start_handler(callback)  # Возвращаемся к списку

# ============================================
# ОБРАБОТЧИКИ ДЕЙСТВИЙ С НОМЕРАМИ (админы)
# ============================================

@dp.callback_query(F.data.startswith("vstal_"))
async def vstal_handler(callback: CallbackQuery):
    """Номер взят в работу"""
    user_id = callback.from_user.id
    if user_id not in ADMIN_IDS and not db.is_admin(user_id):
        await callback.answer("❌ У вас нет прав доступа", show_alert=True)
        return
    
    n_id = callback.data.split("_")[1]
    number_info = db.set_number_vstal(n_id)  # Теперь возвращает полную информацию
    
    if number_info:
        phone, u_id, username, is_prio = number_info
        # Уведомляем пользователя
        try: 
            await bot.send_message(u_id, "ℹ️ Ваш номер взят в работу оператором.")
        except: 
            pass
        
        # Обновляем сообщение
        _, p_name = db.get_priority_settings()
        prio_label = f"⭐ [{p_name}] " if is_prio else ""
        
        # Экранируем спецсимволы
        safe_phone = escape_markdown(phone)
        safe_username = escape_markdown(username or 'User')
        
        new_text = f"{prio_label}📱 **Номер:** `{safe_phone}`\n👤 От: @{safe_username} (ID: `{u_id}`)\n\n🟡 **СТАТУС: В РАБОТЕ**"
        
        # Обновляем клавиатуру
        new_kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🏁 Завершить", callback_data=f"slet_{n_id}")],
            [InlineKeyboardButton(text="💬 Ответить", callback_data=f"reply_{n_id}"),
             InlineKeyboardButton(text="⏭ Ошибка", callback_data=f"err_{n_id}")]
        ])
        
        await callback.message.edit_text(new_text, reply_markup=new_kb, parse_mode="Markdown")
    else:
        await callback.answer("❌ Ошибка при взятии номера", show_alert=True)

@dp.callback_query(F.data.startswith("slet_"))
async def slet_handler(callback: CallbackQuery):
    """Завершение работы с номером"""
    user_id = callback.from_user.id
    if user_id not in ADMIN_IDS and not db.is_admin(user_id):
        await callback.answer("❌ У вас нет прав доступа", show_alert=True)
        return
    
    n_id = callback.data.split("_")[1]
    res = db.set_number_slet(n_id)
    
    if res:
        try: 
            await bot.send_message(res['user_id'], f"🏁 Завершено: **{res['status']}**", parse_mode="Markdown")
        except: 
            pass
        
        # Получаем информацию о номере для обновления сообщения
        number_info = db.cursor.execute("""
            SELECT n.phone, n.user_id, u.username, n.is_priority 
            FROM numbers n 
            LEFT JOIN users u ON n.user_id = u.user_id 
            WHERE n.id = ?
        """, (n_id,)).fetchone()
        
        if number_info:
            phone, u_id, username, is_prio = number_info
            _, p_name = db.get_priority_settings()
            prio_label = f"⭐ [{p_name}] " if is_prio else ""
            
            safe_phone = escape_markdown(phone)
            safe_username = escape_markdown(username or 'User')
            
            status_emoji = "✅" if "ОТСТОЯЛ" in res['status'] else "❌"
            new_text = f"{prio_label}📱 **Номер:** `{safe_phone}`\n👤 От: @{safe_username} (ID: `{u_id}`)\n\n{status_emoji} **{res['status']}**"
            
            await callback.message.edit_text(new_text, parse_mode="Markdown")
    else: 
        await callback.answer("❌ Ошибка при завершении", show_alert=True)

@dp.callback_query(F.data.startswith("err_"))
async def err_handler(callback: CallbackQuery):
    """Удаление номера с ошибкой"""
    user_id = callback.from_user.id
    if user_id not in ADMIN_IDS and not db.is_admin(user_id):
        await callback.answer("❌ У вас нет прав доступа", show_alert=True)
        return
    
    n_id = callback.data.split("_")[1]
    u_id = db.delete_number_with_error(n_id)
    
    if u_id:
        try: 
            await bot.send_message(u_id, "⚠️ Номер удален (ошибка).")
        except: 
            pass
    
    await callback.message.edit_text("❌ **Номер удален** (ошибка)")

@dp.callback_query(F.data.startswith("reply_"))
async def reply_start_handler(callback: CallbackQuery, state: FSMContext):
    """Начать ответ пользователю"""
    user_id = callback.from_user.id
    if user_id not in ADMIN_IDS and not db.is_admin(user_id):
        await callback.answer("❌ У вас нет прав доступа", show_alert=True)
        return
    
    res = db.cursor.execute("SELECT user_id, phone FROM numbers WHERE id = ?", (callback.data.split("_")[1],)).fetchone()
    if res:
        await state.update_data(reply_to_user_id=res[0], reply_to_phone=res[1])
        await state.set_state(Form.waiting_for_reply_text)
        await callback.message.answer(f"💬 **Ответ по номеру {res[1]}:**", reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="❌ Отмена", callback_data="admin_panel_back")]
        ]))
    await callback.answer()

@dp.message(Form.waiting_for_reply_text)
async def reply_send_handler(message: types.Message, state: FSMContext):
    """Отправить ответ пользователю"""
    user_id = message.from_user.id
    if user_id not in ADMIN_IDS and not db.is_admin(user_id):
        await message.answer("❌ У вас нет прав доступа")
        await state.clear()
        return
    
    data = await state.get_data()
    try:
        safe_phone = escape_markdown(data['reply_to_phone'])
        await bot.send_message(data['reply_to_user_id'], f"🔔 **Ответ по номеру {safe_phone}:**", parse_mode="Markdown")
        await message.copy_to(data['reply_to_user_id'])
        await message.answer("✅ Отправлено")
    except: 
        await message.answer("❌ Ошибка отправки")
    await state.clear()

# ============================================
# ОБРАБОТЧИКИ ВЫБОРА ТАРИФА И ВВОДА НОМЕРА
# ============================================

@dp.callback_query(F.data.startswith("tariff_"))
async def tariff_select_handler(callback: CallbackQuery, state: FSMContext):
    """Выбор тарифа для сдачи номера"""
    if db.is_user_banned(callback.from_user.id): 
        return
    
    is_closed, closed_message = db.is_system_closed()
    if is_closed:
        await callback.message.edit_text(closed_message, reply_markup=get_main_menu(), parse_mode="Markdown")
        return
    
    data = callback.data.split("_")
    await state.update_data(tariff_id=data[1], is_priority=int(data[2]))
    await state.set_state(Form.waiting_for_number)
    await callback.message.edit_text("✏️ **Введите номер телефона**\n\nФормат: +7XXXXXXXXXX или 8XXXXXXXXXX:")

@dp.message(Form.waiting_for_number)
async def number_input_handler(message: types.Message, state: FSMContext):
    """Обработка введенного номера"""
    is_closed, closed_message = db.is_system_closed()
    if is_closed:
        await message.answer(closed_message, reply_markup=get_main_menu(), parse_mode="Markdown")
        await state.clear()
        return
    
    phone = message.text.strip()
    data = await state.get_data()
    db.add_number(message.from_user.id, phone, data['tariff_id'], data['is_priority'])
    
    _, p_name = db.get_priority_settings()
    text = "✅ **Номер добавлен в очередь!**"
    if data['is_priority']:
        text = f"⭐ **{p_name} номер добавлен в начало очереди!**"
        
    await message.answer(text, reply_markup=get_main_menu(), parse_mode="Markdown")
    
    # Уведомление админов
    for admin_id in ADMIN_IDS:
        try:
            alert = f"🔔 **СРОЧНО: {p_name}!**\n" if data['is_priority'] else "🔔 **Новый номер!**\n"
            safe_phone = escape_markdown(phone)
            await bot.send_message(admin_id, f"{alert}📞 `{safe_phone}`\nНажмите /number", parse_mode="Markdown")
        except: 
            pass
    await state.clear()

# ============================================
# ОБРАБОТЧИКИ СОСТОЯНИЙ (FSM)
# ============================================

@dp.message(Form.waiting_for_new_admin_id)
async def new_admin_id_handler(message: types.Message, state: FSMContext):
    """Обработка ID нового админа"""
    if message.from_user.id not in ADMIN_IDS: 
        await message.answer("❌ У вас нет прав доступа")
        await state.clear()
        return
    
    if message.text.isdigit():
        user_id = int(message.text)
        
        # Проверяем, не пытаемся ли добавить другого супер-админа
        if user_id in ADMIN_IDS:
            await message.answer("❌ Этот пользователь уже является главным администратором")
            await state.clear()
            return
        
        success = db.add_admin(user_id)
        if success:
            await message.answer(f"✅ Оператор `{user_id}` добавлен!", 
                               reply_markup=get_admin_keyboard(True), 
                               parse_mode="Markdown")
        else:
            await message.answer(f"ℹ️ Пользователь `{user_id}` уже является оператором",
                               reply_markup=get_admin_keyboard(True),
                               parse_mode="Markdown")
    else: 
        await message.answer("❌ ID должен быть числом.")
    
    await state.clear()

@dp.message(Form.waiting_for_broadcast_text)
async def broadcast_text_handler(message: types.Message, state: FSMContext):
    """Обработка рассылки"""
    if message.from_user.id not in ADMIN_IDS: 
        await message.answer("❌ У вас нет прав доступа")
        await state.clear()
        return
    
    users = db.get_all_users_ids()
    count = 0
    
    await message.answer(f"📤 Начинаю рассылку для {len(users)} пользователей...")
    
    for u_id in users:
        try:
            await message.copy_to(u_id)
            count += 1
            await asyncio.sleep(0.05)
        except Exception as e:
            logging.error(f"Ошибка отправки пользователю {u_id}: {e}")
    
    await state.clear()
    await message.answer(f"✅ Рассылка завершена!\n\n📊 **Статистика:**\n• Отправлено: {count} пользователей\n• Не отправлено: {len(users) - count}")

# ============================================
# ДОПОЛНИТЕЛЬНЫЕ ОБРАБОТЧИКИ ДЛЯ РЕДАКТИРОВАНИЯ ТАРИФОВ
# ============================================

@dp.callback_query(F.data == "adm_pri_name")
async def adm_pri_name_handler(callback: CallbackQuery, state: FSMContext):
    """Изменение названия приоритета"""
    if callback.from_user.id not in ADMIN_IDS: 
        await callback.answer("❌ Только для главного админа", show_alert=True)
        return
    
    await state.set_state(Form.waiting_for_priority_name)
    await callback.message.edit_text("Введите новое название для приоритета:", 
                                     reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                                         [InlineKeyboardButton(text="❌ Отмена", callback_data="admin_edit_priority")]
                                     ]))

@dp.message(Form.waiting_for_priority_name)
async def process_pri_name(message: types.Message, state: FSMContext):
    """Обработка нового названия приоритета"""
    if message.from_user.id not in ADMIN_IDS: 
        await message.answer("❌ У вас нет прав доступа")
        await state.clear()
        return
    
    db.set_priority_name(message.text.strip())
    await state.clear()
    await message.answer(f"✅ Название изменено на: **{message.text.strip()}**", parse_mode="Markdown")
    await admin_cmd(message)

@dp.callback_query(F.data == "adm_pri_price")
async def adm_pri_price_handler(callback: CallbackQuery, state: FSMContext):
    """Изменение цены приоритета"""
    if callback.from_user.id not in ADMIN_IDS: 
        await callback.answer("❌ Только для главного админа", show_alert=True)
        return
    
    await state.set_state(Form.waiting_for_priority_price)
    await callback.message.edit_text("Введите новую сумму наценки:", 
                                     reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                                         [InlineKeyboardButton(text="❌ Отмена", callback_data="admin_edit_priority")]
                                     ]))

@dp.message(Form.waiting_for_priority_price)
async def process_pri_price(message: types.Message, state: FSMContext):
    """Обработка новой цены приоритета"""
    if message.from_user.id not in ADMIN_IDS: 
        await message.answer("❌ У вас нет прав доступа")
        await state.clear()
        return
    
    try:
        new_price = float(message.text.replace(',', '.'))
        db.set_priority_price(new_price)
        await state.clear()
        await message.answer(f"✅ Наценка обновлена: **${new_price}**", parse_mode="Markdown")
        await admin_cmd(message)
    except ValueError:
        await message.answer("❌ Введите число!")

# ============================================
# ОБРАБОТЧИКИ ДЛЯ ФЕЙКОВОЙ ОЧЕРЕДИ
# ============================================

@dp.callback_query(F.data == "fake_queue_add")
async def fake_queue_add_handler(callback: CallbackQuery, state: FSMContext):
    """Добавить фейковые номера"""
    if callback.from_user.id not in ADMIN_IDS: 
        return
    
    await state.set_state(Form.waiting_for_fake_queue_count)
    await state.update_data(action="add")
    
    await callback.message.edit_text(
        "Введите сколько фейковых номеров ДОБАВИТЬ:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔙 Отмена", callback_data="admin_fake_queue")]
        ])
    )

@dp.callback_query(F.data == "fake_queue_remove")
async def fake_queue_remove_handler(callback: CallbackQuery, state: FSMContext):
    """Убрать фейковые номера"""
    if callback.from_user.id not in ADMIN_IDS: 
        return
    
    await state.set_state(Form.waiting_for_fake_queue_count)
    await state.update_data(action="remove")
    
    await callback.message.edit_text(
        "Введите сколько фейковых номеров УБРАТЬ:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔙 Отмена", callback_data="admin_fake_queue")]
        ])
    )

@dp.callback_query(F.data == "fake_queue_set")
async def fake_queue_set_handler(callback: CallbackQuery, state: FSMContext):
    """Установить точное число фейковой очереди"""
    if callback.from_user.id not in ADMIN_IDS: 
        return
    
    await state.set_state(Form.waiting_for_fake_queue_count)
    await state.update_data(action="set")
    
    await callback.message.edit_text(
        "Введите точное количество фейковой очереди:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔙 Отмена", callback_data="admin_fake_queue")]
        ])
    )

@dp.callback_query(F.data == "fake_queue_reset")
async def fake_queue_reset_handler(callback: CallbackQuery):
    """Сбросить фейковую очередь"""
    if callback.from_user.id not in ADMIN_IDS: 
        return
    
    db.set_fake_queue(0)
    await callback.answer("✅ Фейковая очередь сброшена к 0", show_alert=True)
    await admin_fake_queue_handler(callback)

@dp.message(Form.waiting_for_fake_queue_count)
async def process_fake_queue_count(message: types.Message, state: FSMContext):
    """Обработка ввода количества для фейковой очереди"""
    if message.from_user.id not in ADMIN_IDS: 
        await message.answer("❌ У вас нет прав доступа")
        await state.clear()
        return
    
    data = await state.get_data()
    action = data.get('action', 'add')
    
    if not message.text.isdigit():
        await message.answer("❌ Введите целое число!")
        return
    
    count = int(message.text)
    current_fake = db.get_fake_queue()
    
    if action == "add":
        new_value = current_fake + count
        db.set_fake_queue(new_value)
        await message.answer(f"✅ Добавлено {count} фейковых номеров. Теперь: {new_value}")
    
    elif action == "remove":
        new_value = max(0, current_fake - count)
        db.set_fake_queue(new_value)
        await message.answer(f"✅ Убрано {count} фейковых номеров. Теперь: {new_value}")
    
    elif action == "set":
        db.set_fake_queue(max(0, count))
        await message.answer(f"✅ Фейковая очередь установлена: {max(0, count)}")
    
    await state.clear()
    await admin_fake_queue_handler(message)

# ============================================
# ОБРАБОТЧИКИ ДЛЯ СИСТЕМНОГО СООБЩЕНИЯ
# ============================================

@dp.callback_query(F.data == "set_system_message")
async def set_system_message_handler(callback: CallbackQuery, state: FSMContext):
    """Установить системное сообщение"""
    if callback.from_user.id not in ADMIN_IDS: 
        return
    
    await state.set_state(Form.waiting_for_system_message)
    await callback.message.edit_text(
        "📝 Введите системное сообщение (будет отображаться всем пользователям):\n\n"
        "Можно использовать разметку Markdown для форматирования.\n"
        "Примеры:\n"
        "• **Жирный текст**\n"
        "• *Курсив*\n"
        "• [Ссылка](https://example.com)",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔙 Отмена", callback_data="admin_modes")]
        ]),
        parse_mode="Markdown"
    )

@dp.message(Form.waiting_for_system_message)
async def process_system_message(message: types.Message, state: FSMContext):
    """Обработать системное сообщение"""
    if message.from_user.id not in ADMIN_IDS: 
        await message.answer("❌ У вас нет прав доступа")
        await state.clear()
        return
    
    db.set_system_message(message.text)
    await state.clear()
    await message.answer("✅ Системное сообщение установлено!", parse_mode="Markdown")
    await admin_modes_handler(message)

@dp.callback_query(F.data == "clear_system_message")
async def clear_system_message_handler(callback: CallbackQuery):
    """Очистить системное сообщение"""
    if callback.from_user.id not in ADMIN_IDS: 
        return
    
    db.set_system_message("")
    await callback.answer("✅ Системное сообщение очищено", show_alert=True)
    await admin_modes_handler(callback)

# ============================================
# ЗАПУСК БОТА
# ============================================

async def main():
    """Основная функция запуска бота"""
    logging.basicConfig(level=logging.INFO)
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
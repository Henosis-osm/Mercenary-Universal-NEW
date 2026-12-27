import discord
from discord.ext import commands
from discord.ui import Modal, TextInput
import sqlite3
from datetime import date, datetime, timedelta, timezone
import asyncio
import random
import re
import os
import traceback
from typing import Optional, Tuple, Dict, List

# ==================== КОНФИГУРАЦИЯ ====================
TOKEN = os.environ.get("BOT_TOKEN")

ADMIN_IDS = {736285575555842048, 1538977734016106639, 1289559932512894998, 1332025671551029304}

MAX_REACTIONS = 500
MAX_TERMINAL_LINES = 25
GATHER_LIMIT = 300
MAX_BREEDING_ATTEMPTS = 3
BREEDING_COST = 1000
BREEDING_SUCCESS_CHANCE = 0.10
MAX_SLOTS = 25  # для инвентаря

# ==================== БАЗА ДАННЫХ: ФЕРМА ====================
farm_conn = sqlite3.connect("farm.db")
fc = farm_conn.cursor()
fc.execute("""
    CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER,
        guild_id INTEGER,
        provisions INTEGER DEFAULT 0,
        PRIMARY KEY (user_id, guild_id)
    )
""")
fc.execute("""
    CREATE TABLE IF NOT EXISTS animals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        guild_id INTEGER,
        species TEXT,
        weight REAL,
        satiety INTEGER,
        last_fed TEXT,
        is_dead INTEGER DEFAULT 0,
        death_date TEXT,
        gender TEXT DEFAULT NULL,
        birth_date TEXT DEFAULT NULL
    )
""")
try:
    fc.execute("SELECT gender FROM animals LIMIT 1")
except sqlite3.OperationalError:
    fc.execute("ALTER TABLE animals ADD COLUMN gender TEXT DEFAULT NULL")
try:
    fc.execute("SELECT birth_date FROM animals LIMIT 1")
except sqlite3.OperationalError:
    fc.execute("ALTER TABLE animals ADD COLUMN birth_date TEXT DEFAULT NULL")

def migrate_last_fed():
    fc.execute("SELECT id, last_fed FROM animals WHERE last_fed NOT LIKE '%T%'")
    rows = fc.fetchall()
    for animal_id, old_val in rows:
        if old_val:
            new_val = old_val + "T00:00:00"
            fc.execute("UPDATE animals SET last_fed=? WHERE id=?", (new_val, animal_id))
    farm_conn.commit()
migrate_last_fed()
farm_conn.commit()

fc.execute("""
    CREATE TABLE IF NOT EXISTS breeding_attempts (
        user_id INTEGER,
        guild_id INTEGER,
        attempt_date TEXT,
        attempts INTEGER DEFAULT 0,
        PRIMARY KEY (user_id, guild_id, attempt_date)
    )
""")
farm_conn.commit()

# ==================== БАЗА ДАННЫХ: РЕАКЦИИ ====================
react_conn = sqlite3.connect("reactions.db")
rc = react_conn.cursor()
rc.execute("""
    CREATE TABLE IF NOT EXISTS reactions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        message_id INTEGER NOT NULL,
        channel_id INTEGER NOT NULL,
        guild_id INTEGER NOT NULL,
        emoji TEXT NOT NULL,
        created_at TEXT DEFAULT (datetime('now'))
    )
""")
react_conn.commit()

# ==================== БАЗА ДАННЫХ: ИНВЕНТАРЬ ====================
inv_conn = sqlite3.connect("inventory.db")
inv_c = inv_conn.cursor()
inv_c.execute("""
    CREATE TABLE IF NOT EXISTS inventory (
        user_id INTEGER,
        guild_id INTEGER,
        slot INTEGER,
        item_name TEXT,
        PRIMARY KEY (user_id, guild_id, slot)
    )
""")
inv_conn.commit()

# ==================== ДАННЫЕ ФЕРМЫ ====================
SPECIES_INFO = {
    "Bantha":           {"min": 2500, "max": 4000, "emoji": "🟤"},
    "Colicoid":         {"min": 50,   "max": 90,   "emoji": "🟢"},
    "Dewback":          {"min": 350,  "max": 700,  "emoji": "🟡"},
    "Duneclaw":         {"min": 60,   "max": 90,   "emoji": "🟠"},
    "Exoboar":          {"min": 150,  "max": 250,  "emoji": "🟣"},
    "Horranth":         {"min": 200,  "max": 300,  "emoji": "🟡"},
    "Jurgoran":         {"min": 230,  "max": 450,  "emoji": "🟢"},
    "Makrin Creeper":   {"min": 380,  "max": 900,  "emoji": "🟢"},
    "Nerf":             {"min": 900,  "max": 1500, "emoji": "🟡"},
    "Nexu Cat":         {"min": 90,   "max": 250,  "emoji": "🟡"},
    "Reek":             {"min": 800,  "max": 1500, "emoji": "🔴"},
    "Shyrack":          {"min": 70,   "max": 120,  "emoji": "🔴"},
    "Tauntaun":         {"min": 50,   "max": 120,  "emoji": "⚪️"},
    "Tuk'ata":          {"min": 250,  "max": 600,  "emoji": "🔵"},
    "Womp rat":         {"min": 90,   "max": 250,  "emoji": "🩷"},
    "Monkey Lizard":    {"min": 10,   "max": 30,   "emoji": "🟠"},
    "Pig":              {"min": 50,   "max": 200,  "emoji": "🩷"}
}

SATIETY_NAMES = {
    0: "Сильный голод", 1: "Лёгкий голод", 2: "Сыто",
    3: "Обожран", 4: "Животное уже на пределе",
    5: "Остановись ЖИВОДЁР", 6: "ПОЖАЛУЙСТА ХВАТИТ",
    7: "ТЫ НЕ ПОНИМАЕШЬ ЧТО ТВОРИШЬ!",
    8: "Я ТЕБЯ ПОСЛЕДНИЙ РАЗ ПРЕДУПРЕЖДАЮ! ХВАТИТ!",
    9: "О-о Нет, он-он сейчас лопнет!"
}

ROT_STAGES = {0: "Свежая туша", 1: "Вонючая туша", 2: "Гнилая туша"}
GENDER_EMOJI = {"male": "♂️", "female": "♀️", None: "❓"}

# ==================== ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ ФЕРМЫ ====================
def get_user_provisions(user_id, guild_id):
    fc.execute("SELECT provisions FROM users WHERE user_id=? AND guild_id=?", (user_id, guild_id))
    row = fc.fetchone()
    return row[0] if row else 0

def set_user_provisions(user_id, guild_id, amount):
    fc.execute("INSERT OR REPLACE INTO users (user_id, guild_id, provisions) VALUES (?,?,?)",
               (user_id, guild_id, amount))
    farm_conn.commit()

def update_animals_status(user_id, guild_id):
    today = date.today()
    now = datetime.now()
    now_str = now.strftime("%Y-%m-%dT%H:%M:%S")
    fc.execute("UPDATE animals SET birth_date=NULL WHERE user_id=? AND guild_id=? AND is_dead=0 AND birth_date IS NOT NULL AND date(birth_date) <= date(?, '-3 days')", (user_id, guild_id, today.isoformat()))
    fc.execute("SELECT id, satiety, last_fed FROM animals WHERE user_id=? AND guild_id=? AND is_dead=0", (user_id, guild_id))
    rows = fc.fetchall()
    updates = []
    deaths = []
    for animal_id, satiety, last_fed_str in rows:
        if not last_fed_str: continue
        try:
            last_fed_date = datetime.strptime(last_fed_str[:10], "%Y-%m-%d").date()
        except:
            continue
        days_passed = (today - last_fed_date).days
        if days_passed > 0:
            new_satiety = satiety - days_passed
            if new_satiety <= -1:
                deaths.append((now_str, today.isoformat(), animal_id))
            else:
                updates.append((new_satiety, now_str, animal_id))
        elif satiety is not None and 4 <= satiety <= 8:
            try:
                full_dt = datetime.strptime(last_fed_str[:19], "%Y-%m-%dT%H:%M:%S")
                if (now - full_dt).total_seconds() >= 900:
                    updates.append((3, last_fed_str, animal_id))
            except:
                pass
    if deaths: fc.executemany("UPDATE animals SET is_dead=1, satiety=-1, last_fed=?, death_date=? WHERE id=?", deaths)
    if updates: fc.executemany("UPDATE animals SET satiety=?, last_fed=? WHERE id=?", updates)
    farm_conn.commit()
    fc.execute("DELETE FROM animals WHERE user_id=? AND guild_id=? AND is_dead=1 AND death_date IS NOT NULL AND date(death_date) <= date(?, '-3 days')", (user_id, guild_id, today.isoformat()))
    farm_conn.commit()

def get_animals(user_id, guild_id, only_alive=True):
    if only_alive:
        fc.execute("SELECT id, species, weight, satiety, is_dead, death_date, gender, birth_date FROM animals WHERE user_id=? AND guild_id=? AND is_dead=0 ORDER BY species, id", (user_id, guild_id))
    else:
        fc.execute("SELECT id, species, weight, satiety, is_dead, death_date, gender, birth_date FROM animals WHERE user_id=? AND guild_id=? ORDER BY is_dead, species, id", (user_id, guild_id))
    return fc.fetchall()

def add_animal(user_id, guild_id, species, weight=None, satiety=2, last_fed=None, gender=None, birth_date=None):
    if species not in SPECIES_INFO: raise ValueError(f"Неизвестное животное: {species}")
    min_w, max_w = SPECIES_INFO[species]["min"], SPECIES_INFO[species]["max"]
    if weight is None: weight = round(random.uniform(min_w, max_w), 2)
    else: weight = max(min_w, min(max_w, weight))
    if last_fed is None: last_fed = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    if gender is None: gender = random.choice(["male", "female"])
    fc.execute("INSERT INTO animals (user_id, guild_id, species, weight, satiety, last_fed, gender, birth_date) VALUES (?,?,?,?,?,?,?,?)",
               (user_id, guild_id, species, weight, satiety, last_fed, gender, birth_date))
    farm_conn.commit()
    return fc.lastrowid

def remove_animals_of_species(user_id, guild_id, species):
    fc.execute("DELETE FROM animals WHERE user_id=? AND guild_id=? AND species=?", (user_id, guild_id, species))
    farm_conn.commit()

def set_animal_weight(animal_id, weight):
    species_row = fc.execute("SELECT species FROM animals WHERE id=?", (animal_id,)).fetchone()
    if not species_row: return
    species = species_row[0]
    info = SPECIES_INFO[species]
    weight = max(info["min"], min(info["max"], weight))
    fc.execute("UPDATE animals SET weight=? WHERE id=?", (weight, animal_id))
    farm_conn.commit()

def get_daily_breeding_attempts(user_id, guild_id):
    today_str = date.today().isoformat()
    fc.execute("SELECT attempts FROM breeding_attempts WHERE user_id=? AND guild_id=? AND attempt_date=?", (user_id, guild_id, today_str))
    row = fc.fetchone()
    return row[0] if row else 0

def increment_breeding_attempts(user_id, guild_id):
    today_str = date.today().isoformat()
    fc.execute("INSERT INTO breeding_attempts (user_id, guild_id, attempt_date, attempts) VALUES (?,?,?,1) ON CONFLICT(user_id, guild_id, attempt_date) DO UPDATE SET attempts = attempts + 1",
               (user_id, guild_id, today_str))
    farm_conn.commit()

# ==================== ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ ИНВЕНТАРЯ ====================
def get_inventory(user_id, guild_id):
    inv_c.execute("SELECT slot, item_name FROM inventory WHERE user_id=? AND guild_id=? ORDER BY slot", (user_id, guild_id))
    return inv_c.fetchall()

def find_free_slot(user_id, guild_id):
    inv_c.execute("SELECT slot FROM inventory WHERE user_id=? AND guild_id=? ORDER BY slot", (user_id, guild_id))
    used = {row[0] for row in inv_c.fetchall()}
    for i in range(1, MAX_SLOTS + 1):
        if i not in used:
            return i
    return None

def add_item(user_id, guild_id, item_name):
    slot = find_free_slot(user_id, guild_id)
    if slot is None:
        return False
    inv_c.execute("INSERT OR REPLACE INTO inventory (user_id, guild_id, slot, item_name) VALUES (?,?,?,?)",
                  (user_id, guild_id, slot, item_name))
    inv_conn.commit()
    return True

def remove_item(user_id, guild_id, slot):
    inv_c.execute("DELETE FROM inventory WHERE user_id=? AND guild_id=? AND slot=?", (user_id, guild_id, slot))
    inv_conn.commit()

def get_item(user_id, guild_id, slot):
    inv_c.execute("SELECT item_name FROM inventory WHERE user_id=? AND guild_id=? AND slot=?", (user_id, guild_id, slot))
    row = inv_c.fetchone()
    return row[0] if row else None

def build_inventory_embed(user_id, guild_id):
    member = bot.get_guild(guild_id).get_member(user_id) if bot.get_guild(guild_id) else None
    name = member.display_name if member else f"ID {user_id}"
    items = get_inventory(user_id, guild_id)
    desc = ""
    if not items:
        desc = "Инвентарь пуст."
    else:
        for slot, item_name in items:
            desc += f"`[{slot}]` {item_name}\n"
    embed = discord.Embed(title=f"🎒 Инвентарь {name}", description=desc, color=0x7289da)
    embed.set_footer(text=f"Слотов использовано: {len(items)}/{MAX_SLOTS}")
    return embed

# ==================== DISCORD БОТ ====================
intents = discord.Intents.default()
intents.message_content = True
intents.members = True
intents.reactions = True
bot = commands.Bot(command_prefix=".", intents=intents)

def is_admin(ctx):
    return ctx.author.id in ADMIN_IDS

# ==================== VIEW КЛАССЫ (ФЕРМА) ====================
class TimedView(discord.ui.View):
    def __init__(self, timeout=600):
        super().__init__(timeout=timeout)
        self.message = None
        self._stopped = False
    def stop(self):
        super().stop()
        self._stopped = True
    async def on_timeout(self):
        if self._stopped: return
        if self.message:
            try: await self.message.delete()
            except: pass

class FarmMainView(TimedView):
    def __init__(self, user_id, guild_id, message):
        super().__init__()
        self.user_id = user_id
        self.guild_id = guild_id
        self.message = message
    @discord.ui.button(label="Взаимодействовать", style=discord.ButtonStyle.primary)
    async def interact(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id: await interaction.response.send_message("Это не ваше хозяйство.", ephemeral=True); return
        await interaction.response.defer()
        update_animals_status(self.user_id, self.guild_id)
        new_view = InteractView(self.user_id, self.guild_id, interaction.message)
        embed = build_interact_embed(self.user_id, self.guild_id)
        self.stop()
        await interaction.message.edit(embed=embed, view=new_view)

class InteractView(TimedView):
    def __init__(self, user_id, guild_id, message):
        super().__init__()
        self.user_id = user_id
        self.guild_id = guild_id
        self.message = message
    @discord.ui.button(label="Подробнее", style=discord.ButtonStyle.secondary)
    async def detail(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id: await interaction.response.send_message("Это не ваше хозяйство.", ephemeral=True); return
        await interaction.response.defer()
        await asyncio.sleep(0)
        animals = get_animals(self.user_id, self.guild_id, only_alive=False)
        new_view = DetailView(self.user_id, self.guild_id, animals, interaction.message)
        embed = build_detail_embed(self.user_id, self.guild_id, animals)
        self.stop()
        await interaction.message.edit(embed=embed, view=new_view)
    @discord.ui.button(label="Размножить", style=discord.ButtonStyle.primary)
    async def breed(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id: await interaction.response.send_message("Это не ваше хозяйство.", ephemeral=True); return
        await interaction.response.defer()
        animals = get_animals(self.user_id, self.guild_id, only_alive=True)
        pairs = {}
        for a in animals:
            if a[7] is not None: continue
            sp = a[1]; g = a[6]
            if g not in ("male", "female"): continue
            pairs.setdefault(sp, {"male": False, "female": False})
            pairs[sp][g] = True
        breedable = [sp for sp, v in pairs.items() if v["male"] and v["female"]]
        if not breedable:
            await interaction.followup.send("Нет подходящих пар для размножения (нужны взрослые самец и самка одного вида).", ephemeral=True)
            return
        new_view = BreedView(self.user_id, self.guild_id, breedable, interaction.message)
        embed = build_breed_embed(self.user_id, self.guild_id, breedable)
        self.stop()
        await interaction.message.edit(embed=embed, view=new_view)
    @discord.ui.button(label="Назад", style=discord.ButtonStyle.secondary)
    async def back(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id: await interaction.response.send_message("Это не ваше хозяйство.", ephemeral=True); return
        await interaction.response.defer()
        new_view = FarmMainView(self.user_id, self.guild_id, interaction.message)
        embed = build_main_embed(self.user_id, self.guild_id)
        self.stop()
        await interaction.message.edit(embed=embed, view=new_view)

class BreedView(TimedView):
    def __init__(self, user_id, guild_id, breedable_species, message):
        super().__init__()
        self.user_id = user_id
        self.guild_id = guild_id
        self.message = message
        for sp in breedable_species:
            emoji = SPECIES_INFO[sp]["emoji"]
            btn = discord.ui.Button(label=f"Размножить {sp}", style=discord.ButtonStyle.success, emoji=emoji)
            btn.callback = self.make_breed_callback(sp)
            self.add_item(btn)
        back_btn = discord.ui.Button(label="Назад", style=discord.ButtonStyle.secondary)
        back_btn.callback = self.go_back
        self.add_item(back_btn)
    def make_breed_callback(self, species):
        async def callback(interaction: discord.Interaction):
            if interaction.user.id != self.user_id: await interaction.response.send_message("Это не ваше хозяйство.", ephemeral=True); return
            await interaction.response.defer()
            attempts = get_daily_breeding_attempts(self.user_id, self.guild_id)
            if attempts >= MAX_BREEDING_ATTEMPTS:
                await interaction.followup.send("Вы исчерпали лимит попыток размножения на сегодня (3).", ephemeral=True)
                return
            provisions = get_user_provisions(self.user_id, self.guild_id)
            if provisions < BREEDING_COST:
                await interaction.followup.send(f"Недостаточно провианта! Нужно {BREEDING_COST} ед.", ephemeral=True)
                return
            set_user_provisions(self.user_id, self.guild_id, provisions - BREEDING_COST)
            increment_breeding_attempts(self.user_id, self.guild_id)
            if random.random() < BREEDING_SUCCESS_CHANCE:
                min_w = SPECIES_INFO[species]["min"]
                baby_weight = round(random.uniform(min_w, min_w*1.1), 2)
                add_animal(self.user_id, self.guild_id, species, weight=baby_weight, satiety=2,
                           gender=random.choice(["male", "female"]), birth_date=date.today().isoformat())
                await interaction.followup.send(f"🎉 Поздравляем! У вас появился детёныш {species}!", ephemeral=True)
            else:
                await interaction.followup.send("К сожалению, размножение не удалось. Попробуйте ещё раз.", ephemeral=True)
            animals = get_animals(self.user_id, self.guild_id, only_alive=False)
            new_view = DetailView(self.user_id, self.guild_id, animals, interaction.message)
            embed = build_detail_embed(self.user_id, self.guild_id, animals)
            self.stop()
            await interaction.message.edit(embed=embed, view=new_view)
        return callback
    async def go_back(self, interaction: discord.Interaction):
        if interaction.user.id != self.user_id: await interaction.response.send_message("Это не ваше хозяйство.", ephemeral=True); return
        await interaction.response.defer()
        new_view = InteractView(self.user_id, self.guild_id, interaction.message)
        embed = build_interact_embed(self.user_id, self.guild_id)
        self.stop()
        await interaction.message.edit(embed=embed, view=new_view)

class DetailView(TimedView):
    def __init__(self, user_id, guild_id, animals, message, page=0):
        super().__init__()
        self.user_id = user_id
        self.guild_id = guild_id
        self.message = message
        self.animals = animals
        self.page = page
        self.per_page = 3
        alive = [a for a in animals if a[4] == 0]
        self.total_pages = max(1, -(-len(alive) // self.per_page))
        start = page * self.per_page
        end = start + self.per_page
        page_alive = alive[start:end]
        counter = {}
        for a in page_alive:
            sp = a[1]
            counter[sp] = counter.get(sp, 0) + 1
            idx = counter[sp]
            emoji = SPECIES_INFO[sp]["emoji"]
            btn = discord.ui.Button(label=f"{sp} #{idx} Накормить", style=discord.ButtonStyle.success, emoji=emoji)
            btn.callback = self.make_feed_callback(a[0], sp)
            self.add_item(btn)
        if self.total_pages > 1:
            prev_btn = discord.ui.Button(label="◀️", style=discord.ButtonStyle.secondary, disabled=(page == 0))
            prev_btn.callback = self.prev_page
            self.add_item(prev_btn)
            next_btn = discord.ui.Button(label="▶️", style=discord.ButtonStyle.secondary, disabled=(page == self.total_pages - 1))
            next_btn.callback = self.next_page
            self.add_item(next_btn)
        back_btn = discord.ui.Button(label="Назад", style=discord.ButtonStyle.secondary)
        back_btn.callback = self.go_back
        self.add_item(back_btn)

    async def prev_page(self, interaction: discord.Interaction):
        if interaction.user.id != self.user_id: await interaction.response.send_message("Это не ваше хозяйство.", ephemeral=True); return
        await interaction.response.defer()
        animals = get_animals(self.user_id, self.guild_id, only_alive=False)
        new_view = DetailView(self.user_id, self.guild_id, animals, interaction.message, page=self.page - 1)
        embed = build_detail_embed(self.user_id, self.guild_id, animals, page=self.page - 1)
        self.stop()
        await interaction.message.edit(embed=embed, view=new_view)
    async def next_page(self, interaction: discord.Interaction):
        if interaction.user.id != self.user_id: await interaction.response.send_message("Это не ваше хозяйство.", ephemeral=True); return
        await interaction.response.defer()
        animals = get_animals(self.user_id, self.guild_id, only_alive=False)
        new_view = DetailView(self.user_id, self.guild_id, animals, interaction.message, page=self.page + 1)
        embed = build_detail_embed(self.user_id, self.guild_id, animals, page=self.page + 1)
        self.stop()
        await interaction.message.edit(embed=embed, view=new_view)
    async def go_back(self, interaction: discord.Interaction):
        if interaction.user.id != self.user_id: await interaction.response.send_message("Это не ваше хозяйство.", ephemeral=True); return
        await interaction.response.defer()
        new_view = InteractView(self.user_id, self.guild_id, interaction.message)
        embed = build_interact_embed(self.user_id, self.guild_id)
        self.stop()
        await interaction.message.edit(embed=embed, view=new_view)

    def make_feed_callback(self, animal_id, species):
        async def callback(interaction: discord.Interaction):
            if interaction.user.id != self.user_id: await interaction.response.send_message("Это не ваше хозяйство.", ephemeral=True); return
            await interaction.response.defer()
            update_animals_status(self.user_id, self.guild_id)
            fc.execute("SELECT id, species, weight, satiety, is_dead, birth_date FROM animals WHERE id=?", (animal_id,))
            row = fc.fetchone()
            if not row or row[4] != 0:
                await interaction.followup.send("Это животное уже не живо.", ephemeral=True)
                return
            weight = row[2]; satiety = row[3]
            cost = int((weight // 100) * 30 + (weight % 100) * 3)
            provisions = get_user_provisions(self.user_id, self.guild_id)
            if provisions < cost:
                await interaction.followup.send(f"Недостаточно провианта! Нужно {cost} ед., у вас {provisions} ед.", ephemeral=True)
                return
            set_user_provisions(self.user_id, self.guild_id, provisions - cost)
            now = datetime.now()
            max_weight = SPECIES_INFO[species]["max"]
            critical = False
            if satiety < 9:
                new_satiety = satiety + 1
                new_weight = weight
                if satiety < 2 and weight < max_weight:
                    new_weight = round(min(weight + 3, max_weight), 2)
                fc.execute("UPDATE animals SET satiety=?, weight=?, last_fed=? WHERE id=?",
                           (new_satiety, new_weight, now.strftime("%Y-%m-%dT%H:%M:%S"), animal_id))
                if new_satiety == 9: critical = True
            else: critical = True
            farm_conn.commit()
            if critical:
                self.stop()
                asyncio.create_task(explosion_sequence(interaction.message, self.user_id, self.guild_id,
                                                       [(species, animal_id)], from_detail=True))
                return
            else:
                animals = get_animals(self.user_id, self.guild_id, only_alive=False)
                new_page = min(self.page, max(0, -(-len([a for a in animals if a[4] == 0]) // self.per_page) - 1))
                new_view = DetailView(self.user_id, self.guild_id, animals, interaction.message, page=new_page)
                embed = build_detail_embed(self.user_id, self.guild_id, animals, page=new_page)
                self.stop()
                await interaction.message.edit(embed=embed, view=new_view)
        return callback

class ExplosionView(discord.ui.View):
    def __init__(self): super().__init__(timeout=None)

async def explosion_sequence(message, user_id, guild_id, species_id_pairs, from_detail=False):
    animals = get_animals(user_id, guild_id, only_alive=False)
    embed = build_detail_embed(user_id, guild_id, animals) if from_detail else build_interact_embed(user_id, guild_id)
    await message.edit(embed=embed, view=ExplosionView())
    await asyncio.sleep(3)
    now = datetime.now()
    for _, animal_id in species_id_pairs:
        fc.execute("UPDATE animals SET is_dead=2, last_fed=? WHERE id=?", (now.strftime("%Y-%m-%dT%H:%M:%S"), animal_id))
    farm_conn.commit()
    animals = get_animals(user_id, guild_id, only_alive=False)
    embed = build_detail_embed(user_id, guild_id, animals) if from_detail else build_interact_embed(user_id, guild_id)
    species_name = species_id_pairs[0][0] if species_id_pairs else "животного"
    for i in range(5, 0, -1):
        embed.description = f"💥 До разрыва **{species_name}** осталось {i} секунд"
        await message.edit(embed=embed)
        await asyncio.sleep(1)
    embed.description = "💥💥💥"
    await message.edit(embed=embed); await asyncio.sleep(2)
    embed.description = "И что? Ты доволен?"
    await message.edit(embed=embed); await asyncio.sleep(3)
    today_str = date.today().isoformat()
    now_str = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    for _, animal_id in species_id_pairs:
        fc.execute("UPDATE animals SET is_dead=1, satiety=-1, death_date=?, last_fed=? WHERE id=?", (today_str, now_str, animal_id))
    farm_conn.commit()
    update_animals_status(user_id, guild_id)
    animals = get_animals(user_id, guild_id, only_alive=False)
    view = DetailView(user_id, guild_id, animals, message) if from_detail else InteractView(user_id, guild_id, message)
    embed = build_detail_embed(user_id, guild_id, animals) if from_detail else build_interact_embed(user_id, guild_id)
    await message.edit(embed=embed, view=view)

# ==================== ПОСТРОЕНИЕ EMBED (ФЕРМА) ====================
def build_main_embed(user_id, guild_id):
    member = bot.get_guild(guild_id).get_member(user_id) if bot.get_guild(guild_id) else None
    display_name = member.display_name if member else f"ID {user_id}"
    provisions = get_user_provisions(user_id, guild_id)
    animals = get_animals(user_id, guild_id, only_alive=True)
    species_counts, species_satieties = {}, {}
    for _, sp, _, sat, _, _, _, _ in animals:
        species_counts[sp] = species_counts.get(sp, 0) + 1
        species_satieties.setdefault(sp, []).append(sat)
    embed = discord.Embed(title=f"Ферма {display_name}", color=0x2ecc71)
    embed.add_field(name="Провиант на складе", value=f"{provisions} ед.", inline=False)
    if species_counts:
        desc = ""
        for sp, count in species_counts.items():
            emoji = SPECIES_INFO[sp]["emoji"]
            sats = species_satieties[sp]
            if all(s >= 2 for s in sats): state = "Сыты"
            elif any(s == 0 for s in sats): state = "Некоторые истощены"
            else: state = "Некоторые голодны"
            desc += f"{emoji} **{sp}**: {count} шт. — {state}\n"
        embed.add_field(name="Живой скот", value=desc, inline=False)
    else: embed.add_field(name="Живой скот", value="Нет животных.", inline=False)
    dead_animals = get_animals(user_id, guild_id, only_alive=False)
    dead_info = {}
    today = date.today()
    for _, sp, _, _, is_dead, death_date_str, _, _ in dead_animals:
        if is_dead == 1 and death_date_str:
            death_date = datetime.strptime(death_date_str, "%Y-%m-%d").date()
            days_dead = (today - death_date).days
            if days_dead < 3:
                stage = ROT_STAGES.get(days_dead, "Гнилая туша")
                dead_info.setdefault(sp, {"count": 0, "stage": stage})
                dead_info[sp]["count"] += 1
    if dead_info:
        desc = ""
        for sp, data in dead_info.items():
            emoji = SPECIES_INFO[sp]["emoji"]
            desc += f"{emoji} ~~{sp}~~: {data['count']} шт. ({data['stage']})\n"
        embed.add_field(name="Мёртвый скот", value=desc, inline=False)
    return embed

def build_interact_embed(user_id, guild_id):
    member = bot.get_guild(guild_id).get_member(user_id) if bot.get_guild(guild_id) else None
    display_name = member.display_name if member else f"ID {user_id}"
    provisions = get_user_provisions(user_id, guild_id)
    animals = get_animals(user_id, guild_id, only_alive=True)
    species_data = {}
    for _, sp, weight, satiety, _, _, gender, birth_date in animals:
        if sp not in species_data: species_data[sp] = {"weights": [], "satieties": [], "genders": [], "birth_dates": []}
        species_data[sp]["weights"].append(weight)
        species_data[sp]["satieties"].append(satiety)
        species_data[sp]["genders"].append(gender)
        species_data[sp]["birth_dates"].append(birth_date)
    embed = discord.Embed(title=f"Уход за скотом ({display_name})", color=0x3498db)
    embed.add_field(name="Провиант", value=f"{provisions} ед.", inline=False)
    for sp, data in species_data.items():
        emoji = SPECIES_INFO[sp]["emoji"]
        total_weight = round(sum(data["weights"]), 2)
        sats = data["satieties"]
        if all(s >= 2 for s in sats): state = "Сыты"
        elif any(s == 0 for s in sats): state = "Некоторые истощены"
        else: state = "Некоторые голодны"
        text = f"{emoji} **{sp}** — {len(sats)} шт.\nОбщий вес: {total_weight} кг\nСостояние: {state}"
        embed.add_field(name=sp, value=text, inline=False)
    if not species_data: embed.add_field(name="Животные", value="У вас нет живого скота.", inline=False)
    return embed

def build_detail_embed(user_id, guild_id, animals=None, page=0):
    if animals is None: animals = get_animals(user_id, guild_id, only_alive=False)
    member = bot.get_guild(guild_id).get_member(user_id) if bot.get_guild(guild_id) else None
    display_name = member.display_name if member else f"ID {user_id}"
    embed = discord.Embed(title=f"Подробный список ({display_name})", color=0x9b59b6)
    if not animals: embed.description = "Скот отсутствует."; return embed
    alive = [a for a in animals if a[4] == 0]
    exploding = [a for a in animals if a[4] == 2]
    dead = [a for a in animals if a[4] == 1]
    per_page = 3
    total_alive = len(alive)
    total_pages = max(1, -(-total_alive // per_page))
    page = max(0, min(page, total_pages - 1))
    start = page * per_page
    end = start + per_page
    page_alive = alive[start:end]
    lines = []
    counter = {}
    today = date.today()
    for a in page_alive:
        sp = a[1]; counter[sp] = counter.get(sp, 0) + 1; idx = counter[sp]
        weight, satiety, gender, birth_date_str = a[2], a[3], a[6], a[7]
        state = SATIETY_NAMES.get(satiety, "???")
        if gender == "male": gender_letter = "М"
        elif gender == "female": gender_letter = "Д"
        else: gender_letter = "?"
        if birth_date_str:
            birth = datetime.strptime(birth_date_str, "%Y-%m-%d").date()
            days_left = 3 - (today - birth).days
            age_info = f" (детёныш, осталось {days_left} дн.)"
        else: age_info = ""
        emoji = SPECIES_INFO[sp]["emoji"]
        lines.append(f"{emoji} **{sp} #{idx}** ({gender_letter}): {weight} кг, {state}{age_info}")
    for a in exploding:
        sp = a[1]; counter[sp] = counter.get(sp, 0) + 1; idx = counter[sp]
        emoji = SPECIES_INFO[sp]["emoji"]
        lines.append(f"{emoji} **{sp} #{idx}**: {a[2]} кг, 💥 **ВЗРЫВАЕТСЯ**")
    for a in dead:
        sp = a[1]; counter[sp] = counter.get(sp, 0) + 1; idx = counter[sp]
        death_date_str = a[5]
        if death_date_str:
            death_date = datetime.strptime(death_date_str, "%Y-%m-%d").date()
            days_dead = (today - death_date).days
            if days_dead < 3: stage = ROT_STAGES.get(days_dead, "Гнилая туша")
            else: continue
        else: stage = "Свежая туша"
        emoji = SPECIES_INFO[sp]["emoji"]
        lines.append(f"{emoji} ~~{sp} #{idx}~~: {a[2]} кг, **{stage}**")
    if total_pages > 1: embed.set_footer(text=f"Страница {page + 1}/{total_pages}")
    embed.description = "\n".join(lines) if lines else "Пусто."
    return embed

def build_breed_embed(user_id, guild_id, breedable_species):
    provisions = get_user_provisions(user_id, guild_id)
    attempts = get_daily_breeding_attempts(user_id, guild_id)
    embed = discord.Embed(title="Размножение", color=0xe67e22)
    embed.add_field(name="Провиант", value=f"{provisions} ед.", inline=True)
    embed.add_field(name="Попытки сегодня", value=f"{attempts}/{MAX_BREEDING_ATTEMPTS}", inline=True)
    embed.add_field(name="Стоимость попытки", value=f"{BREEDING_COST} ед.", inline=False)
    if breedable_species:
        desc = "Доступные виды:\n" + "\n".join(f"{SPECIES_INFO[sp]['emoji']} **{sp}**" for sp in breedable_species)
    else: desc = "Нет подходящих пар."
    embed.description = desc
    return embed

# ==================== КОМАНДЫ ФЕРМЫ ====================
@bot.command(name="farm")
async def farm(ctx):
    try: await ctx.message.delete()
    except: pass
    user_id, guild_id = ctx.author.id, ctx.guild.id
    update_animals_status(user_id, guild_id)
    embed = build_main_embed(user_id, guild_id)
    msg = await ctx.send(embed=embed)
    view = FarmMainView(user_id, guild_id, msg)
    view.message = msg
    await msg.edit(view=view)

@bot.command(name="stats")
async def stats(ctx, member: discord.Member):
    try: await ctx.message.delete()
    except: pass
    update_animals_status(member.id, ctx.guild.id)
    embed = build_main_embed(member.id, ctx.guild.id)
    msg = await ctx.send(embed=embed)
    view = FarmMainView(member.id, ctx.guild.id, msg)
    view.message = msg
    await msg.edit(view=view)

@bot.command(name="solt")
@commands.check(is_admin)
async def solt(ctx, member: discord.Member, amount: int):
    if amount < 0: await ctx.send("Количество провианта не может быть отрицательным.", delete_after=10); return
    set_user_provisions(member.id, ctx.guild.id, amount)
    await ctx.send(f"Установлено {amount} ед. провианта для {member.display_name}.", delete_after=10)

@bot.command(name="dez")
@commands.check(is_admin)
async def dez(ctx, member: discord.Member, species: str, count: int, gender: str = None):
    if species not in SPECIES_INFO: await ctx.send("Неизвестное животное. Проверьте название.", delete_after=10); return
    if count < 0: await ctx.send("Количество не может быть отрицательным.", delete_after=10); return
    if gender and gender.lower() not in ("male", "female", "random"): await ctx.send("Пол должен быть male, female или random.", delete_after=10); return
    for _ in range(count):
        g = gender.lower() if gender else "random"
        if g == "random": g = random.choice(["male", "female"])
        add_animal(member.id, ctx.guild.id, species, gender=g)
    await ctx.send(f"{member.display_name} получил {count} шт. {species}.", delete_after=10)

@bot.command(name="kig")
@commands.check(is_admin)
async def kig(ctx, member: discord.Member, species: str, weight: float, index: int = None):
    if species not in SPECIES_INFO: await ctx.send("Неизвестное животное.", delete_after=10); return
    info = SPECIES_INFO[species]
    if weight < info["min"] or weight > info["max"]: await ctx.send(f"Вес должен быть от {info['min']} до {info['max']} кг.", delete_after=10); return
    all_animals = get_animals(member.id, ctx.guild.id, only_alive=True)
    alive_of_species = [a for a in all_animals if a[1] == species]
    if not alive_of_species: await ctx.send("У пользователя нет живых особей этого вида.", delete_after=10); return
    if index is None:
        for a in alive_of_species: set_animal_weight(a[0], weight)
        await ctx.send(f"Вес всех {species} ({len(alive_of_species)} шт.) установлен на {weight} кг.", delete_after=10)
    else:
        if index < 1 or index > len(alive_of_species): await ctx.send(f"Номер особи должен быть от 1 до {len(alive_of_species)}.", delete_after=10); return
        animal_id = alive_of_species[index-1][0]
        set_animal_weight(animal_id, weight)
        await ctx.send(f"Вес {species} #{index} установлен на {weight} кг.", delete_after=10)

@bot.command(name="dead")
@commands.check(is_admin)
async def dead(ctx, member: discord.Member, species: str, index: int, stage: int = 0):
    if species not in SPECIES_INFO: await ctx.send("Неизвестное животное.", delete_after=10); return
    if stage not in (0, 1, 2): await ctx.send("Стадия гниения должна быть 0 (свежая), 1 (вонючая) или 2 (гнилая).", delete_after=10); return
    all_animals = get_animals(member.id, ctx.guild.id, only_alive=True)
    alive_of_species = [a for a in all_animals if a[1] == species]
    if not alive_of_species: await ctx.send("У пользователя нет живых особей этого вида.", delete_after=10); return
    if index < 1 or index > len(alive_of_species): await ctx.send(f"Номер особи должен быть от 1 до {len(alive_of_species)}.", delete_after=10); return
    animal_id = alive_of_species[index-1][0]
    death_date = (date.today() - timedelta(days=stage)).isoformat()
    fc.execute("UPDATE animals SET is_dead=1, satiety=-1, death_date=?, last_fed=? WHERE id=?",
               (death_date, datetime.now().strftime("%Y-%m-%dT%H:%M:%S"), animal_id))
    farm_conn.commit()
    stage_name = ROT_STAGES[stage]
    await ctx.send(f"Животное {species} #{index} помечено как мёртвое ({stage_name}).", delete_after=10)

@bot.command(name="clear")
@commands.check(is_admin)
async def clear(ctx, member: discord.Member, action: str, *args):
    action = action.lower()
    guild_id = ctx.guild.id
    user_id = member.id
    if action == "all":
        set_user_provisions(user_id, guild_id, 0)
        fc.execute("DELETE FROM animals WHERE user_id=? AND guild_id=?", (user_id, guild_id))
        farm_conn.commit()
        await ctx.send(f"Полная очистка данных {member.display_name} выполнена.", delete_after=10)
    elif action == "provisions":
        set_user_provisions(user_id, guild_id, 0)
        await ctx.send(f"Провиант {member.display_name} обнулён.", delete_after=10)
    elif action == "animals":
        fc.execute("DELETE FROM animals WHERE user_id=? AND guild_id=?", (user_id, guild_id))
        farm_conn.commit()
        await ctx.send(f"Все животные {member.display_name} удалены.", delete_after=10)
    elif action == "species":
        if not args: await ctx.send("Укажите название вида.", delete_after=10); return
        species = args[0]
        if species not in SPECIES_INFO: await ctx.send("Неизвестное животное.", delete_after=10); return
        remove_animals_of_species(user_id, guild_id, species)
        await ctx.send(f"Все особи {species} у {member.display_name} удалены.", delete_after=10)
    elif action == "dead":
        fc.execute("DELETE FROM animals WHERE user_id=? AND guild_id=? AND is_dead=1", (user_id, guild_id))
        farm_conn.commit()
        await ctx.send(f"Все мёртвые животные {member.display_name} удалены.", delete_after=10)
    elif action == "breeding":
        today_str = date.today().isoformat()
        fc.execute("DELETE FROM breeding_attempts WHERE user_id=? AND guild_id=? AND attempt_date=?", (user_id, guild_id, today_str))
        farm_conn.commit()
        await ctx.send(f"Попытки размножения {member.display_name} на сегодня сброшены.", delete_after=10)
    else: await ctx.send("Неизвестное действие. Доступные: all, provisions, animals, species <вид>, dead, breeding", delete_after=10)

# ==================== МОДАЛИ И VIEW ИНВЕНТАРЯ ====================
class TransferModal(Modal, title="Передача предмета"):
    slot = TextInput(label="Номер слота", placeholder="Введите номер слота (1-25)", required=True, min_length=1, max_length=2)
    receiver = TextInput(label="Получатель", placeholder="Упоминание (@user) или ID", required=True, min_length=1, max_length=50)

    def __init__(self, owner_id, guild_id, message, admin_override=False):
        super().__init__()
        self.owner_id = owner_id
        self.guild_id = guild_id
        self.message = message
        self.admin_override = admin_override

    async def on_submit(self, interaction: discord.Interaction):
        if not self.admin_override and interaction.user.id != self.owner_id:
            await interaction.response.send_message("Это не ваш инвентарь.", ephemeral=True)
            return
        try:
            slot_num = int(self.slot.value)
            if slot_num < 1 or slot_num > MAX_SLOTS:
                await interaction.response.send_message("❌ Неверный номер слота.", ephemeral=True)
                return
        except ValueError:
            await interaction.response.send_message("❌ Введите числовой номер слота.", ephemeral=True)
            return
        item = get_item(self.owner_id, self.guild_id, slot_num)
        if item is None:
            await interaction.response.send_message(f"❌ В слоте {slot_num} нет предмета.", ephemeral=True)
            return
        receiver_str = self.receiver.value.strip()
        guild = interaction.guild
        if receiver_str.startswith("<@") and receiver_str.endswith(">"):
            try:
                receiver_id = int(receiver_str.replace("<@", "").replace("!", "").replace(">", ""))
                receiver = guild.get_member(receiver_id)
            except:
                receiver = None
        else:
            try:
                receiver_id = int(receiver_str)
                receiver = guild.get_member(receiver_id)
            except:
                receiver = None
        if receiver is None:
            await interaction.response.send_message("❌ Получатель не найден на сервере.", ephemeral=True)
            return
        if receiver.bot:
            await interaction.response.send_message("❌ Нельзя передавать предметы ботам.", ephemeral=True)
            return
        if receiver.id == self.owner_id:
            await interaction.response.send_message("❌ Нельзя передавать предмет самому себе.", ephemeral=True)
            return
        if find_free_slot(receiver.id, self.guild_id) is None:
            await interaction.response.send_message("❌ У получателя нет свободных слотов в инвентаре.", ephemeral=True)
            return
        remove_item(self.owner_id, self.guild_id, slot_num)
        add_item(receiver.id, self.guild_id, item)
        embed = build_inventory_embed(self.owner_id, self.guild_id)
        view = InventoryView(self.owner_id, self.guild_id, message=self.message, admin_override=self.admin_override)
        await self.message.edit(embed=embed, view=view)
        await interaction.response.send_message(f"✅ Предмет **{item}** передан {receiver.mention}.", ephemeral=True)

class UseModal(Modal, title="Использовать предмет"):
    slot = TextInput(label="Номер слота", placeholder="Введите номер слота (1-25)", required=True, min_length=1, max_length=2)

    def __init__(self, owner_id, guild_id, message, admin_override=False):
        super().__init__()
        self.owner_id = owner_id
        self.guild_id = guild_id
        self.message = message
        self.admin_override = admin_override

    async def on_submit(self, interaction: discord.Interaction):
        if not self.admin_override and interaction.user.id != self.owner_id:
            await interaction.response.send_message("Это не ваш инвентарь.", ephemeral=True)
            return
        try:
            slot_num = int(self.slot.value)
            if slot_num < 1 or slot_num > MAX_SLOTS:
                await interaction.response.send_message("❌ Неверный номер слота.", ephemeral=True)
                return
        except ValueError:
            await interaction.response.send_message("❌ Введите числовой номер слота.", ephemeral=True)
            return
        item = get_item(self.owner_id, self.guild_id, slot_num)
        if item is None:
            await interaction.response.send_message(f"❌ В слоте {slot_num} нет предмета.", ephemeral=True)
            return
        remove_item(self.owner_id, self.guild_id, slot_num)
        embed = build_inventory_embed(self.owner_id, self.guild_id)
        view = InventoryView(self.owner_id, self.guild_id, message=self.message, admin_override=self.admin_override)
        await self.message.edit(embed=embed, view=view)
        await interaction.response.send_message(f"✅ Предмет **{item}** использован и удалён из инвентаря.", ephemeral=True)

class InventoryView(discord.ui.View):
    def __init__(self, owner_id, guild_id, message=None, timeout=20, admin_override=False):
        super().__init__(timeout=timeout)
        self.owner_id = owner_id
        self.guild_id = guild_id
        self.message = message
        self.admin_override = admin_override

    async def on_timeout(self):
        if self.message:
            try: await self.message.delete()
            except: pass

    @discord.ui.button(label="Передать", style=discord.ButtonStyle.primary)
    async def transfer(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not self.admin_override and interaction.user.id != self.owner_id:
            await interaction.response.send_message("Это не ваш инвентарь.", ephemeral=True)
            return
        modal = TransferModal(self.owner_id, self.guild_id, interaction.message, admin_override=self.admin_override)
        await interaction.response.send_modal(modal)

    @discord.ui.button(label="Использовать", style=discord.ButtonStyle.success)
    async def use(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not self.admin_override and interaction.user.id != self.owner_id:
            await interaction.response.send_message("Это не ваш инвентарь.", ephemeral=True)
            return
        modal = UseModal(self.owner_id, self.guild_id, interaction.message, admin_override=self.admin_override)
        await interaction.response.send_modal(modal)

# ==================== КОМАНДЫ ИНВЕНТАРЯ ====================
@bot.command(name="инвентарь")
async def inventory(ctx):
    """Открыть свой инвентарь."""
    embed = build_inventory_embed(ctx.author.id, ctx.guild.id)
    view = InventoryView(ctx.author.id, ctx.guild.id)
    msg = await ctx.send(embed=embed, view=view)
    view.message = msg

@bot.command(name="check")
@commands.check(is_admin)
async def check(ctx, member: discord.Member):
    """(Админ) Просмотр и управление инвентарём другого пользователя."""
    embed = build_inventory_embed(member.id, ctx.guild.id)
    view = InventoryView(member.id, ctx.guild.id, admin_override=True)
    msg = await ctx.send(embed=embed, view=view)
    view.message = msg

@bot.command(name="delete")
@commands.check(is_admin)
async def delete_item(ctx, member: discord.Member, slot: int):
    """(Админ) Удалить предмет из указанного слота у пользователя."""
    if slot < 1 or slot > MAX_SLOTS:
        await ctx.send(f"❌ Неверный номер слота. Доступны слоты 1–{MAX_SLOTS}.", delete_after=10)
        return
    item = get_item(member.id, ctx.guild.id, slot)
    if item is None:
        await ctx.send(f"❌ У {member.mention} нет предмета в слоте {slot}.", delete_after=10)
        return
    remove_item(member.id, ctx.guild.id, slot)
    await ctx.send(f"✅ Предмет **{item}** удалён из инвентаря {member.mention}.")

@bot.command(name="give")
@commands.check(is_admin)
async def give(ctx, member: discord.Member, *, item: str):
    """(Админ) Выдать предмет указанному участнику."""
    success = add_item(member.id, ctx.guild.id, item)
    if success:
        await ctx.send(f"✅ Предмет **{item}** выдан {member.mention}.")
    else:
        await ctx.send(f"❌ У {member.mention} нет свободных слотов в инвентаре (максимум {MAX_SLOTS}).", delete_after=10)
# ==================== ТЕРМИНАЛ ====================
active_terminals: Dict[Tuple[int, int, int], dict] = {}

def parse_user_mention(mention: str) -> Optional[int]:
    m = re.match(r"<@!?(\d+)>", mention)
    return int(m.group(1)) if m else None

def parse_date(date_str: str) -> Optional[datetime]:
    try: return datetime.strptime(date_str, "%Y-%m-%d")
    except: return None

def get_message_link(guild_id, channel_id, message_id):
    return f"https://discord.com/channels/{guild_id}/{channel_id}/{message_id}"

def parse_say_command(content: str) -> Tuple[Optional[str], Optional[int], Optional[int]]:
    args_part = content[len(".say"):].strip()
    if not args_part: return None, None, None
    channel_match = re.search(r"<#(\d+)>", args_part)
    if not channel_match: return None, None, None
    channel_id = int(channel_match.group(1))
    text = args_part[:channel_match.start()].strip()
    if not text: return None, None, None
    rest = args_part[channel_match.end():].strip()
    if not rest or rest.lower() == "yes": delay = 0
    elif rest.isdigit() and int(rest) >= 0: delay = int(rest)
    else: delay = None
    return text, channel_id, delay

def colorize(text, color):
    codes = {"green":"1;32","red":"1;31","yellow":"1;33","cyan":"1;36","white":"0","prompt":"1;32","processing":"1;33"}
    return f"[{codes.get(color, '0')}m{text}[0m"

async def update_terminal(channel, key, history, links_to_send=None):
    terminal_text = "```ansi\n" + "\n".join(history) + "\n```"
    terminal_state = active_terminals.get(key)
    if not terminal_state: return
    try:
        msg = await channel.fetch_message(terminal_state["message_id"])
        await msg.edit(content=terminal_text)
        active_terminals[key]["history"] = history
        if links_to_send:
            for i in range(0, len(links_to_send), 10):
                await channel.send("\n".join(links_to_send[i:i+10]))
    except Exception as e: print(f"Terminal update error: {e}")

async def safe_delete(message):
    try: await message.delete()
    except: pass

async def gather_all_reactions(guild, user_id, start_date, end_date, progress_callback=None):
    results = []
    end_incl = end_date + timedelta(days=1)
    start_utc = start_date.replace(tzinfo=timezone.utc)
    end_utc = end_incl.replace(tzinfo=timezone.utc)
    targets = []
    for ch in guild.channels:
        if isinstance(ch, discord.TextChannel):
            perms = ch.permissions_for(guild.me)
            if perms.read_messages and perms.read_message_history: targets.append(("text", ch))
        elif isinstance(ch, discord.ForumChannel):
            perms = ch.permissions_for(guild.me)
            if perms.read_messages and perms.read_message_history: targets.append(("forum", ch))
    total = len(targets)
    for idx, (ch_type, ch) in enumerate(targets, 1):
        try:
            if ch_type == "text":
                async for msg in ch.history(limit=GATHER_LIMIT):
                    if msg.created_at < start_utc: break
                    if not (start_utc <= msg.created_at < end_utc): continue
                    for r in msg.reactions:
                        async for u in r.users():
                            if u.id == user_id: results.append((str(r.emoji), msg.id, ch.id, msg.created_at.isoformat()))
            else:
                threads = list(ch.threads)
                try:
                    async for t in ch.archived_threads(limit=None): threads.append(t)
                except: pass
                for thread in threads:
                    try:
                        async for msg in thread.history(limit=GATHER_LIMIT):
                            if msg.created_at < start_utc: break
                            if not (start_utc <= msg.created_at < end_utc): continue
                            for r in msg.reactions:
                                async for u in r.users():
                                    if u.id == user_id: results.append((str(r.emoji), msg.id, thread.id, msg.created_at.isoformat()))
                    except discord.Forbidden: continue
        except discord.Forbidden: continue
        if progress_callback: await progress_callback(idx, total, ch.name if hasattr(ch, 'name') else str(ch))
    return results

@bot.event
async def on_ready():
    print(f"[READY] {bot.user}")

@bot.event
async def on_raw_reaction_add(payload):
    if payload.member and payload.member.bot: return
    try:
        rc.execute("SELECT COUNT(*) FROM reactions")
        if rc.fetchone()[0] >= MAX_REACTIONS:
            rc.execute("DELETE FROM reactions WHERE id = (SELECT MIN(id) FROM reactions)")
        rc.execute("INSERT INTO reactions (user_id, message_id, channel_id, guild_id, emoji) VALUES (?,?,?,?,?)",
                   (payload.user_id, payload.message_id, payload.channel_id, payload.guild_id, str(payload.emoji)))
        react_conn.commit()
    except Exception as e: print(f"[REACTION ERROR] {e}")

@bot.event
async def on_message(message):
    if message.author.bot or not message.guild: return
    content = message.content.strip()
    if not content.startswith("."): return
    parts = content.split()
    cmd = parts[0][1:] if parts else ""

    if cmd not in ("cmd", "exit", "wrim", "say", "reest"):
        await bot.process_commands(message)
        return

    if message.author.id not in ADMIN_IDS:
        await message.channel.send("⛔ Доступ запрещён.")
        return

    key = (message.guild.id, message.channel.id, message.author.id)
    terminal_state = active_terminals.get(key)

    if cmd == "cmd":
        if terminal_state:
            await message.channel.send("⚠️ Терминал уже активен."); return
        history = [colorize("┌──(root@discord)-[~]", "prompt"), colorize("└─$ ", "prompt") + " "]
        prompt_text = "```ansi\n" + "\n".join(history) + "\n```"
        terminal_msg = await message.channel.send(prompt_text)
        active_terminals[key] = {"message_id": terminal_msg.id, "history": history}
        await safe_delete(message)
        return

    if cmd == "exit":
        if not terminal_state:
            await message.channel.send("Терминал не активен."); return
        history = terminal_state["history"][:-1]
        history.append(colorize("Session terminated", "red"))
        final_text = "```ansi\n" + "\n".join(history) + "\n```"
        try:
            msg = await message.channel.fetch_message(terminal_state["message_id"])
            await msg.edit(content=final_text)
        except: pass
        del active_terminals[key]
        await safe_delete(message)
        return

    if not terminal_state:
        await message.channel.send("❌ Сначала активируйте терминал: `.cmd`"); return

    await safe_delete(message)
    history = terminal_state["history"]
    if history[-1].startswith(colorize("└─$ ", "prompt")): history.pop()
    command_line = f"{colorize('└─$ ', 'prompt')}{colorize(content, 'white')}"
    history.append(command_line)
    history.append(colorize("⏳ Processing...", "processing"))
    await update_terminal(message.channel, key, history)
    await asyncio.sleep(0.8)
    history.pop()

    output_lines, links_to_send = [], []

    if cmd == "wrim":
        parts = content.split()
        if len(parts) != 4:
            output_lines.append(colorize("Ошибка: формат .wrim @user YYYY-MM-DD YYYY-MM-DD", "red"))
        else:
            _, user_str, start_str, end_str = parts
            user_id = parse_user_mention(user_str)
            start_date = parse_date(start_str)
            end_date = parse_date(end_str)
            if not user_id or not start_date or not end_date or start_date > end_date:
                output_lines.append(colorize("Ошибка: неверные аргументы.", "red"))
            else:
                user = message.guild.get_member(user_id)
                user_name = user.display_name if user else f"ID {user_id}"
                history.append(colorize(f"Поиск реакций {user_name} по всем каналам...", "cyan"))
                await update_terminal(message.channel, key, history)
                async def progress_callback(current, total, name):
                    temp = history.copy()
                    temp.append(colorize(f"Канал {current}/{total}: {name}", "yellow"))
                    temp.append(colorize("└─$ ", "prompt") + " ")
                    await update_terminal(message.channel, key, temp)
                try:
                    rows = await gather_all_reactions(message.guild, user_id, start_date, end_date, progress_callback=progress_callback)
                except Exception as e:
                    output_lines.append(colorize(f"Ошибка при сборе реакций: {e}", "red"))
                else:
                    if not rows: output_lines.append(colorize("Реакции не найдены.", "yellow"))
                    else:
                        emoji_counts, msg_emojis = {}, {}
                        for emoji, msg_id, ch_id, ts in rows:
                            emoji_counts[emoji] = emoji_counts.get(emoji,0)+1
                            if msg_id not in msg_emojis: msg_emojis[msg_id] = {"channel_id": ch_id, "reactions": []}
                            msg_emojis[msg_id]["reactions"].append(emoji)
                        output_lines.append(colorize(f"👤 {user_name}", "cyan"))
                        output_lines.append(colorize(f"🗓️ {start_str} → {end_str}", "white"))
                        output_lines.append(colorize(f"📈 Всего реакций: {len(rows)}", "white"))
                        top = " ".join(f"{e}x{c}" for e,c in emoji_counts.items())
                        output_lines.append(colorize(f"🏆 {top}", "green"))
                        for msg_id, data in msg_emojis.items():
                            link = get_message_link(message.guild.id, data["channel_id"], msg_id)
                            links_to_send.append(f"🔗 {link} — {', '.join(data['reactions'])}")
        history.extend(output_lines)
        history.append(colorize("└─$ ", "prompt") + " ")
        await update_terminal(message.channel, key, history, links_to_send)

    elif cmd == "say":
        text, ch_id, delay = parse_say_command(content)
        if text is None or ch_id is None: output_lines.append(colorize("Ошибка: формат .say <текст> #канал [yes|минуты]", "red"))
        elif delay is None: output_lines.append(colorize("Ошибка: задержка должна быть 'yes' или целым числом.", "red"))
        else:
            channel = message.guild.get_channel(ch_id)
            if not channel: output_lines.append(colorize("Канал не найден.", "red"))
            elif not channel.permissions_for(message.guild.me).send_messages: output_lines.append(colorize("Нет прав на отправку.", "red"))
            else:
                if delay > 0:
                    history.append(colorize(f"Сообщение будет отправлено в {channel.mention} через {delay} мин.", "cyan"))
                    history.append(colorize("└─$ ", "prompt") + " ")
                    await update_terminal(message.channel, key, history)
                    await asyncio.sleep(delay * 60)
                    history.pop(); history.pop()
                try:
                    await channel.send(text)
                    result = colorize(f"✅ Сообщение отправлено в {channel.mention}", "green")
                except Exception as e: result = colorize(f"Ошибка: {e}", "red")
                history.append(result); history.append(colorize("└─$ ", "prompt") + " ")
                await update_terminal(message.channel, key, history)
                return
        history.extend(output_lines)
        history.append(colorize("└─$ ", "prompt") + " ")
        await update_terminal(message.channel, key, history)

    elif cmd == "reest":
        rc.execute("DELETE FROM reactions"); react_conn.commit()
        output_lines.append(colorize("База реакций очищена.", "green"))
        history.extend(output_lines); history.append(colorize("└─$ ", "prompt") + " ")
        await update_terminal(message.channel, key, history)

    else:
        output_lines.append(colorize("bash: команда не найдена", "red"))
        history.extend(output_lines); history.append(colorize("└─$ ", "prompt") + " ")
        await update_terminal(message.channel, key, history)
# ==================== ДРУГИЕ КОМАНДЫ ====================
@bot.command(name="вызватьКуртизанку")
async def call_courtesan(ctx):
    await ctx.send("Твилечки не хотят к тебе ехать потому-что ты воняешь на весь посёлок гнилью")

@bot.command(name="убитьКуртизанку")
async def call_courtesan(ctx):
    await ctx.send("**[RP]** Жирная Куртизанка лопнула.")

@bot.command(name="трахнутьКуртизанку")
async def call_courtesan(ctx):
    await ctx.send("**[RP]** *У вас не встал на ёё жировые складки*")

@bot.command(name="трахнутьКвазара")
async def call_courtesan(ctx):
    await ctx.send("**[RP]** *Нет иди нахуй*")
# ==================== ОБРАБОТЧИКИ ОШИБОК ====================
@solt.error
@dez.error
@kig.error
@dead.error
@clear.error
@check.error
@delete_item.error
@give.error
async def admin_error(ctx, error):
    if isinstance(error, commands.CheckFailure):
        await ctx.send("⛔ Доступ запрещён. Вы не являетесь администратором бота.", delete_after=10)
    elif isinstance(error, commands.MissingPermissions):
        await ctx.send("У вас недостаточно прав для этой команды.", delete_after=10)
    elif isinstance(error, commands.MemberNotFound):
        await ctx.send("Пользователь не найден.", delete_after=10)
    elif isinstance(error, commands.BadArgument):
        await ctx.send("Неверный аргумент. Проверьте правильность ввода.", delete_after=10)
    else:
        print(f"Admin command error: {error}")
        await ctx.send("Произошла непредвиденная ошибка.", delete_after=10)

@bot.event
async def on_command_error(ctx, error):
    if isinstance(error, commands.CommandNotFound): return
    if isinstance(error, commands.CheckFailure):
        await ctx.send("⛔ Доступ запрещён.", delete_after=10)
    elif isinstance(error, discord.Forbidden):
        await ctx.send("Боту не хватает прав.", delete_after=10)
    elif isinstance(error, commands.MissingPermissions):
        await ctx.send("У вас недостаточно прав.", delete_after=10)
    else:
        print(f"Unhandled error: {error}")
        await ctx.send("Что-то пошло не так.", delete_after=10)

# ==================== ЗАПУСК ====================
if __name__ == "__main__":
    bot.run(os.environ.get("BOT_TOKEN"))
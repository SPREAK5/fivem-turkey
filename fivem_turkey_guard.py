# FiveM Turkey Guard — Python 3.10+ / discord.py 2.6+
# Kurulum: py -m pip install -U "discord.py>=2.6,<3"
# Çalıştırma: py fivem_turkey_guard.py
#
# Developer Portal > Bot > SERVER MEMBERS INTENT ve MESSAGE CONTENT INTENT aç.
# Botu bot + applications.commands kapsamlarıyla ve Rolleri Yönet,
# Kanalları Görüntüle, Mesaj Gönder, Bağlantı Yerleştir izinleriyle davet et.
# Botun rolünü iki ödül rolünün üstüne koy. Administrator gerekmez.
# Sunucu Ayarları > Genel Bakış: sistem mesajı kanalını seç, boost mesajlarını aç.
# Geliştirici Modu ile aşağıdaki ID'leri kopyala. Tag rolü adı istediğin gibi olabilir.
# Özel kanal erişimini ödül rolüne Discord'un kanal izinlerinden tanımla.

import asyncio
import json
import os
from pathlib import Path
from collections import defaultdict

import discord
from discord import app_commands
from discord.ext import tasks
from aiohttp import web

# -------------------- AYARLAR --------------------
SERVER_ID = 1478789913515397231         # FiveM Turkey sunucu ID
BOOST_ROLE_ID = 1498469731655749768     # 2x Booster`s rolünün ID'si
TAG_ROLE_ID = 1498470035730071592       # Tag ödül rolünün ID'si
LOG_CHANNEL_ID = 1578038058450821120    # guard-log kanalının ID'si
SERVER_TAG = "ٴٴٴ"      # Bilgi amaçlı: kontrol gerçek sunucu ID'siyle yapılır.
TOKEN = os.environ.get("DISCORD_TOKEN") or os.environ.get("TOKEN") or ""  # Render > Environment
# -------------------------------------------------

DATA_FILE = Path(os.environ.get("BOOST_DATA_PATH", str(Path(__file__).with_name("boost_kayitlari.json"))))
INTENTS = discord.Intents.default()
INTENTS.members = True
INTENTS.message_content = True

client = discord.Client(intents=INTENTS, allowed_mentions=discord.AllowedMentions.none())
tree = app_commands.CommandTree(client)
GUILD_OBJECT = discord.Object(id=SERVER_ID)
locks = defaultdict(asyncio.Lock)
ready = False
data = {"guild": SERVER_ID, "users": {}, "seen": []}

BOOST_TYPES = {
    discord.MessageType.premium_guild_subscription,
    discord.MessageType.premium_guild_tier_1,
    discord.MessageType.premium_guild_tier_2,
    discord.MessageType.premium_guild_tier_3,
}


def load_data():
    global data
    if DATA_FILE.exists():
        data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        if data.get("guild") != SERVER_ID:
            raise ValueError("Boost kayıtları farklı bir sunucuya ait. Önce yedekle.")
        if not isinstance(data.get("users"), dict) or not isinstance(data.get("seen"), list):
            raise ValueError("Boost kayıt dosyası bozuk.")


def save_data():
    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    temp = DATA_FILE.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(DATA_FILE)


def boost_period(member):
    return member.premium_since.isoformat() if member.premium_since else None


def has_tag(member):
    primary = member.primary_guild
    return bool(primary and primary.id == SERVER_ID and primary.identity_enabled is True)


def boost_amount(content):
    value = (content or "").strip()
    return int(value) if value.isascii() and value.isdigit() and len(value) <= 3 and 1 <= int(value) <= 100 else 1


def record_for(member):
    key = str(member.id)
    record = data["users"].get(key)
    period = boost_period(member)
    if record is None or record["period"] != period:
        record = data["users"][key] = {"period": period, "count": 0}
    return record


def boost_decision(record, period):
    if period is None:
        return False
    if record is None:
        return None  # Önceden boost basan üyenin sayısı bilinmiyor.
    return record["period"] == period and record["count"] >= 2


def safe_role(guild, role_id):
    role = guild.get_role(role_id)
    if role is None or role.is_default() or role.managed or not role.is_assignable():
        raise ValueError(f"Rol {role_id} bulunamadı veya botun rolünün altında değil.")
    permissions = role.permissions
    if any(getattr(permissions, permission) for permission in (
        "administrator", "manage_roles", "manage_guild", "manage_channels",
        "ban_members", "kick_members", "moderate_members", "manage_webhooks"
    )):
        raise ValueError(f"{role.name} ödül rolüne yönetim yetkisi verilmemeli.")
    return role


async def log(title, description, color=0x5865F2):
    print(title, description)
    guild = client.get_guild(SERVER_ID)
    channel = guild.get_channel(LOG_CHANNEL_ID) if guild else None
    if not isinstance(channel, discord.TextChannel):
        print("Log kanalı bulunamadı.")
        return
    embed = discord.Embed(title=title, description=description, color=color,
                          timestamp=discord.utils.utcnow())
    embed.set_footer(text="FiveM Turkey Guard")
    try:
        await channel.send(embed=embed)
    except discord.HTTPException as error:
        print("Log gönderilemedi:", error)


async def set_role(member, role_id, desired, reason):
    if desired is None:
        return
    if any(role.id == role_id for role in member.roles) == desired:
        return
    role = safe_role(member.guild, role_id)
    me = member.guild.me
    if member.id == member.guild.owner_id or member.top_role >= me.top_role:
        raise ValueError("Botun rol hiyerarşisi bu üyeyi yönetmeye izin vermiyor.")
    if desired:
        await member.add_roles(role, reason=reason)
    else:
        await member.remove_roles(role, reason=reason)
    await log(
        "✅ Rol verildi" if desired else "❌ Rol alındı",
        f"Üye: {member.mention}\nRol: {role.mention}\nSebep: {reason}",
        0x57F287 if desired else 0xED4245,
    )


async def sync_member(member):
    # Bu fonksiyon yalnızca ilgili üyenin kilidi tutulurken çağrılır.
    if member.bot or member.guild.id != SERVER_ID:
        return
    key = str(member.id)
    period = boost_period(member)
    record = data["users"].get(key)
    if record is not None and record["period"] != period:
        del data["users"][key]
        record = record_for(member) if period else None
        save_data()
    for role_id, desired, reason in (
        (TAG_ROLE_ID, has_tag(member), "Sunucu tagı"),
        (BOOST_ROLE_ID, boost_decision(record, period), "2x Boost sayacı")
    ):
        try:
            await set_role(member, role_id, desired, reason)
        except (discord.HTTPException, ValueError) as error:
            print(f"Rol hatası ({member.id}):", error)


async def refresh_and_sync(guild, user_id):
    async with locks[user_id]:
        try:
            member = await guild.fetch_member(user_id)
            await sync_member(member)
        except discord.NotFound:
            return
        except discord.HTTPException as error:
            print("Üye kontrolü başarısız:", error)


@tasks.loop(minutes=15)
async def member_scan():
    guild = client.get_guild(SERVER_ID)
    if not ready or guild is None:
        return
    try:
        async for member in guild.fetch_members(limit=None):
            async with locks[member.id]:
                await sync_member(member)
        print("Üye taraması tamamlandı.")
    except discord.HTTPException as error:
        print("Üye taraması hatası:", error)


@client.event
async def on_ready():
    global ready
    guild = client.get_guild(SERVER_ID)
    if guild is None:
        print("Sunucu bulunamadı. SUNUCU ID ve bot davetini kontrol et.")
        return
    try:
        for role_id in (BOOST_ROLE_ID, TAG_ROLE_ID):
            safe_role(guild, role_id)
        if not isinstance(guild.get_channel(LOG_CHANNEL_ID), discord.TextChannel):
            raise ValueError("LOG_CHANNEL_ID geçersiz.")
        if not guild.me.guild_permissions.manage_roles:
            raise ValueError("Botun Rolleri Yönet izni eksik.")
    except ValueError as error:
        print("Kurulum hatası:", error)
        return
    if not guild.system_channel or not guild.system_channel_flags.premium_subscriptions:
        print("UYARI: Sistem boost mesajlarını etkinleştir!")
    if not ready:
        try:
            await tree.sync(guild=GUILD_OBJECT)
        except discord.HTTPException as error:
            print("Slash komutları eşitlenemedi:", error)
            return
        ready = True
        await client.change_presence(activity=discord.Activity(
            type=discord.ActivityType.watching, name="FiveM Turkey"))
        await log("🟢 FiveM Turkey Guard aktif",
                  "Tag ve boost ödül rolleri kontrol ediliyor. Boost sayacı bildirim tabanlıdır.")
        if not member_scan.is_running():
            member_scan.start()
    print(f"{client.user} aktif!")


@client.event
async def on_member_join(member):
    if ready and member.guild.id == SERVER_ID and not member.bot:
        await refresh_and_sync(member.guild, member.id)


@client.event
async def on_member_update(before, after):
    if ready and after.guild.id == SERVER_ID and not after.bot:
        if before.roles != after.roles or before.premium_since != after.premium_since:
            await refresh_and_sync(after.guild, after.id)


@client.event
async def on_user_update(before, after):
    guild = client.get_guild(SERVER_ID)
    if ready and guild and not after.bot and guild.get_member(after.id):
        await refresh_and_sync(guild, after.id)


@client.event
async def on_member_remove(member):
    if ready and member.guild.id == SERVER_ID:
        async with locks[member.id]:
            if data["users"].pop(str(member.id), None) is not None:
                save_data()


@client.event
async def on_message(message):
    guild = message.guild
    if (not ready or guild is None or guild.id != SERVER_ID
            or message.type not in BOOST_TYPES or message.author.bot
            or guild.system_channel is None or message.channel.id != guild.system_channel.id):
        return
    async with locks[message.author.id]:
        message_id = str(message.id)
        if message_id in data["seen"]:
            return
        try:
            member = await guild.fetch_member(message.author.id)
            if not member.premium_since:
                await asyncio.sleep(2)
                member = await guild.fetch_member(message.author.id)
        except discord.HTTPException as error:
            print("Boost üyesi doğrulanamadı:", error)
            return
        if not member.premium_since:
            await log("⚠️ Boost kontrolü", f"{member.mention}: Aktif boost doğrulanamadı.", 0xFEE75C)
            return
        amount = boost_amount(message.content)
        record = record_for(member)
        record["count"] += amount
        data["seen"].append(message_id)
        data["seen"] = data["seen"][-10000:]
        save_data()
        await log("🚀 Boost bildirimi",
                  f"Üye: {member.mention}\nYeni bildirim: {amount}\nKayıtlı sayaç: {record['count']}")
        await sync_member(member)


@client.event
async def on_guild_update(before, after):
    if ready and after.id == SERVER_ID:
        previous = before.premium_subscription_count
        current = after.premium_subscription_count
        if previous is not None and current is not None and current < previous:
            await log("⚠️ Boost sayısı düştü",
                      f"{previous} → {current}. Hangi üyenin kaç boost çektiği kesin bilinmiyor. Gerekirse /boost-ayarla kullan.",
                      0xFEE75C)


def can_manage(interaction):
    return bool(ready and interaction.guild_id == SERVER_ID
                and interaction.permissions.manage_roles and interaction.permissions.manage_guild)


@tree.command(name="boost-durum", description="Üyenin kayıtlı boost sayacını gösterir.", guild=GUILD_OBJECT)
@app_commands.default_permissions(manage_roles=True, manage_guild=True)
async def boost_durum(interaction: discord.Interaction, uye: discord.Member):
    if not can_manage(interaction):
        await interaction.response.send_message("Yetkin yok veya bot hazır değil.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    async with locks[uye.id]:
        member = await interaction.guild.fetch_member(uye.id)
        record = data["users"].get(str(member.id))
        period = boost_period(member)
        count = record["count"] if period and record and record["period"] == period else "Bilinmiyor / 0"
        await interaction.followup.send(
            f"Aktif booster: {'Evet' if period else 'Hayır'}\nKayıtlı sayaç: {count}\nKesin aktif boost sayısı garanti değildir.",
            ephemeral=True)


@tree.command(name="boost-ayarla", description="Yetkilinin doğruladığı boost sayısını kaydeder.", guild=GUILD_OBJECT)
@app_commands.default_permissions(manage_roles=True, manage_guild=True)
async def boost_ayarla(interaction: discord.Interaction, uye: discord.Member, adet: app_commands.Range[int, 0, 100]):
    if not can_manage(interaction):
        await interaction.response.send_message("Yetkin yok veya bot hazır değil.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild
    async with locks[uye.id]:
        member = await guild.fetch_member(uye.id)
        actor = await guild.fetch_member(interaction.user.id)
        if actor.id != guild.owner_id and (
            actor.top_role <= member.top_role or any(
                actor.top_role <= guild.get_role(role_id) for role_id in (BOOST_ROLE_ID, TAG_ROLE_ID)
            )
        ):
            await interaction.followup.send("Rol hiyerarşin bu işleme izin vermiyor.", ephemeral=True)
            return
        if member.bot or (adet > 0 and not member.premium_since):
            await interaction.followup.send("Üyenin aktif booster olması gerekli.", ephemeral=True)
            return
        if member.premium_since:
            record_for(member)["count"] = adet
        else:
            data["users"].pop(str(member.id), None)
        save_data()
        await sync_member(member)
        await log("🛠️ Boost sayacı düzeltildi",
                  f"Üye: {member.mention}\nYeni sayaç: {adet}\nYetkili: {actor.mention}")
        await interaction.followup.send(f"Sayaç {adet} olarak güncellendi. Rol kontrol edildi.", ephemeral=True)


@tree.error
async def command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    print("Komut hatası:", error)
    if interaction.response.is_done():
        await interaction.followup.send("İşlem başarısız. Konsolu kontrol et.", ephemeral=True)
    else:
        await interaction.response.send_message("İşlem başarısız. Konsolu kontrol et.", ephemeral=True)


async def health(request):
    online = ready and client.is_ready()
    return web.Response(text="FiveM Turkey Guard: " + ("ONLINE" if online else "CONNECTING"),
                        status=200 if online else 503)


async def main(token):
    # Render Web Service, PORT ortam değişkeninde bir HTTP sunucusu bekler.
    app = web.Application()
    app.router.add_get("/", health)
    app.router.add_get("/health", health)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", int(os.environ.get("PORT", "10000")))
    await site.start()
    try:
        async with client:
            await client.start(token)
    finally:
        if member_scan.is_running():
            member_scan.cancel()
        await runner.cleanup()


if __name__ == "__main__":
    if not all(isinstance(i, int) and i > 0 for i in (SERVER_ID, BOOST_ROLE_ID, TAG_ROLE_ID, LOG_CHANNEL_ID)):
        raise SystemExit("Dosyanın başındaki 4 Discord ID'sini doldur.")
    if BOOST_ROLE_ID == TAG_ROLE_ID:
        raise SystemExit("Boost ve tag rolleri farklı olmalı.")
    load_data()
    token = TOKEN.strip()
    if len(token) >= 2 and token[0] == token[-1] and token[0] in ('"', "'"):
        token = token[1:-1].strip()
    if token.lower().startswith("bot "):
        token = token[4:].strip()
    if not token:
        raise SystemExit("HATA: Render Environment içinde DISCORD_TOKEN veya TOKEN yok ya da boş.")
    if any(ord(c) < 33 or ord(c) > 126 for c in token):
        raise SystemExit("HATA: Token içinde boşluk veya görünmez karakter var. Value alanına Copy ile alınan tokenı yapıştır.")
    print("Token ortam değişkeninden alındı. Discord bağlantısı deneniyor.", flush=True)
    try:
        asyncio.run(main(token))
    except discord.LoginFailure:
        raise SystemExit("HATA: Discord tokenı reddetti. Render Value alanındaki tokenı kontrol et.") from None
    except discord.PrivilegedIntentsRequired:
        raise SystemExit("HATA: Developer Portal > Bot > Server Members Intent ve Message Content Intent açık olmalı.") from None

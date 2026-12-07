import asyncio
import json
import os
import random
import re
from datetime import datetime

from telethon import TelegramClient, functions, events
from telethon.tl.functions.channels import JoinChannelRequest
from telethon.tl.functions.messages import ImportChatInviteRequest, SendReactionRequest
from telethon.tl.types import ReactionEmoji, Channel, Chat
from telethon.errors import (
    SessionPasswordNeededError,
    FloodWaitError,
    UserAlreadyParticipantError,
    ChannelPrivateError,
    InviteHashExpiredError,
)

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.progress import Progress, SpinnerColumn, TextColumn, BarColumn, TimeElapsedColumn
from rich.live import Live
from rich.text import Text
from rich import box
from rich.prompt import Prompt, IntPrompt, Confirm
from rich.align import Align

# =========================
# STORAGE
# =========================
BASE_DIR = os.path.expanduser("~/AUTO_REACTION")
SESSION_DIR = os.path.join(BASE_DIR, "TG_SESSIONS")
DB_FILE = os.path.join(BASE_DIR, "accounts.json")

os.makedirs(SESSION_DIR, exist_ok=True)

console = Console()

# =========================
# GLOBALS
# =========================
clients = []          # list of (account_dict, TelegramClient)
accounts = []
REACTIONS = ["👍", "❤️", "🔥", "😂", "😮", "🎉", "💯"]

# =========================
# DB HELPERS
# =========================
def load_db():
    if os.path.exists(DB_FILE):
        try:
            with open(DB_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            console.print(f"[red]DB load error:[/red] {e}")
    return []

def save_db(data):
    try:
        with open(DB_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
    except Exception as e:
        console.print(f"[red]DB save error:[/red] {e}")

# =========================
# LINK PARSER (Public / Private / Group)
# =========================
def parse_link(link: str):
    """
    Returns:
        ("public", username)         → https://t.me/username/123
        ("private", invite_hash)     → https://t.me/+HASH or https://t.me/joinchat/HASH
        ("internal", channel_id)     → https://t.me/c/1234567890/123
    """
    link = link.strip().split("?")[0]
    link = link.replace("https://t.me/", "").replace("http://t.me/", "").strip("/")
    parts = link.split("/")

    # Private invite: t.me/+HASH or t.me/joinchat/HASH
    if parts[0].startswith("+") or parts[0] == "joinchat":
        return ("private", parts[0].lstrip("+") if parts[0] != "joinchat" else parts[1])

    # Internal: t.me/c/1234567890/42
    if parts[0] == "c" and len(parts) >= 3:
        return ("internal", int(f"-100{parts[1]}"))

    # Public: t.me/username/42
    if len(parts) >= 2:
        return ("public", parts[0])

    raise ValueError(f"Invalid link: {link}")

# =========================
# OTP READER (Official Telegram Notifications)
# =========================
async def read_otp_from_telegram(client, timeout=90):
    """
    Listens for messages from Telegram official account (777000) and extracts OTP.
    Returns the code string or None.
    """
    otp_future = asyncio.get_event_loop().create_future()

    @client.on(events.NewMessage(from_users=777000))
    async def handler(event):
        text = event.raw_text or ""
        # Extract 5-6 digit code
        match = re.search(r"\b(\d{5,6})\b", text)
        if match and not otp_future.done():
            otp_future.set_result(match.group(1))

    try:
        with console.status("[bold cyan]Waiting for OTP from Telegram...[/bold cyan]", spinner="dots"):
            code = await asyncio.wait_for(otp_future, timeout=timeout)
        client.remove_event_handler(handler)
        return code
    except asyncio.TimeoutError:
        client.remove_event_handler(handler)
        return None

# =========================
# LOGIN (with auto OTP)
# =========================
async def login_account(index, acc):
    session_path = os.path.join(SESSION_DIR, acc["session"])
    client = TelegramClient(session_path, acc["api_id"], acc["api_hash"])

    await client.connect()
    masked = acc["phone"][-4:]

    console.print(Panel(
        f"[bold white]Account [cyan]{index}[/cyan][/bold white]\n"
        f"[dim]Phone:[/dim] ****{masked}",
        box=box.ROUNDED,
        style="blue"
    ))

    try:
        if not await client.is_user_authorized():
            console.print("[yellow]First login → OTP required[/yellow]")
            await client.send_code_request(acc["phone"])

            # Try to auto-read OTP; fallback to manual input
            code = await read_otp_from_telegram(client, timeout=60)

            if code is None:
                console.print("[yellow]Auto OTP failed, enter manually[/yellow]")
                code = Prompt.ask(f"OTP for ****{masked}")

            try:
                await client.sign_in(acc["phone"], code)
            except SessionPasswordNeededError:
                pwd = Prompt.ask(f"2FA Password for ****{masked}", password=True)
                await client.sign_in(password=pwd)

            console.print("[green]✓ Login success → session saved[/green]")
        else:
            console.print("[green]✓ Session found → auto login[/green]")

    except Exception as e:
        console.print(f"[red]Login error:[/red] {e}")
        await client.disconnect()
        raise
    return client

# =========================
# LOAD ALL ACCOUNTS
# =========================
async def load_all():
    global accounts
    accounts = load_db()

    if not accounts:
        console.print("[yellow]No accounts found.[/yellow]")
        return

    console.print(f"\n[bold]Loading {len(accounts)} account(s)...[/bold]\n")

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TimeElapsedColumn(),
        console=console,
    ) as progress:
        task = progress.add_task("[cyan]Connecting accounts...", total=len(accounts))

        for i, acc in enumerate(accounts, 1):
            if not acc.get("active", True):
                progress.advance(task)
                continue
            try:
                client = await login_account(i, acc)
                clients.append((acc, client))
            except Exception:
                pass
            progress.advance(task)

# =========================
# ADD ACCOUNT
# =========================
async def add_account():
    console.print(Panel("[bold]Add New Account[/bold]", style="magenta"))

    existing = {a["session"] for a in accounts}
    n = 1
    while f"acc{n}" in existing:
        n += 1

    acc = {
        "session": f"acc{n}",
        "api_id": IntPrompt.ask("API ID"),
        "api_hash": Prompt.ask("API HASH"),
        "phone": Prompt.ask("Phone (with country code)"),
        "active": True,
        "added_at": datetime.now().isoformat(),
    }

    try:
        client = await login_account(len(accounts) + 1, acc)
    except Exception:
        console.print("[red]Account not saved (login failed).[/red]")
        return

    accounts.append(acc)
    save_db(accounts)
    clients.append((acc, client))
    console.print("[green]✓ Account added successfully.[/green]")

# =========================
# SHOW ACCOUNTS
# =========================
def show_accounts():
    if not accounts:
        console.print("[yellow]No accounts found.[/yellow]")
        return

    table = Table(title="📋 Accounts", box=box.ROUNDED, title_style="bold cyan")
    table.add_column("#", style="dim", width=4)
    table.add_column("Status", style="bold")
    table.add_column("Phone", style="cyan")
    table.add_column("Session", style="magenta")

    for i, acc in enumerate(accounts, 1):
        status = "[green]ACTIVE[/green]" if acc.get("active", True) else "[red]INACTIVE[/red]"
        table.add_row(str(i), status, acc["phone"], acc["session"])

    console.print(table)

# =========================
# TOGGLE ACCOUNT
# =========================
def toggle_account(enable: bool):
    show_accounts()
    idx = IntPrompt.ask("Select account number") - 1

    if 0 <= idx < len(accounts):
        accounts[idx]["active"] = enable
        save_db(accounts)
        console.print(f"[green]✓ Account {'enabled' if enable else 'disabled'}.[/green]")

# =========================
# JOIN CHANNEL / GROUP (Public + Private)
# =========================
async def ensure_joined(client, kind, target):
    """
    Ensures the client is joined to the channel/group.
    Returns the resolved entity (or None on failure).
    """
    try:
        if kind == "private":
            # Invite hash → import
            try:
                await client(ImportChatInviteRequest(target))
                console.print(f"  [green]✓ Joined private channel[/green]")
            except UserAlreadyParticipantError:
                console.print(f"  [dim]Already a participant[/dim]")
            # After joining, resolve entity from dialogs
            async for dialog in client.iter_dialogs():
                if hasattr(dialog.entity, 'invite_link') or getattr(dialog.entity, 'username', None) is None:
                    # Try to find by matching; fallback: use the last joined channel
                    pass
            # Best effort: fetch entity by invite hash isn't directly possible;
            # return None and let reaction handle it.
            return None

        elif kind == "internal":
            entity = await client.get_entity(target)
            # Check if already a participant
            try:
                await client(JoinChannelRequest(entity))
                console.print(f"  [green]✓ Joined channel[/green]")
            except UserAlreadyParticipantError:
                console.print(f"  [dim]Already a participant[/dim]")
            return entity

        elif kind == "public":
            entity = await client.get_entity(target)
            try:
                await client(JoinChannelRequest(entity))
                console.print(f"  [green]✓ Joined public channel[/green]")
            except UserAlreadyParticipantError:
                console.print(f"  [dim]Already a participant[/dim]")
            return entity

    except ChannelPrivateError:
        console.print(f"  [red]✗ Channel is private and account is not a member[/red]")
    except InviteHashExpiredError:
        console.print(f"  [red]✗ Invite link expired[/red]")
    except Exception as e:
        console.print(f"  [red]✗ Join error:[/red] {type(e).__name__}")
    return None

# =========================
# SEND REACTION
# =========================
async def send_reaction(client, peer, msg_id, entity=None):
    emoji = random.choice(REACTIONS)
    target = entity if entity else peer

    try:
        await client(SendReactionRequest(
            peer=target,
            msg_id=msg_id,
            reaction=[ReactionEmoji(emoticon=emoji)]
        ))
        console.print(f"  [green]✓ Reaction sent:[/green] {emoji}")
        return True
    except FloodWaitError as e:
        console.print(f"  [yellow]⏳ FloodWait {e.seconds}s[/yellow]")
        await asyncio.sleep(e.seconds + 5)
    except Exception as e:
        console.print(f"  [red]✗ Reaction error:[/red] {type(e).__name__}")
    return False

# =========================
# REACT ALL ACCOUNTS
# =========================
async def react_all(link):
    try:
        kind, target = parse_link(link)
    except Exception as e:
        console.print(f"[red]Bad link:[/red] {e}")
        return

    if not clients:
        console.print("[yellow]No active accounts loaded.[/yellow]")
        return

    console.print(Panel(
        f"[bold]Target:[/bold] {kind.upper()} → [cyan]{target}[/cyan]\n"
        f"[bold]Accounts:[/bold] {len(clients)}",
        style="cyan",
        box=box.ROUNDED
    ))

    # Extract msg_id if link had one
    msg_id = None
    parts = link.strip().split("?")[0].rstrip("/").split("/")
    if parts[-1].isdigit():
        msg_id = int(parts[-1])

    if msg_id is None:
        console.print("[red]Link must include a message ID (e.g. .../123)[/red]")
        return

    # Shuffle for anti-pattern
    shuffled = list(clients)
    random.shuffle(shuffled)

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TimeElapsedColumn(),
        console=console,
    ) as progress:
        task = progress.add_task("[cyan]Reacting...", total=len(shuffled))

        for i, (acc, client) in enumerate(shuffled, 1):
            masked = acc["phone"][-4:]
            progress.update(task, description=f"[cyan]Account {i}/{len(shuffled)} (****{masked})")

            try:
                if not client.is_connected():
                    await client.connect()

                if not await client.is_user_authorized():
                    console.print(f"  [red]✗ Not authorized, skip[/red]")
                    progress.advance(task)
                    continue

                # Ensure joined & get entity
                entity = await ensure_joined(client, kind, target)

                # Send reaction
                await send_reaction(client, target, msg_id, entity)

                # 5-second delay between accounts
                await asyncio.sleep(5)

            except Exception as e:
                console.print(f"  [red]Skip:[/red] {type(e).__name__}")

            progress.advance(task)

    console.print("[bold green]✓ Done.[/bold green]")

# =========================
# BANNER
# =========================
def show_banner():
    banner = """
    ╔══════════════════════════════════════════╗
    ║   🤖  AUTO REACTION TOOL  v2.0          ║
    ║   Multi-Account • Auto-Join • OTP       ║
    ╚══════════════════════════════════════════╝
    """
    console.print(Align.center(Text(banner, style="bold cyan")))

# =========================
# MAIN MENU
# =========================
async def main():
    show_banner()
    await load_all()

    while True:
        console.print("\n")
        menu = Table(box=box.SIMPLE, show_header=False, padding=(0, 2))
        menu.add_column("Key", style="bold cyan", width=4)
        menu.add_column("Action", style="white")

        menu.add_row("1", "➕  Add Account")
        menu.add_row("2", "📋  Show Accounts")
        menu.add_row("3", "🔴  Disable Account")
        menu.add_row("4", "🟢  Enable Account")
        menu.add_row("5", "⚡  Send Reactions")
        menu.add_row("6", "🚪  Exit")

        console.print(Panel(menu, title="[bold magenta]MENU[/bold magenta]", box=box.ROUNDED))

        choice = Prompt.ask("Choose", choices=["1","2","3","4","5","6"], default="5")

        if choice == "1":
            await add_account()
        elif choice == "2":
            show_accounts()
        elif choice == "3":
            toggle_account(False)
        elif choice == "4":
            toggle_account(True)
        elif choice == "5":
            link = Prompt.ask("Post link (with message ID)")
            await react_all(link)
        elif choice == "6":
            break

    # Cleanup
    for _, c in clients:
        try:
            await c.disconnect()
        except Exception:
            pass
    console.print("[dim]Bye 👋[/dim]")

# =========================
# RUN
# =========================
if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        console.print("\n[yellow]Interrupted by user.[/yellow]")

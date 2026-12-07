import asyncio
import json
import os
import random
import re
from datetime import datetime

from telethon import TelegramClient, functions, events
from telethon.tl.functions.channels import JoinChannelRequest
from telethon.tl.functions.messages import ImportChatInviteRequest, SendReactionRequest
from telethon.tl.types import ReactionEmoji
from telethon.errors import (
    SessionPasswordNeededError, FloodWaitError, UserAlreadyParticipantError,
    ChannelPrivateError, InviteHashExpiredError
)

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.progress import Progress, SpinnerColumn, TextColumn, BarColumn, TimeElapsedColumn
from rich.text import Text
from rich import box
from rich.prompt import Prompt, IntPrompt
from rich.align import Align

# =========================
# STORAGE & GLOBALS
# =========================
BASE_DIR = os.path.expanduser("~/AUTO_REACTION")
SESSION_DIR = os.path.join(BASE_DIR, "TG_SESSIONS")
DB_FILE = os.path.join(BASE_DIR, "accounts.json")

os.makedirs(SESSION_DIR, exist_ok=True)

console = Console()
clients = []          # list of (account_dict, TelegramClient, me_info)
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
# OTP & NOTIFICATION LISTENER
# =========================
async def telegram_notification_handler(event, acc, client, future=None):
    """
    Listens to official Telegram service messages (ID: 777000).
    Extracts OTP if present and shows full account details.
    """
    text = event.raw_text or ""
    
    # Get account details
    me = await client.get_me()
    name = f"{me.first_name} {me.last_name or ''}".strip() if me else "Unknown"
    username = f"@{me.username}" if me and me.username else "No Username"
    phone = acc.get("phone", "Unknown")

    # Try to extract OTP (usually 5 digits)
    # Looks for patterns like "Login code: 12345" or "code: 12345"
    otp_match = re.search(r'(?i)(?:login code|code)[:\s\-]*(\d{4,6})', text)
    
    if otp_match:
        code = otp_match.group(1)
        console.print("\n")
        console.print(Panel(
            f"[bold green]🔔 NEW OTP RECEIVED![/bold green]\n\n"
            f"[bold white]Account Name:[/bold white] {name}\n"
            f"[bold white]Username    :[/bold white] {username}\n"
            f"[bold white]Phone Number:[/bold white] {phone}\n\n"
            f"👉 [bold yellow]CODE: {code}[/bold yellow]\n\n"
            f"[dim]{text[:100]}...[/dim]",
            title="[bold cyan]Telegram Service Notification[/bold cyan]",
            border_style="green",
            box=box.HEAVY
        ))
        console.print("\n")
        console.bell() # Play a sound to alert
        
        if future and not future.done():
            future.set_result(code)
            
    else:
        # If it's a "New login" alert without a code
        console.print("\n")
        console.print(Panel(
            f"[bold yellow]⚠️ ALERT NOTIFICATION[/bold yellow]\n\n"
            f"[bold white]Account Name:[/bold white] {name}\n"
            f"[bold white]Username    :[/bold white] {username}\n"
            f"[bold white]Phone Number:[/bold white] {phone}\n\n"
            f"[dim]{text}[/dim]",
            title="[bold cyan]Telegram Service Notification[/bold cyan]",
            border_style="yellow",
            box=box.ROUNDED
        ))
        console.print("\n")

def register_listener(client, acc):
    """Attaches the listener to a client."""
    client.add_event_handler(
        lambda e: telegram_notification_handler(e, acc, client),
        events.NewMessage(from_users=777000)
    )

# =========================
# LINK PARSER (Public / Private / Group)
# =========================
def parse_link(link: str):
    link = link.strip().split("?")[0]
    link = link.replace("https://t.me/", "").replace("http://t.me/", "").strip("/")
    parts = link.split("/")

    if parts[0].startswith("+") or parts[0] == "joinchat":
        return ("private", parts[0].lstrip("+") if parts[0] != "joinchat" else parts[1])

    if parts[0] == "c" and len(parts) >= 3:
        return ("internal", int(f"-100{parts[1]}"))

    if len(parts) >= 2:
        return ("public", parts[0])

    raise ValueError(f"Invalid link: {link}")

# =========================
# LOGIN
# =========================
async def login_account(index, acc, is_new=False):
    session_path = os.path.join(SESSION_DIR, acc["session"])
    client = TelegramClient(session_path, acc["api_id"], acc["api_hash"])

    await client.connect()
    masked = acc["phone"][-4:]

    console.print(Panel(
        f"[bold white]Account [cyan]{index}[/cyan][/bold white]\n"
        f"[dim]Phone:[/dim] ****{masked}",
        box=box.ROUNDED, style="blue"
    ))

    try:
        if not await client.is_user_authorized():
            console.print("[yellow]First login → OTP required[/yellow]")
            await client.send_code_request(acc["phone"])

            # Setup a future to catch the OTP automatically
            loop = asyncio.get_event_loop()
            otp_future = loop.create_future()

            # Register specific handler for login
            client.add_event_handler(
                lambda e: telegram_notification_handler(e, acc, client, otp_future),
                events.NewMessage(from_users=777000)
            )

            console.print("[cyan]Waiting for OTP from Telegram Service... (You can also type it manually)[/cyan]")
            
            try:
                # Wait up to 60 seconds for auto OTP
                code = await asyncio.wait_for(otp_future, timeout=60)
                console.print(f"[green]✓ OTP Auto-Captured: {code}[/green]")
            except asyncio.TimeoutError:
                console.print("[yellow]Auto OTP timed out.[/yellow]")
                code = Prompt.ask(f"Enter OTP manually for ****{masked}")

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

    # Get account info after login
    me = await client.get_me()
    
    # Register the background listener for this account (for future codes/alerts)
    register_listener(client, acc)
    
    return client, me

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
        SpinnerColumn(), TextColumn("[progress.description]{task.description}"),
        BarColumn(), TimeElapsedColumn(), console=console,
    ) as progress:
        task = progress.add_task("[cyan]Connecting accounts...", total=len(accounts))

        for i, acc in enumerate(accounts, 1):
            if not acc.get("active", True):
                progress.advance(task)
                continue
            try:
                client, me = await login_account(i, acc)
                clients.append((acc, client, me))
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
        client, me = await login_account(len(accounts) + 1, acc, is_new=True)
    except Exception:
        console.print("[red]Account not saved (login failed).[/red]")
        return

    accounts.append(acc)
    save_db(accounts)
    clients.append((acc, client, me))
    console.print("[green]✓ Account added successfully.[/green]")

# =========================
# SHOW ACCOUNTS
# =========================
def show_accounts():
    if not accounts:
        console.print("[yellow]No accounts found.[/yellow]")
        return

    table = Table(title="📋 Connected Accounts", box=box.ROUNDED, title_style="bold cyan")
    table.add_column("#", style="dim", width=4)
    table.add_column("Status", style="bold")
    table.add_column("Name", style="white")
    table.add_column("Username", style="yellow")
    table.add_column("Phone", style="cyan")
    table.add_column("Session", style="magenta")

    for i, acc in enumerate(accounts, 1):
        status = "[green]ACTIVE[/green]" if acc.get("active", True) else "[red]INACTIVE[/red]"
        
        # Find name/username from loaded clients
        name, username = "Not loaded", "Not loaded"
        for c_acc, _, c_me in clients:
            if c_acc["session"] == acc["session"] and c_me:
                name = f"{c_me.first_name} {c_me.last_name or ''}".strip()
                username = f"@{c_me.username}" if c_me.username else "None"
                break

        table.add_row(str(i), status, name, username, acc["phone"], acc["session"])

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
# JOIN CHANNEL / GROUP
# =========================
async def ensure_joined(client, kind, target):
    try:
        if kind == "private":
            try:
                await client(ImportChatInviteRequest(target))
                console.print(f"  [green]✓ Joined private channel[/green]")
            except UserAlreadyParticipantError:
                console.print(f"  [dim]Already a participant[/dim]")
            return None # Best effort
            
        elif kind == "internal":
            entity = await client.get_entity(target)
            try:
                await client(JoinChannelRequest(entity))
                console.print(f"  [green]✓ Joined channel[/green]")
            except UserAlreadyParticipantError:
                pass
            return entity

        elif kind == "public":
            entity = await client.get_entity(target)
            try:
                await client(JoinChannelRequest(entity))
                console.print(f"  [green]✓ Joined public channel[/green]")
            except UserAlreadyParticipantError:
                pass
            return entity

    except ChannelPrivateError:
        console.print(f"  [red]✗ Channel is private and account is not a member[/red]")
    except InviteHashExpiredError:
        console.print(f"  [red]✗ Invite link expired[/red]")
    except Exception as e:
        console.print(f"  [red]✗ Join error:[/red] {type(e).__name__}")
    return None

# =========================
# SEND REACTION (5 Sec Delay Outside)
# =========================
async def send_reaction(client, peer, msg_id, entity=None):
    emoji = random.choice(REACTIONS)
    target = entity if entity else peer

    try:
        await client(SendReactionRequest(
            peer=target, msg_id=msg_id, reaction=[ReactionEmoji(emoticon=emoji)]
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
# REACT ALL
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
        style="cyan", box=box.ROUNDED
    ))

    msg_id = None
    parts = link.strip().split("?")[0].rstrip("/").split("/")
    if parts[-1].isdigit():
        msg_id = int(parts[-1])

    if msg_id is None:
        console.print("[red]Link must include a message ID (e.g. .../123)[/red]")
        return

    shuffled = list(clients)
    random.shuffle(shuffled)

    with Progress(
        SpinnerColumn(), TextColumn("[progress.description]{task.description}"),
        BarColumn(), TimeElapsedColumn(), console=console,
    ) as progress:
        task = progress.add_task("[cyan]Reacting...", total=len(shuffled))

        for i, (acc, client, me) in enumerate(shuffled, 1):
            masked = acc["phone"][-4:]
            progress.update(task, description=f"[cyan]Account {i}/{len(shuffled)} (****{masked})")

            try:
                if not client.is_connected():
                    await client.connect()

                if not await client.is_user_authorized():
                    console.print(f"  [red]✗ Not authorized, skip[/red]")
                    progress.advance(task)
                    continue

                entity = await ensure_joined(client, kind, target)
                await send_reaction(client, target, msg_id, entity)

                # EXACT 5 SECOND DELAY
                await asyncio.sleep(5)

            except Exception as e:
                console.print(f"  [red]Skip:[/red] {type(e).__name__}")

            progress.advance(task)

    console.print("[bold green]✓ Task Completed.[/bold green]")

# =========================
# BANNER & MAIN MENU
# =========================
def show_banner():
    banner = """
    ╔══════════════════════════════════════════╗
    ║   🤖  AUTO REACTION TOOL  v3.0          ║
    ║   Multi-Account • Auto-Join • OTP Reader║
    ╚══════════════════════════════════════════╝
    """
    console.print(Align.center(Text(banner, style="bold cyan")))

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

        console.print(Panel(menu, title="[bold magenta]MAIN MENU[/bold magenta]", box=box.ROUNDED))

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

    for _, c, _ in clients:
        try:
            await c.disconnect()
        except Exception:
            pass
    console.print("[dim]Bye 👋[/dim]")

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        console.print("\n[yellow]Interrupted by user.[/yellow]")

#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail
if ! command -v sv >/dev/null || ! command -v sv-enable >/dev/null; then
    echo "First install: pkg install termux-services -y"
    exit 1
fi
project="$(cd -- "$(dirname -- "$0")" && pwd)"
service="$PREFIX/var/service/almar-futures-ai"
config="$HOME/.config/almar-futures-ai"
if [[ -e "$service/run" ]]; then
    echo "Service already installed. Use: sv status almar-futures-ai"
    exit 1
fi
# Refuse to start a second copy of the futures bot.
for proc in /proc/[0-9]*; do
    [[ "$(readlink "$proc/cwd" 2>/dev/null || true)" == "$project" ]] || continue
    if [[ -r "$proc/cmdline" ]] && tr '\0' '\n' < "$proc/cmdline" 2>/dev/null | grep -qxE '(.*/)?bot\.py'; then
        echo "Stop the existing futures bot first (PID: $(basename "$proc"))."
        exit 1
    fi
done
token="${TELEGRAM_BOT_TOKEN:-}"
chat="${TELEGRAM_CHAT_ID:-}"
if [[ ! "$token" =~ ^[0-9]+:[A-Za-z0-9_-]+$ ]]; then
    read -r -s -p "Paste Telegram bot token: " token
    echo
fi
if [[ ! "$chat" =~ ^-?[0-9]+$ ]]; then
    read -r -p "Telegram Chat ID: " chat
fi
if [[ ! "$token" =~ ^[0-9]+:[A-Za-z0-9_-]+$ || ! "$chat" =~ ^-?[0-9]+$ ]]; then
    echo "Invalid token or chat ID. Nothing installed."
    exit 1
fi
# Credentials stay in the private Termux home, never in the repository.
umask 077
mkdir -p "$config"
printf 'export TELEGRAM_BOT_TOKEN=%q\nexport TELEGRAM_CHAT_ID=%q\n' "$token" "$chat" > "$config/credentials"
chmod 600 "$config/credentials"
unset token
mkdir -p "$service"
touch "$service/down"
{
    printf '#!%s/bin/bash\n' "$PREFIX"
    printf 'export HOME=%q\nexport PATH=%q\n' "$HOME" "$PREFIX/bin"
    printf 'cd %q || exit 1\n' "$project"
    printf 'source %q || exit 1\n' "$config/credentials"
    printf 'exec %q -u bot.py >> futures.log 2>&1\n' "$PREFIX/bin/python"
} > "$service/run"
chmod 700 "$service/run"
{
    printf '#!%s/bin/sh\n' "$PREFIX"
    printf 'sleep 15\n'
} > "$service/finish"
chmod 700 "$service/finish"
echo "Service installed. Open a new Termux session and run:"
echo "termux-wake-lock; sv-enable almar-futures-ai; sv up almar-futures-ai; sv status almar-futures-ai"

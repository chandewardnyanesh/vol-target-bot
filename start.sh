#!/bin/bash
BOT_DIR="$(cd "$(dirname "$0")" && pwd)"
PYTHON="$(which python3)"
LOG_DIR="$BOT_DIR/logs"
mkdir -p "$LOG_DIR" "$BOT_DIR/data" "$BOT_DIR/models"

echo "======================================"
echo "  VolTarget Bot  |  Paper Mode"
echo "  Dashboard: http://127.0.0.1:5003"
echo "======================================"

if pgrep -f "$BOT_DIR/bot.py" > /dev/null; then
    echo "⚠️  Bot already running"
else
    cd "$BOT_DIR"
    nohup "$PYTHON" bot.py --paper >> "$LOG_DIR/voltarget.log" 2>&1 &
    echo "✅ Bot started (PID: $!)"
fi

if pgrep -f "$BOT_DIR/dashboard_server.py" > /dev/null; then
    echo "⚠️  Dashboard already running"
else
    cd "$BOT_DIR"
    nohup "$PYTHON" dashboard_server.py >> "$LOG_DIR/voltarget_dashboard.log" 2>&1 &
    echo "✅ Dashboard started (PID: $!) → http://127.0.0.1:5003"
fi

echo ""
echo "Logs: tail -f $LOG_DIR/voltarget.log"

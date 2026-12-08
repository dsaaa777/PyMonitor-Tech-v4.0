import os
import time
import socket
import sqlite3
import threading
import logging
import secrets
import subprocess
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from urllib.parse import urlparse

import requests
from flask import Flask, render_template, request, redirect, url_for, session, flash, abort, jsonify
from werkzeug.security import generate_password_hash, check_password_hash



BASE_DIR = os.path.dirname(os.path.abspath(__file__))

DATA_DIR = os.environ.get(
    "DATA_DIR",
    "/tmp/pymonitor-data"
)

DB_PATH = os.environ.get(
    "DB_PATH",
    os.path.join(DATA_DIR, "pymonitor.db")
)

os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)

print("[PyMonitor] DATA_DIR:", DATA_DIR, flush=True)
print("[PyMonitor] DB_PATH:", DB_PATH, flush=True)



CHECK_INTERVAL = max(30, int(os.environ.get("CHECK_INTERVAL", "60")))
REQUEST_TIMEOUT = max(3, int(os.environ.get("REQUEST_TIMEOUT", "12")))
SECRET_KEY = os.environ.get("SECRET_KEY", "change-this-secret-before-production")
ADMIN_USER = os.environ.get("ADMIN_USER", "admin")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "ChangeMe123!")
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
DEFAULT_TIMEZONE = "Asia/Shanghai"

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
log = logging.getLogger("pymonitor")

app = Flask(__name__)
app.secret_key = SECRET_KEY
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")


def db():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db():
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS monitors (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            url TEXT NOT NULL,
            monitor_type TEXT NOT NULL DEFAULT 'http',
            interval_seconds INTEGER NOT NULL DEFAULT 60,
            timeout_seconds INTEGER NOT NULL DEFAULT 12,
            timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai',
            enabled INTEGER NOT NULL DEFAULT 1,
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS checks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            monitor_id INTEGER NOT NULL,
            checked_at INTEGER NOT NULL,
            status TEXT NOT NULL,
            response_time REAL,
            status_code INTEGER,
            message TEXT,
            FOREIGN KEY(monitor_id) REFERENCES monitors(id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_checks_monitor_time ON checks(monitor_id, checked_at DESC);
        CREATE TABLE IF NOT EXISTS incidents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            monitor_id INTEGER NOT NULL,
            started_at INTEGER NOT NULL,
            ended_at INTEGER,
            status TEXT NOT NULL DEFAULT 'open',
            reason TEXT,
            FOREIGN KEY(monitor_id) REFERENCES monitors(id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_incidents_monitor_time ON incidents(monitor_id, started_at DESC);
        """)
        count = con.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        if count == 0:
            con.execute(
                "INSERT INTO users(username,password_hash,created_at) VALUES(?,?,?)",
                (ADMIN_USER, generate_password_hash(ADMIN_PASSWORD), int(time.time()))
            )
        # Add missing timezone column when upgrading an early 4.0 database.
        cols = {r["name"] for r in con.execute("PRAGMA table_info(monitors)")}
        if "timezone" not in cols:
            con.execute("ALTER TABLE monitors ADD COLUMN timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai'")


def utc_now():
    return int(time.time())


def valid_timezone(name):
    try:
        ZoneInfo(name)
        return True
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        return False


def format_time(timestamp, tz_name=DEFAULT_TIMEZONE):
    if not timestamp:
        return "—"
    try:
        zone = ZoneInfo(tz_name if valid_timezone(tz_name) else DEFAULT_TIMEZONE)
        return datetime.fromtimestamp(int(timestamp), timezone.utc).astimezone(zone).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return "—"


def notify_telegram(text):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
            json={"chat_id": TELEGRAM_CHAT_ID, "text": text, "disable_web_page_preview": True},
            timeout=10
        ).raise_for_status()
    except Exception as exc:
        log.warning("Telegram notification failed: %s", exc)


def check_http(target, timeout):
    start = time.perf_counter()
    try:
        response = requests.get(target, timeout=timeout, allow_redirects=True,
                                headers={"User-Agent": "PyMonitor-Tech/4.0"})
        elapsed = (time.perf_counter() - start) * 1000
        ok = 200 <= response.status_code < 400
        return ("up" if ok else "down", round(elapsed, 2), response.status_code,
                f"HTTP {response.status_code}" if ok else f"HTTP {response.status_code}")
    except requests.RequestException as exc:
        elapsed = (time.perf_counter() - start) * 1000
        return "down", round(elapsed, 2), None, str(exc)[:500]


def check_tcp(target, timeout):
    parsed = urlparse(target if "://" in target else f"tcp://{target}")
    host = parsed.hostname
    port = parsed.port
    if not host or not port:
        return "down", None, None, "TCP 地址格式应为 hostname:port"
    start = time.perf_counter()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            elapsed = (time.perf_counter() - start) * 1000
        return "up", round(elapsed, 2), None, "TCP connection successful"
    except OSError as exc:
        return "down", round((time.perf_counter() - start) * 1000, 2), None, str(exc)[:500]


def check_ping(target, timeout):
    host = urlparse(target).hostname if "://" in target else target.strip()
    if not host:
        return "down", None, None, "Ping 地址无效"
    start = time.perf_counter()
    try:
        result = subprocess.run(["ping", "-c", "1", "-W", str(max(1, int(timeout))), host],
                                capture_output=True, text=True, timeout=timeout + 2)
        elapsed = (time.perf_counter() - start) * 1000
        if result.returncode == 0:
            return "up", round(elapsed, 2), None, "Ping successful"
        return "down", round(elapsed, 2), None, (result.stderr or result.stdout or "Ping failed")[:500]
    except FileNotFoundError:
        return "down", None, None, "系统未安装 ping 命令"
    except Exception as exc:
        return "down", round((time.perf_counter() - start) * 1000, 2), None, str(exc)[:500]


def perform_check(monitor):
    kind = monitor["monitor_type"]
    timeout = int(monitor["timeout_seconds"])
    if kind == "tcp":
        return check_tcp(monitor["url"], timeout)
    if kind == "ping":
        return check_ping(monitor["url"], timeout)
    return check_http(monitor["url"], timeout)


def record_check(monitor, result):
    status, latency, code, message = result
    now = utc_now()
    event_to_send = None
    with db() as con:
        con.execute(
            "INSERT INTO checks(monitor_id,checked_at,status,response_time,status_code,message) VALUES(?,?,?,?,?,?)",
            (monitor["id"], now, status, latency, code, message)
        )
        open_incident = con.execute(
            "SELECT * FROM incidents WHERE monitor_id=? AND status='open' ORDER BY id DESC LIMIT 1",
            (monitor["id"],)
        ).fetchone()
        if status == "down" and not open_incident:
            con.execute(
                "INSERT INTO incidents(monitor_id,started_at,status,reason) VALUES(?,?,?,?)",
                (monitor["id"], now, "open", message)
            )
            event_to_send = ("down", now, message)
        elif status == "up" and open_incident:
            con.execute("UPDATE incidents SET ended_at=?, status='resolved' WHERE id=?", (now, open_incident["id"]))
            event_to_send = ("up", now, "服务已恢复")
    if event_to_send:
        state, ts, detail = event_to_send
        zone = monitor["timezone"] or DEFAULT_TIMEZONE
        local_time = format_time(ts, zone)
        label = "故障发生" if state == "down" else "服务恢复"
        notify_telegram(f"PyMonitor Tech 4.0｜{label}\n项目：{monitor['name']}\n地址：{monitor['url']}\n时间：{local_time} ({zone})\n详情：{detail}")


def checker_loop():
    log.info("Monitoring scheduler started; per-monitor intervals enabled")
    while True:
        try:
            with db() as con:
                monitors = con.execute("""
                    SELECT m.*,
                      (SELECT MAX(c.checked_at) FROM checks c WHERE c.monitor_id=m.id) AS last_checked
                    FROM monitors m WHERE m.enabled=1 ORDER BY m.id
                """).fetchall()
            now = utc_now()
            for monitor in monitors:
                interval = max(30, int(monitor["interval_seconds"] or CHECK_INTERVAL))
                if monitor["last_checked"] and now - int(monitor["last_checked"]) < interval:
                    continue
                try:
                    record_check(monitor, perform_check(monitor))
                except Exception:
                    log.exception("Monitor check failed: id=%s", monitor["id"])
        except Exception:
            log.exception("Scheduler cycle failed")
        # Poll frequently; actual cadence is controlled independently per monitor.
        time.sleep(5)


_scheduler_started = False
_scheduler_lock = threading.Lock()


def start_scheduler():
    global _scheduler_started
    if os.environ.get("RUN_SCHEDULER", "1").lower() not in ("1", "true", "yes"):
        return
    with _scheduler_lock:
        if not _scheduler_started:
            thread = threading.Thread(target=checker_loop, daemon=True, name="pymonitor-scheduler")
            thread.start()
            _scheduler_started = True


def login_required(fn):
    from functools import wraps
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("user_id"):
            return redirect(url_for("login", next=request.path))
        return fn(*args, **kwargs)
    return wrapper


@app.context_processor
def inject_globals():
    return {"app_version": "4.0.0-alpha1", "format_time": format_time}


@app.route("/health")
def health():
    return jsonify({"status": "ok", "version": "4.0.0-alpha1"})


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        with db() as con:
            user = con.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        if user and check_password_hash(user["password_hash"], password):
            session.clear()
            session["user_id"] = user["id"]
            session["username"] = user["username"]
            return redirect(request.args.get("next") or url_for("dashboard"))
        flash("账号或密码不正确", "error")
    return render_template("login.html")


@app.route("/logout", methods=["POST"])
@login_required
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
@login_required
def dashboard():
    with db() as con:
        total = con.execute("SELECT COUNT(*) FROM monitors").fetchone()[0]
        enabled = con.execute("SELECT COUNT(*) FROM monitors WHERE enabled=1").fetchone()[0]
        rows = con.execute("""
            SELECT m.*,
              (SELECT status FROM checks c WHERE c.monitor_id=m.id ORDER BY checked_at DESC,id DESC LIMIT 1) AS last_status,
              (SELECT response_time FROM checks c WHERE c.monitor_id=m.id ORDER BY checked_at DESC,id DESC LIMIT 1) AS last_latency,
              (SELECT checked_at FROM checks c WHERE c.monitor_id=m.id ORDER BY checked_at DESC,id DESC LIMIT 1) AS last_checked,
              (SELECT COUNT(*) FROM checks c WHERE c.monitor_id=m.id AND c.checked_at>=?) AS checks_24h,
              (SELECT COUNT(*) FROM checks c WHERE c.monitor_id=m.id AND c.checked_at>=? AND c.status='up') AS ups_24h
            FROM monitors m ORDER BY m.id DESC
        """, (utc_now()-86400, utc_now()-86400)).fetchall()
        incidents = con.execute("""
            SELECT i.*,m.name,m.timezone FROM incidents i JOIN monitors m ON m.id=i.monitor_id
            ORDER BY i.started_at DESC LIMIT 8
        """).fetchall()
    monitor_cards = []
    with db() as con:
        for row in rows:
            item = dict(row)
            history = con.execute(
                "SELECT status FROM checks WHERE monitor_id=? ORDER BY checked_at DESC,id DESC LIMIT 36",
                (row["id"],)
            ).fetchall()
            item["history"] = [h["status"] for h in reversed(history)]
            monitor_cards.append(item)
    online = sum(1 for r in rows if r["last_status"] == "up")
    offline = sum(1 for r in rows if r["last_status"] == "down")
    avg_latency_values = [r["last_latency"] for r in rows if r["last_status"] == "up" and r["last_latency"] is not None]
    avg_latency = round(sum(avg_latency_values)/len(avg_latency_values), 1) if avg_latency_values else None
    return render_template("dashboard.html", monitors=monitor_cards, incidents=incidents, total=total,
                           enabled=enabled, online=online, offline=offline, avg_latency=avg_latency)


@app.route("/monitors/new", methods=["GET", "POST"])
@app.route("/monitors/<int:monitor_id>/edit", methods=["GET", "POST"])
@login_required
def monitor_form(monitor_id=None):
    with db() as con:
        monitor = con.execute("SELECT * FROM monitors WHERE id=?", (monitor_id,)).fetchone() if monitor_id else None
    if monitor_id and not monitor:
        abort(404)
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        target = request.form.get("url", "").strip()
        kind = request.form.get("monitor_type", "http")
        tz = request.form.get("timezone", DEFAULT_TIMEZONE).strip()
        interval = max(30, min(3600, int(request.form.get("interval_seconds", CHECK_INTERVAL) or CHECK_INTERVAL)))
        timeout = max(3, min(60, int(request.form.get("timeout_seconds", REQUEST_TIMEOUT) or REQUEST_TIMEOUT)))
        enabled = 1 if request.form.get("enabled") == "on" else 0
        if not name or not target:
            flash("监控名称和地址不能为空", "error")
        elif kind not in ("http", "https", "tcp", "ping"):
            flash("监控类型无效", "error")
        elif not valid_timezone(tz):
            flash("时区无效，请使用 IANA 时区名称，例如 Asia/Shanghai", "error")
        elif kind in ("http", "https") and not target.startswith(("http://", "https://")):
            flash("HTTP/HTTPS 地址必须以 http:// 或 https:// 开头", "error")
        else:
            if kind == "https" and target.startswith("http://"):
                target = "https://" + target[7:]
            if kind == "http" and target.startswith("https://"):
                kind = "https"
            with db() as con:
                if monitor:
                    con.execute("""UPDATE monitors SET name=?,url=?,monitor_type=?,interval_seconds=?,
                                   timeout_seconds=?,timezone=?,enabled=? WHERE id=?""",
                                (name,target,kind,interval,timeout,tz,enabled,monitor_id))
                else:
                    con.execute("""INSERT INTO monitors(name,url,monitor_type,interval_seconds,timeout_seconds,timezone,enabled,created_at)
                                   VALUES(?,?,?,?,?,?,?,?)""",
                                (name,target,kind,interval,timeout,tz,enabled,utc_now()))
            flash("监控项目已保存", "success")
            return redirect(url_for("dashboard"))
    return render_template("monitor_form.html", monitor=monitor, default_timezone=DEFAULT_TIMEZONE)


@app.route("/monitors/<int:monitor_id>")
@login_required
def monitor_detail(monitor_id):
    period = request.args.get("period", "24h")
    ranges = {"1h":3600, "24h":86400, "7d":604800, "30d":2592000, "all":None}
    if period not in ranges:
        period = "24h"
    with db() as con:
        monitor = con.execute("SELECT * FROM monitors WHERE id=?", (monitor_id,)).fetchone()
        if not monitor:
            abort(404)
        cutoff = utc_now() - ranges[period] if ranges[period] else None
        if cutoff:
            checks = con.execute("SELECT * FROM checks WHERE monitor_id=? AND checked_at>=? ORDER BY checked_at DESC",
                                 (monitor_id, cutoff)).fetchall()
            total = con.execute("SELECT COUNT(*) FROM checks WHERE monitor_id=? AND checked_at>=?", (monitor_id,cutoff)).fetchone()[0]
        else:
            checks = con.execute("SELECT * FROM checks WHERE monitor_id=? ORDER BY checked_at DESC", (monitor_id,)).fetchall()
            total = con.execute("SELECT COUNT(*) FROM checks WHERE monitor_id=?", (monitor_id,)).fetchone()[0]
        incidents = con.execute("SELECT * FROM incidents WHERE monitor_id=? ORDER BY started_at DESC", (monitor_id,)).fetchall()
        latest = con.execute("SELECT * FROM checks WHERE monitor_id=? ORDER BY checked_at DESC LIMIT 1", (monitor_id,)).fetchone()
    page = max(1, int(request.args.get("page", "1") or 1))
    per_page = 100
    start = (page - 1) * per_page
    paged = checks[start:start+per_page]
    up_count = sum(1 for c in checks if c["status"] == "up")
    availability = round(up_count/len(checks)*100, 2) if checks else None
    return render_template("monitor_detail.html", monitor=monitor, checks=paged, incidents=incidents,
                           latest=latest, period=period, total=total, page=page,
                           pages=max(1,(total+per_page-1)//per_page), availability=availability)


@app.route("/monitors/<int:monitor_id>/delete", methods=["POST"])
@login_required
def monitor_delete(monitor_id):
    with db() as con:
        con.execute("DELETE FROM monitors WHERE id=?", (monitor_id,))
    flash("监控项目及其关联记录已删除", "success")
    return redirect(url_for("dashboard"))


@app.route("/events")
@login_required
def events():
    with db() as con:
        rows = con.execute("""SELECT i.*,m.name,m.url,m.timezone FROM incidents i
                              JOIN monitors m ON m.id=i.monitor_id ORDER BY i.started_at DESC""").fetchall()
    return render_template("events.html", incidents=rows)


@app.route("/settings", methods=["GET", "POST"])
@login_required
def settings():
    if request.method == "POST":
        new_password = request.form.get("new_password", "")
        if new_password:
            if len(new_password) < 10:
                flash("新密码至少需要 10 个字符", "error")
            else:
                with db() as con:
                    con.execute("UPDATE users SET password_hash=? WHERE id=?",
                                (generate_password_hash(new_password), session["user_id"]))
                flash("管理员密码已更新", "success")
                return redirect(url_for("settings"))
    return render_template("settings.html")


@app.route("/api/monitors/<int:monitor_id>/history")
@login_required
def api_history(monitor_id):
    period = request.args.get("period", "24h")
    seconds = {"1h":3600,"24h":86400,"7d":604800,"30d":2592000}.get(period,86400)
    with db() as con:
        rows = con.execute("""SELECT checked_at,status,response_time,status_code FROM checks
                              WHERE monitor_id=? AND checked_at>=? ORDER BY checked_at ASC""",
                           (monitor_id,utc_now()-seconds)).fetchall()
    return jsonify([dict(r) for r in rows])


init_db()
start_scheduler()

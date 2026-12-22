"""Martin Bot 대시보드 — 실행하면 브라우저에서 http://127.0.0.1:8765 이 열립니다.

data/auth.json 에 비밀번호가 설정되어 있으면(set_password.py) 로그인해야 접속할 수 있습니다.
서버에 올릴 때는 반드시 비밀번호를 설정하세요.
"""
import getpass
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import timedelta

from flask import Flask, Response, jsonify, request, send_from_directory, session, redirect
from werkzeug.security import check_password_hash

from bot import Bot
from daily_report import DailyReport
from profit_log import ProfitLog
from backtest import fetch_candles, run_backtest, run_sweep, run_optimize
from exchanges import exchange_class, ExchangeError, my_public_ip
from grid_bot import GridBot
from grid_backtest import run_grid_backtest, run_grid_sweep, run_gap_sweep, suggest_range
from grid_strategy import validate as grid_validate, apply_range_mode

VERSION = "1.9.25"
BASE = os.path.dirname(os.path.abspath(__file__))
app = Flask(__name__, static_folder=os.path.join(BASE, "static"))
bot = Bot()
grid = GridBot(bot)
bt_state = {"running": False, "progress": "", "result": None, "error": ""}
gbt_state = {"running": False, "progress": "", "result": None, "error": ""}

# ---------------- 로그인 ----------------
DATA = os.path.join(BASE, "data")
AUTH_PATH = os.path.join(DATA, "auth.json")
os.makedirs(DATA, exist_ok=True)
report = DailyReport(bot, grid, DATA)
profit = ProfitLog(bot, grid, DATA)


def _secret_key():
    p = os.path.join(DATA, "secret_key")
    if not os.path.exists(p):
        with open(p, "w") as f:
            f.write(secrets.token_hex(32))
    with open(p) as f:
        return f.read().strip()


app.secret_key = _secret_key()
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Strict",
                  SESSION_COOKIE_SECURE=bool(os.environ.get("MARTIN_SECURE_COOKIE")),
                  PERMANENT_SESSION_LIFETIME=timedelta(days=14))
fails = {}  # ip -> [실패 시각들]


def password_hash():
    if os.path.exists(AUTH_PATH):
        with open(AUTH_PATH, encoding="utf-8") as f:
            return json.load(f).get("hash")
    return None


def client_ip():
    if request.remote_addr == "127.0.0.1" and request.headers.get("X-Forwarded-For"):
        return request.headers["X-Forwarded-For"].split(",")[-1].strip()
    return request.remote_addr


@app.before_request
def require_login():
    # 다른 사이트에서 몰래 보내는 요청 차단
    if request.method == "POST" and request.headers.get("X-Martin") != "1":
        return jsonify({"ok": False, "errors": ["잘못된 요청입니다."]}), 403
    if request.path in ("/login", "/logout") or not password_hash():
        return None
    if not session.get("ok"):
        if request.path.startswith("/api/"):
            return jsonify({"ok": False, "errors": ["로그인이 필요합니다."], "login": True}), 401
        return redirect("/login")
    return None


@app.get("/login")
def login_page():
    return send_from_directory(app.static_folder, "login.html")


@app.post("/login")
def login():
    ip, now = client_ip(), time.time()
    recent = [t for t in fails.get(ip, []) if now - t < 600]
    if len(recent) >= 5:
        return jsonify({"ok": False, "error": "비밀번호를 5번 틀려 10분간 잠겼습니다."}), 429
    pw = (request.get_json(silent=True) or {}).get("password", "")
    h = password_hash()
    if h and check_password_hash(h, pw):
        fails.pop(ip, None)
        session.clear()
        session["ok"] = True
        session.permanent = True
        return jsonify({"ok": True})
    recent.append(now)
    fails[ip] = recent
    time.sleep(1)
    return jsonify({"ok": False, "error": f"비밀번호가 틀렸습니다. ({len(recent)}/5)"}), 401


@app.post("/logout")
def logout():
    session.clear()
    return jsonify({"ok": True})


@app.after_request
def no_cache(resp):
    # 업데이트 후 브라우저가 예전 화면을 보여주지 않도록
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/api/status")
def status():
    return jsonify({**bot.status(), "auth": bool(password_hash()), "version": VERSION,
                    "commit": COMMIT, "can_update": can_update()})


# ---------------- 일별 손익 ----------------
@app.get("/api/daily-profit")
def daily_profit():
    r = profit.build()
    return jsonify({"days": r["days"][-31:], "undated": r["undated"]})


@app.get("/api/daily-profit.csv")
def daily_profit_csv():
    kind = "coin" if request.args.get("kind") == "coin" else "total"
    name = f"martin-daily-{kind}-{time.strftime('%Y%m%d')}.csv"
    return Response(profit.csv_text(kind), mimetype="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


# ---------------- 대시보드에서 서버 업데이트 ----------------
# 서버(systemd로 실행)에서만 동작: deploy/update.sh 를 봇 서비스 바깥의 별도 작업으로 실행해서
# 봇이 재시작되는 동안에도 업데이트가 끝까지 진행되게 합니다. PC(START.bat)에서는 버튼이 안 보입니다.
UPDATE_SH = os.path.join(BASE, "deploy", "update.sh")
UPDATE_LOG = os.path.join(DATA, "update.log")
update_lock = threading.Lock()
update_cache = {"at": 0, "data": None}


def _git(*args, timeout=20):
    r = subprocess.run(["git", *args], cwd=BASE, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip() or f"git {args[0]} 실패")
    return r.stdout.strip()


def _commit():
    try:
        return _git("rev-parse", "--short", "HEAD", timeout=5)
    except Exception:
        return ""


COMMIT = _commit()


def can_update():
    return (sys.platform.startswith("linux") and bool(os.environ.get("INVOCATION_ID"))
            and os.path.exists(UPDATE_SH) and os.path.isdir(os.path.join(BASE, ".git"))
            and bool(shutil.which("systemd-run")) and bool(shutil.which("sudo")))


def check_update(force=False):
    """원격(GitHub)에 새 커밋이 있는지 확인. 1분 동안은 결과를 재사용."""
    if not force and update_cache["data"] and time.time() - update_cache["at"] < 60:
        return update_cache["data"]
    _git("fetch", "--quiet")
    behind = int(_git("rev-list", "--count", "--no-merges", "HEAD..@{u}") or 0)
    news = _git("log", "--no-merges", "--format=%s", "-n", "8", "HEAD..@{u}").splitlines() if behind else []
    data = {"behind": behind, "news": news, "current": COMMIT}
    update_cache.update(at=time.time(), data=data)
    return data


def update_result():
    """지난 업데이트 기록(data/update.log)을 읽어 진행 중/성공/실패를 돌려줌."""
    if not os.path.exists(UPDATE_LOG):
        return {"state": "none", "log": ""}
    with open(UPDATE_LOG, encoding="utf-8", errors="replace") as f:
        log = f.read()[-4000:]
    if "EXIT " not in log:
        state = "running"
    else:
        state = "ok" if "EXIT 0" in log and "UPDATE OK" in log else "failed"
    return {"state": state, "log": log, "commit": COMMIT, "version": VERSION}


@app.get("/api/update/check")
def update_check():
    if not can_update():
        return jsonify({"ok": False, "errors": ["서버에서만 쓸 수 있습니다."]})
    try:
        return jsonify({"ok": True, **check_update(force=request.args.get("force") == "1")})
    except Exception as e:
        return jsonify({"ok": False, "errors": [f"새 버전 확인 실패: {e}"]})


@app.get("/api/update/result")
def update_result_api():
    return jsonify(update_result())


@app.post("/api/update")
def update_run():
    if not can_update():
        return jsonify({"ok": False, "errors": ["서버에서만 쓸 수 있습니다. PC에서는 새 버전을 받아 START.bat을 다시 실행하세요."]})
    if not update_lock.acquire(blocking=False):
        return jsonify({"ok": False, "errors": ["업데이트가 이미 진행 중입니다."]})
    try:
        if update_result()["state"] == "running" and time.time() - os.path.getmtime(UPDATE_LOG) < 300:
            return jsonify({"ok": False, "errors": ["업데이트가 이미 진행 중입니다."]})
        try:
            info = check_update(force=True)
        except Exception as e:
            return jsonify({"ok": False, "errors": [f"새 버전 확인 실패: {e}"]})
        if not info["behind"]:
            return jsonify({"ok": False, "uptodate": True, "errors": ["이미 최신 버전입니다."]})
        with open(UPDATE_LOG, "w", encoding="utf-8") as f:
            f.write(f"> {time.strftime('%Y-%m-%d %H:%M:%S')} 대시보드에서 업데이트 시작 (현재 {COMMIT})\n")
        user = getpass.getuser()
        cmd = ["sudo", "-n", "systemd-run", "--quiet", "--collect",
               f"--unit=martin-bot-update-{int(time.time())}", f"--uid={user}",
               f"--working-directory={BASE}", f"--setenv=HOME={os.path.expanduser('~')}",
               "/bin/bash", "-c", 'bash deploy/update.sh >> "$1" 2>&1; echo "EXIT $?" >> "$1"', "update", UPDATE_LOG]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        if r.returncode != 0:
            msg = (r.stderr or r.stdout).strip()
            with open(UPDATE_LOG, "a", encoding="utf-8") as f:
                f.write(f"시작 실패: {msg}\nEXIT 1\n")
            return jsonify({"ok": False, "errors": [f"업데이트를 시작하지 못했습니다: {msg or '권한 없음'}",
                                                    "SSH로 bash ~/martin-bot/deploy/update.sh 를 실행해 주세요."]})
        return jsonify({"ok": True, "behind": info["behind"]})
    finally:
        update_lock.release()


@app.get("/api/config")
def get_config():
    return jsonify(bot.public_config())


@app.post("/api/config")
def set_config():
    errs = bot.update_config(request.get_json(force=True))
    return jsonify({"ok": not errs, "errors": errs, "config": bot.public_config()})


@app.post("/api/start")
def start():
    errs = bot.start()
    return jsonify({"ok": not errs, "errors": errs})


@app.post("/api/stop")
def stop():
    bot.stop()
    return jsonify({"ok": True})


@app.post("/api/reset")
def reset():
    errs = bot.reset_position((request.get_json(force=True) or {}).get("coin", ""))
    return jsonify({"ok": not errs, "errors": errs})


@app.post("/api/resume-coin")
def resume_coin():
    errs = bot.resume_coin((request.get_json(force=True) or {}).get("coin", ""))
    return jsonify({"ok": not errs, "errors": errs})


@app.post("/api/daily-summary/test")
def daily_summary_test():
    """저장된 텔레그램 설정으로 일일 요약을 지금 한 번 보내 봄 (예약 발송 기록은 건드리지 않음)"""
    if not bot.cfg.get("telegram_token") or not bot.cfg.get("telegram_chat_id"):
        return jsonify({"ok": False, "errors": ["텔레그램 토큰과 chat_id를 먼저 저장하세요."]})
    if not bot.telegram_raw("[테스트] " + report.summary_text(), html=True):
        return jsonify({"ok": False, "errors": ["텔레그램 전송 실패 — 토큰·chat_id를 확인하세요."]})
    return jsonify({"ok": True})


@app.post("/api/test-keys")
def test_keys():
    """API 키로 잔고 조회가 되는지 확인 (주문은 하지 않음). 화면에 입력한 값이 있으면 저장 전이라도 그 값으로 확인"""
    c = bot.cfg
    body = request.get_json(silent=True) or {}

    def pick(k):
        v = (body.get(k) or "").strip()
        return c[k] if (not v or "•" in v) else v

    exch = body.get("exchange") or c["exchange"]
    ex = exchange_class(exch)(pick("access_key"), pick("secret_key"))
    try:
        b = ex.balances()
        return jsonify({"ok": True, "krw": b.get("KRW", 0), "ip": my_public_ip(),
                        "coins": {x["coin"]: b.get(x["coin"], 0) for x in c["coins"]}})
    except Exception as e:
        return jsonify({"ok": False, "errors": [str(e)], "ip": my_public_ip()})


@app.get("/api/balances")
def balances():
    """저장된 API 키로 거래소 잔고 조회 (Martin·Grid 가 같은 계좌면 한 번만). 주문은 하지 않음"""
    accounts = []
    for who, exch, keys in (("Martin", bot.cfg["exchange"], (bot.cfg["access_key"], bot.cfg["secret_key"])),
                            ("Grid", grid.cfg["exchange"], grid._keys())):
        same = next((a for a in accounts if a["_id"] == (exch, keys[0])), None)
        if same:
            same["bots"].append(who)
            continue
        if who == "Grid" and not keys[0]:
            continue  # Grid 를 다른 거래소로 두고 키를 안 넣었으면 (Grid 미사용) 생략
        acc = {"_id": (exch, keys[0]), "bots": [who], "exchange": exch, "ok": False}
        accounts.append(acc)
        if not keys[0] or not keys[1]:
            acc["error"] = "API 키가 등록되지 않았습니다. 설정에서 키를 넣고 저장하세요."
            continue
        ex = exchange_class(exch)(*keys)
        try:
            det = ex.balance_detail()
        except Exception as e:
            acc["error"] = str(e)
            continue
        krw, krw_av = det.pop("KRW", (0.0, 0.0))
        held = {c: q for c, q in det.items() if q[0] > 0}
        markets = [f"KRW-{c}" for c in held]
        try:
            px = ex.prices(markets) if markets else {}
        except Exception:
            px = {}
            for m in markets:
                try:
                    px[m] = ex.price(m)
                except Exception:
                    pass
        coins = [{"coin": c, "qty": q[0], "avail": q[1], "price": px.get(f"KRW-{c}"),
                  "value": q[0] * px[f"KRW-{c}"] if f"KRW-{c}" in px else None} for c, q in held.items()]
        coins.sort(key=lambda x: -(x["value"] or 0))
        acc.update(ok=True, krw=krw, krw_avail=krw_av, coins=coins,
                   total=krw + sum(x["value"] or 0 for x in coins))
    for a in accounts:
        a.pop("_id")
    return jsonify({"ok": True, "accounts": accounts})


@app.post("/api/backtest")
def backtest():
    if bt_state["running"]:
        return jsonify({"ok": False, "errors": ["백테스트가 이미 진행 중입니다."]})
    body = request.get_json(force=True) or {}
    days = int(body.get("days", 365))
    coin = body.get("coin") or bot.cfg["coins"][0]["coin"]
    if coin not in bot.slots:
        return jsonify({"ok": False, "errors": ["설정에 없는 코인입니다."]})
    cfg = bot.coin_cfg(coin)
    grid = body.get("grid")

    def job():
        bt_state.update(running=True, progress="시세 수집 중…", result=None, error="")
        try:
            ex = exchange_class(cfg["exchange"])()
            cs = fetch_candles(ex, f"KRW-{coin}", days,
                               progress=lambda n: bt_state.update(progress=f"시세 {n:,}개 수집"))
            if not cs:
                raise ExchangeError("시세 데이터를 받지 못했습니다.")
            bt_state["progress"] = "계산 중…"
            if grid:
                r = {"kind": "sweep", **run_sweep(cs, cfg, grid)}
            else:
                r = {"kind": "single", **run_backtest(cs, cfg)}
            r["coin"] = coin
            r["config"] = {k: v for k, v in cfg.items() if k not in ("access_key", "secret_key", "telegram_token", "coins")}
            bt_state["result"] = r
            bt_state["progress"] = "완료"
        except Exception as e:
            bt_state["error"] = str(e)
            bt_state["progress"] = "실패"
        finally:
            bt_state["running"] = False

    threading.Thread(target=job, daemon=True).start()
    return jsonify({"ok": True})


@app.post("/api/optimize")
def optimize():
    if bt_state["running"]:
        return jsonify({"ok": False, "errors": ["백테스트가 이미 진행 중입니다."]})
    body = request.get_json(force=True) or {}
    try:
        capital = int(float(body.get("capital", 600000)))
        split = int(body.get("split", 1))
        days = int(body.get("days", 730))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "errors": ["입력값이 올바르지 않습니다."]})
    coins = [c for c in (body.get("coins") or ["BTC", "ETH", "XRP", "SOL"]) if isinstance(c, str)][:6]
    if capital < 30000 or not (1 <= split <= len(coins)):
        return jsonify({"ok": False, "errors": ["자본은 3만 원 이상, 나눌 코인 수는 1~코인 개수 사이여야 합니다."]})
    base = {**bot.cfg, **(bot.cfg["coins"][0] if bot.cfg["coins"] else {})}

    def job():
        bt_state.update(running=True, progress="시세 수집 중…", result=None, error="")
        try:
            ex = exchange_class(base["exchange"])()
            data = {}
            for c in coins:
                data[c] = fetch_candles(ex, f"KRW-{c}", days,
                                        progress=lambda n, c=c: bt_state.update(progress=f"{c} 시세 {n:,}개 수집"))
            data = {c: v for c, v in data.items() if len(v) > 200}
            if not data:
                raise ExchangeError("시세 데이터를 받지 못했습니다.")
            r = run_optimize(data, base, capital, min(split, len(data)),
                             progress=lambda msg: bt_state.update(progress=msg))
            bt_state["result"] = {"kind": "optimize", "days": days, **r}
            bt_state["progress"] = "완료"
        except Exception as e:
            bt_state["error"] = str(e)
            bt_state["progress"] = "실패"
        finally:
            bt_state["running"] = False

    threading.Thread(target=job, daemon=True).start()
    return jsonify({"ok": True})


@app.get("/api/backtest")
def backtest_status():
    return jsonify(bt_state)


# ---------------- 전체 (Martin + Grid) ----------------
@app.post("/api/all/start")
def all_start():
    """멈춰 있는 봇만 시작. 한쪽이 설정 문제로 못 켜져도 다른 쪽은 켭니다."""
    m = [] if bot.running else bot.start()
    g = [] if (grid.running or grid.stopping) else grid.start()
    errs = [f"Martin: {e}" for e in m] + [f"Grid: {e}" for e in g]
    return jsonify({"ok": not errs, "errors": errs, "martin": bot.running, "grid": grid.running})


@app.post("/api/all/stop")
def all_stop():
    if bot.running:
        bot.stop()
    if grid.running:
        grid.stop()
    return jsonify({"ok": True})


# ---------------- 그리드 ----------------
@app.get("/api/grid/status")
def grid_status():
    return jsonify(grid.status())


@app.get("/api/grid/config")
def grid_get_config():
    return jsonify(grid.public_config())


@app.post("/api/grid/config")
def grid_set_config():
    errs = grid.update_config(request.get_json(force=True) or {})
    return jsonify({"ok": not errs, "errors": errs, "config": grid.public_config()})


@app.post("/api/grid/start")
def grid_start():
    errs = grid.start()
    return jsonify({"ok": not errs, "errors": errs})


@app.post("/api/grid/stop")
def grid_stop():
    errs = grid.stop()
    return jsonify({"ok": not errs, "errors": errs})


@app.post("/api/grid/clear")
def grid_clear():
    body = request.get_json(force=True) or {}
    errs = grid.clear(body.get("coin", ""), body.get("action", ""))
    return jsonify({"ok": not errs, "errors": errs})


@app.post("/api/grid/suggest")
def grid_suggest():
    """최근 N일 고가·저가로 범위 제안"""
    body = request.get_json(force=True) or {}
    days = max(7, min(365, int(body.get("days", 30))))
    exch = body.get("exchange") or grid.cfg["exchange"]
    coin = (body.get("coin") or grid.cfg["coins"][0]["coin"]).upper()
    try:
        ex = exchange_class(exch)()
        cs = fetch_candles(ex, f"KRW-{coin}", days)
        r = suggest_range(cs, days)
        if not r:
            raise ExchangeError("시세 데이터를 받지 못했습니다.")
        try:
            r["tick"] = ex.market_info(f"KRW-{coin}")["tick"]
        except Exception:
            r["tick"] = 0
        return jsonify({"ok": True, **r})
    except Exception as e:
        return jsonify({"ok": False, "errors": [str(e)]})


@app.post("/api/grid/backtest")
def grid_backtest():
    if gbt_state["running"]:
        return jsonify({"ok": False, "errors": ["그리드 백테스트가 이미 진행 중입니다."]})
    body = request.get_json(force=True) or {}
    days = int(body.get("days", 180))
    coin = (body.get("coin") or grid.cfg["coins"][0]["coin"]).upper()
    tag = str(body.get("tag") or "").upper()
    cfg = grid.coin_cfg(f"{coin}-{tag}" if tag else coin)
    for k in ("lower", "upper", "fee_pct", "gap_pct"):
        if body.get(k) not in (None, ""):
            cfg[k] = float(body[k])
    for k in ("grids", "krw_per_grid", "max_buy_orders"):
        if body.get(k) not in (None, ""):
            cfg[k] = int(float(body[k]))
    if body.get("spacing") in ("geom", "arith"):
        cfg["spacing"] = body["spacing"]
    if body.get("range_mode") in ("gap", "range"):
        cfg["range_mode"] = body["range_mode"]
    apply_range_mode(cfg)
    if body.get("coin"):
        cfg["coin"] = str(body["coin"]).upper()
    if body.get("exchange"):
        cfg["exchange"] = body["exchange"]
    errs = [e for e in grid_validate({**cfg, "mode": "paper"}) if "손절" not in e]
    if errs:
        return jsonify({"ok": False, "errors": errs})
    counts = body.get("counts")

    def job():
        gbt_state.update(running=True, progress="시세 수집 중…", result=None, error="")
        try:
            ex = exchange_class(cfg["exchange"])()
            tick, min_krw = 0.0, 5000.0
            try:
                mi = ex.market_info(f"KRW-{cfg['coin']}")
                tick, min_krw = mi["tick"], mi["min_krw"]
            except Exception:
                pass
            cs = fetch_candles(ex, f"KRW-{cfg['coin']}", days,
                               progress=lambda n: gbt_state.update(progress=f"시세 {n:,}개 수집"))
            if not cs:
                raise ExchangeError("시세 데이터를 받지 못했습니다.")
            gbt_state["progress"] = "계산 중…"
            if counts and cfg.get("range_mode") == "gap":
                r = {"kind": "sweep", "by": "gap", "rows": run_gap_sweep(cs, cfg, counts, tick, min_krw)}
            elif counts:
                r = {"kind": "sweep", "by": "count", "rows": run_grid_sweep(cs, cfg, counts, tick, min_krw)}
            else:
                r = {"kind": "single", **run_grid_backtest(cs, cfg, tick)}
            r.update(coin=cfg["coin"], days=days)
            gbt_state["result"] = r
            gbt_state["progress"] = "완료"
        except Exception as e:
            gbt_state["error"] = str(e)
            gbt_state["progress"] = "실패"
        finally:
            gbt_state["running"] = False

    threading.Thread(target=job, daemon=True).start()
    return jsonify({"ok": True})


@app.get("/api/grid/backtest")
def grid_backtest_status():
    return jsonify(gbt_state)


if __name__ == "__main__":
    port = int(os.environ.get("MARTIN_PORT", 8765))
    if not os.environ.get("MARTIN_NO_BROWSER"):
        threading.Timer(1.2, lambda: webbrowser.open(f"http://127.0.0.1:{port}")).start()
    print(f"\n  Martin Bot v{VERSION}\n  폴더: {BASE}\n  대시보드: http://127.0.0.1:{port}\n  이 창을 닫으면 봇도 종료됩니다.\n")
    bot.resume_if_needed()  # 서버 재부팅 등으로 꺼졌다 켜지면 이어서 실행
    grid.resume_if_needed()
    report.start()          # 텔레그램 일일 요약·지난달 돌파 알림
    profit.start()          # 일별 평가손익 기록
    app.run(host="127.0.0.1", port=port, debug=False, use_reloader=False, threaded=True)

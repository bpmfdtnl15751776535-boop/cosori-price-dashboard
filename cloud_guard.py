#!/usr/bin/env python3
"""云端价格看板补位守卫（由 macOS launchd 在 11:10 / 16:10 调用）。

GitHub Actions 的 schedule cron 经常延迟数小时甚至漏跑，本脚本检查当天
是否已有成功的云端看板运行；若没有，立即通过 workflow_dispatch 补触发一次，
保证 11:00 / 16:00 档按时更新并推送飞书卡片。

GitHub token 从 macOS 钥匙串读取（git credential-osxkeychain），不落盘明文。
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent
REPO = "bpmfdtnl15751776535-boop/cosori-price-dashboard"
WORKFLOW = "daily.yml"
LOG = ROOT / "data" / "cloud_guard.log"
BJ = timezone(timedelta(hours=8))


def log(msg: str) -> None:
    line = f"[{datetime.now(BJ):%Y-%m-%d %H:%M:%S}] {msg}"
    print(line)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def get_token() -> str:
    tok = os.environ.get("GITHUB_TOKEN")
    if tok:
        return tok
    out = subprocess.check_output(
        ["git", "credential-osxkeychain", "get"],
        input=b"protocol=https\nhost=github.com\n\n",
        timeout=15,
    ).decode()
    for line in out.splitlines():
        if line.startswith("password="):
            return line.split("=", 1)[1]
    raise RuntimeError("钥匙串中未找到 github.com 凭证")


def dashboard_ok(s: requests.Session, base: str, today: str) -> tuple[bool, str]:
    """检查云端看板是否已是当日且 WB/YM 采集完整。"""
    url = base + "/contents/index.html"
    r = s.get(url, params={"ref": "gh-pages"}, timeout=20)
    if not r.ok:
        return False, f"读取 gh-pages index.html 失败 HTTP {r.status_code}"
    html = base64.b64decode(r.json()["content"]).decode("utf-8", "replace")
    stamp = re.search(r"数据采集时间：(\d{4}-\d{2}-\d{2})", html)
    m = re.search(r"const\s+PRODUCTS\s*=\s*(\[.*?\]);", html, re.S)
    if not stamp or not m:
        return False, "看板缺少采集时间或商品数据"
    if stamp.group(1) != today:
        return False, f"看板日期 {stamp.group(1)} 非当日"
    ps = json.loads(m.group(1))
    wb = sum(1 for p in ps if p.get("platform") == "wildberries" and p.get("status") == "ok")
    ym = sum(1 for p in ps if p.get("platform") == "yandex" and p.get("status") == "ok")
    if wb < 5 or ym < 5:
        return False, f"看板采集不完整 WB {wb} / YM {ym}"
    return True, f"看板当日完整（WB {wb} / YM {ym}）"


def main() -> int:
    now = datetime.now(BJ)
    # 11 档检查当天 10:30 起，16 档检查当天 15:30 起
    window_start = now.replace(hour=15 if now.hour >= 14 else 10, minute=30,
                               second=0, microsecond=0)
    slot = "16:00" if now.hour >= 14 else "11:00"

    token = get_token()
    s = requests.Session()
    s.headers.update({"Authorization": f"Bearer {token}",
                      "Accept": "application/vnd.github+json"})
    base = f"https://api.github.com/repos/{REPO}"

    runs = s.get(base + "/actions/runs", params={"per_page": 30}, timeout=30).json()["workflow_runs"]
    cutoff = window_start.astimezone(timezone.utc)
    recent = [r for r in runs
              if r["event"] in ("schedule", "workflow_dispatch")
              and datetime.fromisoformat(r["created_at"].replace("Z", "+00:00")) >= cutoff]
    ok = [r for r in recent if r["status"] in ("queued", "in_progress") or r["conclusion"] == "success"]
    good, reason = dashboard_ok(s, base, now.strftime("%Y-%m-%d"))
    if ok and good:
        log(f"[{slot}] 云端运行 {ok[0]['id']} 成功，{reason}，无需补位")
        return 0
    if ok and not good:
        log(f"[{slot}] 云端虽有运行 {ok[0]['id']}，但{reason}，需要补位")

    log(f"[{slot}] 云端自 {window_start:%m-%d %H:%M} 起无成功运行，先刷新本机采集并上传补位数据")
    # 本机重采一次 WB/YM（不消耗 AI token），供云端 WB 被拦截时补位
    subprocess.run(
        ["python3", "scraper.py", "--pages", "2", "--skip-ozon",
         "--output", "data/wb_ym_latest.json", "--no-render"],
        cwd=ROOT, env={**os.environ, "NO_PROXY": "*", "no_proxy": "*"},
        capture_output=True, text=True, timeout=600, check=True,
    )
    local_path = ROOT / "data" / "wb_ym_latest.json"
    payload = {
        "message": "chore: upload local WB/YM supplement",
        "content": base64.b64encode(local_path.read_bytes()).decode(),
        "branch": "main",
    }
    url = base + "/contents/data/wb_ym_local.json"
    cur = s.get(url, params={"ref": "main"}, timeout=20)
    if cur.status_code == 200:
        payload["sha"] = cur.json()["sha"]
    up = s.put(url, json=payload, timeout=30)
    if up.status_code not in (200, 201):
        log(f"补位数据上传失败 HTTP {up.status_code}: {up.text[:200]}")
        return 1
    log("本机补位数据已上传")

    r = s.post(base + f"/actions/workflows/{WORKFLOW}/dispatches",
               json={"ref": "main", "inputs": {"push_card": True}}, timeout=30)
    if r.status_code != 204:
        log(f"补位失败 HTTP {r.status_code}: {r.text[:200]}")
        return 1
    log("补位 dispatch 已提交（push_card=true）")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as e:
        log(f"异常: {e}")
        sys.exit(1)

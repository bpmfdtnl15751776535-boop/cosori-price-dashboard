"""Ozon 采集环境探测脚本（给俄罗斯本地电脑用）。

用途：验证在当前这台电脑的网络/浏览器环境下，能否正常打开 Ozon 搜索页并抓到 COSORI 商品。
运行后会在同目录生成 probe_result.txt，把内容发给对方即可判断能否部署全套采集。

无需任何项目文件，完全自包含。
"""
from __future__ import annotations

import sys
import time
from datetime import datetime
from pathlib import Path

RESULT = Path(__file__).resolve().parent / "probe_result.txt"
lines: list[str] = []


def log(msg: str) -> None:
    print(msg, flush=True)
    lines.append(str(msg))


def save() -> None:
    RESULT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\n结果已保存到: {RESULT}", flush=True)


def main() -> int:
    log("=== Ozon 采集环境探测 ===")
    log(f"时间: {datetime.now():%Y-%m-%d %H:%M:%S}")
    log(f"系统: {sys.platform} / Python {sys.version.split()[0]}")

    # 1) 出口 IP 与归属地（确认是俄罗斯家庭网络）
    log("\n[1/3] 检查出口 IP 归属地 ...")
    try:
        import requests
        s = requests.Session()
        s.trust_env = False  # 忽略系统代理，用真实出口
        ip = s.get("https://api.ipify.org/", timeout=20).text.strip()
        geo = s.get("https://ip-api.com/json/?fields=status,country,city,isp",
                    timeout=20).json()
        log(f"  出口 IP: {ip}")
        log(f"  归属地: {geo.get('country')} / {geo.get('city')} / ISP: {geo.get('isp')}")
        log(f"  是否俄罗斯: {'是' if geo.get('country') == 'Russia' else '否（注意：不是俄罗斯网络）'}")
    except Exception as e:
        log(f"  IP 检查失败: {type(e).__name__}: {e}")

    # 2) 直接用 HTTP 请求测试 Ozon
    log("\n[2/3] 测试 HTTP 请求 Ozon 搜索页 ...")
    try:
        import requests
        s = requests.Session()
        s.trust_env = False
        h = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                           "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
             "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8"}
        r = s.get("https://www.ozon.ru/search/?text=COSORI", headers=h, timeout=45)
        log(f"  HTTP 状态: {r.status_code}")
        log(f"  页面大小: {len(r.content)} 字节")
        log(f"  COSORI 出现次数: {r.text.upper().count('COSORI')}")
        log(f"  是否被拦: {'是（403/498）' if r.status_code in (403, 498) else '否'}")
    except Exception as e:
        log(f"  HTTP 请求失败: {type(e).__name__}: {e}")

    # 3) 用真实浏览器渲染测试（最关键，采集脚本用的就是这个）
    log("\n[3/3] 测试浏览器渲染 Ozon 搜索页（约需 30 秒）...")
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        log("  缺少 playwright，请先运行 一键测试.bat")
        save()
        return 2

    ua = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
    try:
        with sync_playwright() as p:
            b = p.chromium.launch(headless=True,
                                  args=["--disable-blink-features=AutomationControlled",
                                        "--no-sandbox"])
            ctx = b.new_context(locale="ru-RU", viewport={"width": 1440, "height": 900},
                                user_agent=ua)
            ctx.add_init_script("Object.defineProperty(navigator,'webdriver',{get:()=>undefined})")
            page = ctx.new_page()
            resp = page.goto("https://www.ozon.ru/search/?text=COSORI",
                             wait_until="domcontentloaded", timeout=90000)
            log(f"  浏览器 HTTP 状态: {resp.status if resp else '未知'}")
            log(f"  页面标题: {page.title()[:80]}")

            # 等待商品卡片渲染
            max_cards = 0
            for i in range(6):
                page.wait_for_timeout(5000)
                cards = page.query_selector_all("[data-index], .tile, [class*='product-card']")
                max_cards = max(max_cards, len(cards))
                if max_cards >= 10:
                    break
            content = page.content()
            log(f"  商品卡片数: {max_cards}")
            log(f"  COSORI 出现次数: {content.upper().count('COSORI')}")
            log(f"  验证码页: {'是' if ('captcha' in content.lower() or 'робот' in content) else '否'}")
            b.close()
    except Exception as e:
        log(f"  浏览器测试失败: {type(e).__name__}: {str(e)[:200]}")

    log("\n=== 判断标准 ===")
    log("  如果 HTTP 状态 200 且 COSORI 出现 > 0 → 可以部署全套采集")
    log("  如果 HTTP 状态 403 且 COSORI = 0 → 这个环境也不行，别折腾了")
    save()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as e:
        log(f"脚本异常: {type(e).__name__}: {e}")
        save()
        raise

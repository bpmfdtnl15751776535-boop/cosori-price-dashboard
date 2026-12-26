"""生成 COSORI 价格看板：Ozon 读飞书表格，WB/YM 可用本地采集结果合并。

飞书表格由另一个 Ozon 采集工具写入；本脚本只读表格，不写回，避免凭证争用。
加 --local-wb-ym 时，表格只取 Ozon，WB/YM 用本地 scraper.py 的输出。

用法：
  python dashboard_from_bitable.py                       # 全部来自表格
  python dashboard_from_bitable.py --export data/_bitable_export.ndjson
  python dashboard_from_bitable.py --local-wb-ym data/wb_ym_latest.json
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import shutil
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from scrapers import (Product, extract_models, classify_seller, normalize_shop,
                      is_airfryer, OWN_LOCAL_URL, OWN_CROSS_URL)
from scraper import render_html

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"

BASE_TOKEN = "WLBsb6WUqa2bDEsyDAYcsfx6nBb"
TABLE_ID = "tbl5NiUsFQVCbQLb"

PLATFORM_MAP = {
    "Wildberries": ("wildberries", "Wildberries"),
    "Yandex Market": ("yandex", "Yandex Market"),
    "Ozon": ("ozon", "Ozon"),
    "Ozon（Seller 后台）": ("ozon", "Ozon"),
}

# 表格只给商品链接，没有卖家页链接。已确认的自家店铺用固定卖家页；
# 其他店铺（含客户店铺和「本店自售」）不挂链接，避免把商品页当卖家页造成死链。
SELLER_URL_BY_SHOP = {
    "cosori-official-online": OWN_CROSS_URL,
    "cosori official": OWN_LOCAL_URL,
    "cosori-official": OWN_LOCAL_URL,
}


def _load_feishu_cfg() -> dict:
    cfg = {}
    env_path = ROOT / ".env"
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                cfg[k.strip()] = v.strip()
    cfg.update({k: v for k, v in os.environ.items() if k.startswith("FEISHU_") and v})
    return cfg


def _tenant_access_token(cfg: dict) -> str | None:
    """用自建应用凭证换取 tenant_access_token（云端/定时环境无需用户 OAuth）。"""
    app_id, app_secret = cfg.get("FEISHU_APP_ID"), cfg.get("FEISHU_APP_SECRET")
    if not (app_id and app_secret):
        return None
    import requests
    resp = requests.post(
        "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
        json={"app_id": app_id, "app_secret": app_secret}, timeout=15,
    )
    data = resp.json()
    if data.get("code") != 0 or not data.get("tenant_access_token"):
        raise RuntimeError(f"获取 tenant_access_token 失败: {data.get('code')} {data.get('msg')}")
    return data["tenant_access_token"]


def _fetch_records_api(out_path: Path) -> list[dict]:
    """首选：用 requests + 飞书 API 分页拉取（优先自建应用 token，回退 user_access_token）。

    不依赖 lark-cli（换电脑后新设备常未安装该工具）。返回平铺字段的 NDJSON 结构，
    与 lark-cli 导出格式一致（record_id + 各字段平铺）。
    """
    import requests
    cfg = _load_feishu_cfg()
    token = _tenant_access_token(cfg)
    if not token:
        token_file = ROOT / "feishu_user_token.json"
        token = json.loads(token_file.read_text(encoding="utf-8"))["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{BASE_TOKEN}/tables/{TABLE_ID}/records"
    rows: list[dict] = []
    page_token = None
    while True:
        params = {"page_size": 1000}
        if page_token:
            params["page_token"] = page_token
        resp = requests.get(url, headers=headers, params=params, timeout=30)
        data = resp.json()
        if data.get("code") != 0:
            raise RuntimeError(f"飞书 API 读表失败: {data.get('code')} {data.get('msg')}")
        for item in data.get("data", {}).get("items", []):
            rec = {"record_id": item.get("record_id")}
            fields = item.get("fields", {})
            for key, value in fields.items():
                # 飞书 URL 字段返回 {"link":..., "text":...}（或 list 包裹），还原成 lark-cli 的 markdown 形式
                link_obj = None
                if isinstance(value, dict) and "link" in value:
                    link_obj = value
                elif isinstance(value, list) and value and isinstance(value[0], dict) and "link" in value[0]:
                    link_obj = value[0]
                if link_obj is not None:
                    value = f"[{link_obj.get('text', '')}]({link_obj['link']})"
                # 采集日期原生 API 返回毫秒时间戳，转成 lark-cli 的 ISO +08:00 字符串
                if key == "采集日期" and isinstance(value, (int, float)):
                    dt = datetime.fromtimestamp(value / 1000, timezone(timedelta(hours=8)))
                    value = dt.isoformat(timespec="milliseconds")
                rec[key] = value
            rows.append(rec)
        if not data.get("data", {}).get("has_more"):
            break
        page_token = data["data"].get("page_token")
    out_path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows),
        encoding="utf-8",
    )
    return rows


def fetch_records(out_path: Path) -> list[dict]:
    """读表格记录为 NDJSON。首选原生飞书 API，失败回退 lark-cli。"""
    try:
        return _fetch_records_api(out_path)
    except Exception as exc:  # noqa: BLE001 - 回退到 lark-cli
        print(f"[读表] 原生 API 失败（{exc}），回退 lark-cli ...")
        cmd = [
            shutil.which("lark-cli") or "lark-cli", "base", "+record-list",
            "--base-token", BASE_TOKEN, "--table-id", TABLE_ID,
            "--limit", "2000", "--format", "ndjson",
            "--output", str(out_path), "--as", "user", "--overwrite",
        ]
        subprocess.run(cmd, check=True, cwd=ROOT)
        return [json.loads(line) for line in out_path.read_text(encoding="utf-8").splitlines() if line.strip()]


def clean_url(raw: str) -> str:
    """飞书 url 字段形如 [https://...](https://...)，提取真正链接。"""
    if not raw:
        return ""
    m = re.search(r"\[([^\]]+)\]\(([^)]+)\)", raw)
    if m:
        return m.group(2)
    m = re.search(r"https?://[^\s)\]]+", raw)
    return m.group(0) if m else ""


def parse_date(raw: str) -> str:
    """飞书「采集日期」按北京时间展示，与表格字段保持一致（不要转成 MSK，否则零点会显示成前一天）。"""
    if not raw:
        return ""
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        cst = dt.astimezone(timezone(timedelta(hours=8)))
        return cst.strftime("%Y-%m-%d %H:%M:%S +08:00")
    except Exception:
        return raw


def parse_csv_date(raw: str) -> str:
    """CSV 采集日期形如 2026/12/10 10:05:36 或 2026/12/9  -> 北京时间展示。"""
    raw = (raw or "").strip()
    if not raw:
        return ""
    for fmt in ("%Y/%m/%d %H:%M:%S", "%Y/%m/%d"):
        try:
            return datetime.strptime(raw, fmt).strftime("%Y-%m-%d %H:%M:%S +08:00")
        except ValueError:
            continue
    return raw


def load_csv_ozon(path: Path, generated_at: str) -> list[Product]:
    """读取对方导出的 Ozon 价格 CSV，作为 Ozon 的数据源（表格的替代/更准快照）。"""
    products: list[Product] = []
    with path.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            platform = (row.get("平台") or "").strip()
            if platform != "Ozon":
                continue
            price_raw = (row.get("到手价(₽)") or "").strip()
            if not price_raw:
                continue
            try:
                price = float(price_raw.replace(" ", "").replace(",", "."))
            except ValueError:
                continue
            title = (row.get("商品名称") or "").strip() or "—"
            model = extract_models(row.get("型号") or "") or extract_models(title)
            if model == "未识别型号":
                model = extract_models(title)
            url = (row.get("链接") or "").strip()
            shop = (row.get("店铺") or "").strip() or "—"
            fetched = parse_csv_date(row.get("采集日期") or "")
            original_raw = (row.get("原价(₽)") or "").strip()
            try:
                original = float(original_raw.replace(" ", "").replace(",", ".")) if original_raw else None
            except ValueError:
                original = None
            p = Product(
                platform="ozon", platform_cn="Ozon", title=title, model=model,
                shop=shop, price=price, original_price=original, url=url,
                status="ok", note=f"来源：Ozon 价格导出 CSV（采集 {fetched or '时间未知'}）",
                seller_id="", seller_url="", seller_type="", image_url="",
                fetched_at=fetched or generated_at,
            )
            # CSV 的「卖家类型/店铺归属」字段不准确（例如把 COSORI OFFICIAL - официальный
            # магазин 标成自有店），一律按已确认的店铺名名单归类。
            p.seller_type = classify_seller(p)
            if p.seller_type in ("我司跨境店", "我司本土店"):
                p.seller_url = SELLER_URL_BY_SHOP.get(normalize_shop(shop), "")
            products.append(p)
    return products


def to_product(row: dict, today: str) -> Product | None:
    platform_cn = (row.get("平台") or "").strip()
    if platform_cn not in PLATFORM_MAP:
        return None
    price = row.get("到手价")
    if not price:
        return None
    platform, pcn = PLATFORM_MAP[platform_cn]
    title = (row.get("商品名称") or "").strip() or "—"
    model = extract_models(row.get("型号") or "") or extract_models(title)
    if model == "未识别型号":
        model = extract_models(title)
    url = clean_url(row.get("商品链接") or "")
    shop = (row.get("店铺") or "").strip() or "—"
    fetched = parse_date(row.get("采集日期") or "")

    seller_url = SELLER_URL_BY_SHOP.get(normalize_shop(shop), "")
    p = Product(
        platform=platform,
        platform_cn=pcn,
        title=title,
        model=model,
        shop=shop,
        price=float(price),
        original_price=None,
        url=url,
        status="ok",
        note=f"来源：飞书多维表格（采集 {fetched or '时间未知'}）",
        seller_id="",
        seller_url=seller_url,
        seller_type="",
        image_url="",
        fetched_at=fetched or today,
    )
    p.seller_type = classify_seller(p)
    return p


def main() -> int:
    ap = argparse.ArgumentParser(description="从飞书表格生成 COSORI 价格看板")
    ap.add_argument("--export", help="使用已有 NDJSON 导出文件（跳过 lark-cli 调用）")
    ap.add_argument("--local-wb-ym",
                    help="本地采集的 WB/YM JSON（scraper.py --skip-ozon --output 的产物）；"
                         "提供后表格只用于 Ozon")
    ap.add_argument("--ozon-csv",
                    help="对方导出的 Ozon 价格 CSV；提供后 Ozon 以 CSV 为准，不再读飞书表格")
    ap.add_argument("--today-only", action="store_true",
                    help="只保留当日采集的记录（CSV/表格按采集日期过滤，本地 WB/YM 同步过滤）")
    args = ap.parse_args()

    now = datetime.now(timezone(timedelta(hours=3)))
    generated_at = now.strftime("%Y-%m-%d %H:%M:%S MSK")
    today = now.strftime("%Y-%m-%d")
    today_cn = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")

    export_path = Path(args.export) if args.export else DATA_DIR / "_bitable_export.ndjson"
    csv_all_count = 0
    if args.ozon_csv:
        csv_path = Path(args.ozon_csv)
        rows: list[dict] = []
        csv_products = load_csv_ozon(csv_path, generated_at)
        csv_all_count = len(csv_products)
        if args.today_only:
            csv_products = [p for p in csv_products if str(p.fetched_at).startswith(today_cn)]
    else:
        csv_path = None
        csv_products = []
        rows = ([json.loads(line) for line in export_path.read_text(encoding="utf-8").splitlines() if line.strip()]
                if args.export else fetch_records(export_path))

    products: list[Product] = list(csv_products)
    local_count = 0
    if args.local_wb_ym:
        local_path = Path(args.local_wb_ym)
        local_data = json.loads(local_path.read_text(encoding="utf-8"))
        for r in local_data.get("products", []):
            if r.get("platform") not in ("wildberries", "yandex"):
                continue
            if args.today_only and not str(r.get("fetched_at") or "").startswith(today_cn):
                continue
            products.append(Product(**r))
            local_count += 1

    skipped = Counter()
    # 表格按天累积：同一链接每天一行新记录。合并模式下同一个链接只取采集日期最新的那行，
    # 否则会读到昨天（甚至更早）的价格。同日多行的情况取表格中靠后的一行（后写入的更正优先）。
    latest_by_link: dict[tuple[str, str], tuple[tuple, Product]] = {}
    table_rows = 0
    for idx, row in enumerate(rows):
        platform_cn = (row.get("平台") or "").strip()
        # 合并模式下表格只作为 Ozon 数据源，WB/YM 以本地采集为准
        if args.local_wb_ym and platform_cn not in ("Ozon", "Ozon（Seller 后台）"):
            continue
        if args.today_only and not str(row.get("采集日期") or "").replace("/", "-").startswith(today_cn):
            continue
        p = to_product(row, generated_at)
        if p is None:
            skipped[(platform_cn or "未知") + ("/无价格" if not row.get("到手价") else "")] += 1
            continue
        table_rows += 1
        if args.local_wb_ym and p.url:
            key = (p.platform, p.url)
            # 排序键：采集日期（ISO 字符串可直接比较）+ 行序号（同日取靠后行）
            date_key = (str(row.get("采集日期") or ""), idx)
            prev = latest_by_link.get(key)
            if prev is None or date_key > prev[0]:
                latest_by_link[key] = (date_key, p)
        else:
            products.append(p)
    if args.local_wb_ym:
        products.extend(item[1] for item in latest_by_link.values())

    # 兜底清洗：WB/YM 必须确为空气炸锅整机（过滤护罩/烤盘/食谱等配件），
    # 且 Yandex 链接 slug 必须指向空气炸锅，避免点开不是空气炸锅。
    def is_real_airfryer(p: Product) -> bool:
        if p.platform not in ("wildberries", "yandex"):
            return True
        if p.status == "blocked" or p.title == "—":
            return True
        if not is_airfryer(p.title):
            return False
        if p.platform == "yandex" and "/card/" in p.url:
            slug = p.url.split("/card/", 1)[1].split("/")[0].lower()
            if not any(k in slug for k in ("aerogril", "frityurnits", "air-fryer", "airfryer")):
                return False
        return True

    products = [p for p in products if is_real_airfryer(p)]

    # 去重：同平台 + 链接 + 价格 视为同一条（表格可能被不同工具重复写入）
    seen = set()
    unique = []
    for p in products:
        key = (p.platform, p.url, p.price)
        if key in seen:
            continue
        seen.add(key)
        unique.append(p)
    dup = len(products) - len(unique)

    # 同一商品链接被不同工具写成不同店铺/价格时，页面标注待核实，避免误判最低价。
    by_url: dict[str, list[Product]] = defaultdict(list)
    for p in unique:
        if p.url:
            by_url[p.url].append(p)
    conflict_urls = {u for u, ps in by_url.items()
                     if len({(x.shop, x.price) for x in ps}) > 1}
    for p in unique:
        if p.url in conflict_urls:
            p.note += "；⚠ 同一商品链接存在不同店铺/价格，待核实"

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "query": "COSORI 空气炸锅",
        "generated_at": generated_at,
        "generated_iso": datetime.now(timezone.utc).isoformat(),
        "count": len(unique),
        "products": [p.to_dict() for p in unique],
    }
    (DATA_DIR / "products.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    render_html(unique, generated_at)

    if args.today_only:
        print(f"[筛选] 只保留当日（{today_cn}）采集记录")
    if args.ozon_csv:
        extra = (f" -> 当日 {len(csv_products)} 条" if args.today_only else "")
        print(f"[CSV] Ozon 读取 {csv_all_count} 条（{csv_path.name}，表格未读取）{extra}")
    else:
        print(f"[表格] 读取 {len(rows)} 行"
              + (f"（合并模式：仅取 Ozon，跳过其他平台 {len(rows) - sum(1 for r in rows if (r.get('平台') or '').strip() in ('Ozon', 'Ozon（Seller 后台）'))} 行）"
                 if args.local_wb_ym else "")
              + f"，跳过 {dict(skipped) or '0'}")
        if args.local_wb_ym:
            print(f"[表格] Ozon 有效 {table_rows} 行 -> 按链接取最新日期 {len(latest_by_link)} 条")
    if args.local_wb_ym:
        print(f"[本地] WB/YM 采集 {local_count} 条")
    print(f"[合并] 去重 {dup} 条，店铺/价格冲突链接 {len(conflict_urls)} 个（已在看板标注）")
    print(f"[看板] 有效商品 {len(unique)} 条，平台分布：{dict(Counter(p.platform_cn for p in unique))}")
    valid_prices = [p.price for p in unique if isinstance(p.price, (int, float))]
    if valid_prices:
        print(f"[价格] 最低到手价 {min(valid_prices):.0f} ₽")
    else:
        print("[价格] 无有效商品价格")
    print("[输出] data/products.json / index.html")
    return 0


if __name__ == "__main__":
    sys.exit(main())

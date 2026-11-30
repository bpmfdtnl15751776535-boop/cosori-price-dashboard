"""飞书 OAuth 本地回调监听器：自动接收授权码并换取 user_access_token。

用法：
    python feishu_oauth_listen.py

前置（只需在飞书开放平台设一次）：
    应用 → 安全设置 → 重定向 URL：添加 http://localhost:8765/callback

脚本会自动打开浏览器授权页；点“授权”后浏览器跳回本地，脚本自动兑换凭证、
写入 feishu_user_token.json，并验证多维表格是否可读。无需手工复制 code。
"""
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import requests

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

PORT = 8765
REDIRECT_URI = f"http://localhost:{PORT}/callback"
STATE = "cosori"
RESULT = {}


def load_cfg() -> dict[str, str]:
    cfg = {}
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            cfg[k.strip()] = v.strip()
    return cfg


def auth_url(cfg: dict[str, str]) -> str:
    params = {
        "app_id": cfg["FEISHU_APP_ID"],
        "redirect_uri": REDIRECT_URI,
        "scope": "bitable:app offline_access",
        "state": STATE,
    }
    return "https://open.feishu.cn/open-apis/authen/v1/authorize?" + urlencode(params)


def exchange(code: str):
    import feishu_oauth as oauth

    app_token = oauth.app_access_token()
    r = requests.post(
        "https://open.feishu.cn/open-apis/authen/v1/access_token",
        headers={"Authorization": f"Bearer {app_token}"},
        json={"grant_type": "authorization_code", "code": code},
        timeout=20,
    )
    data = r.json()
    if data.get("code") != 0:
        raise RuntimeError(f"换取 user_access_token 失败: {data}")
    oauth.save_token(data["data"])

    cfg = load_cfg()
    check = requests.get(
        f"https://open.feishu.cn/open-apis/bitable/v1/apps/"
        f"{cfg['FEISHU_APP_TOKEN']}/tables/{cfg['FEISHU_TABLE_ID']}/records?page_size=1",
        headers={"Authorization": f"Bearer {data['data']['access_token']}"},
        timeout=20,
    )
    body = check.json()
    print(f"多维表格验证: HTTP {check.status_code}, code={body.get('code')}, msg={body.get('msg')}")
    if body.get("code") != 0:
        raise RuntimeError("凭证已保存，但多维表格读取失败，请检查应用授权/协作者设置")


class Handler(BaseHTTPRequestHandler):
    def _respond(self, ok: bool, message: str):
        html = (
            "<!DOCTYPE html><html lang='zh'><head><meta charset='utf-8'>"
            "<title>COSORI 飞书授权</title></head><body style='font-family:sans-serif;"
            "max-width:640px;margin:80px auto;line-height:1.7'>"
            f"<h1>{'✅ 授权成功' if ok else '❌ 授权失败'}</h1><p>{message}</p>"
            "<p>可以关闭此页面回到 WorkBuddy。</p></body></html>"
        )
        self.send_response(200 if ok else 400)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(html.encode("utf-8"))

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path != "/callback":
            self.send_response(404)
            self.end_headers()
            return
        qs = parse_qs(parsed.query)
        code = qs.get("code", [""])[0]
        state = qs.get("state", [""])[0]
        if state != STATE:
            RESULT.update(ok=False, error=f"state 不匹配: {state!r}")
            self._respond(False, f"state 不匹配（{state!r}），请重新打开授权链接")
        elif not code:
            RESULT.update(ok=False, error="回调中没有 code")
            self._respond(False, "回调中没有授权码，请重新授权")
        else:
            try:
                exchange(code)
                RESULT.update(ok=True)
                self._respond(True, "凭证已自动保存，多维表格可写。")
            except Exception as exc:
                RESULT.update(ok=False, error=str(exc))
                self._respond(False, f"凭证处理失败：{exc}")
        threading.Thread(target=self.server.shutdown, daemon=True).start()

    def log_message(self, fmt, *args):
        pass


def main():
    cfg = load_cfg()
    url = auth_url(cfg)
    print("=" * 70)
    print("请在飞书开放平台 → 应用 → 安全设置 → 重定向 URL 中确认已添加：")
    print(f"  {REDIRECT_URI}")
    print("=" * 70)
    print("即将打开浏览器授权页；如果没自动打开，请复制下面链接到浏览器：")
    print(url)
    print("=" * 70)
    try:
        webbrowser.open(url)
    except Exception:
        pass

    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    server.serve_forever()
    server.server_close()
    if RESULT.get("ok"):
        print("[OK] 飞书用户凭证已更新，多维表格可写。")
        return 0
    print(f"[FAIL] 授权未完成：{RESULT.get('error', '未知原因')}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())

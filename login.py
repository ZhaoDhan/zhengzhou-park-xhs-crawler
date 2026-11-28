"""Open a visible browser, wait for QR-code login, and persist the session."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from DrissionPage import ChromiumOptions, ChromiumPage

PROFILE_DIR = str(Path("xhs_profile").resolve())
COOKIE_FILE = str(Path("cookies.json").resolve())
LOGIN_TIMEOUT = 300  # seconds


def main() -> int:
    options = ChromiumOptions()
    options.set_user_data_path(PROFILE_DIR)
    options.set_argument("--disable-blink-features=AutomationControlled")
    proxy = (os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
             or os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy", ""))
    if proxy:
        options.set_argument(f"--proxy-server={proxy}")

    page = ChromiumPage(options)
    print("已打开小红书页面，请在浏览器窗口中扫码登录…", flush=True)
    try:
        page.get("https://www.xiaohongshu.com/explore", timeout=60)
    except Exception as exc:  # noqa: BLE001
        print(f"打开页面失败：{exc}", flush=True)

    deadline = time.time() + LOGIN_TIMEOUT
    while time.time() < deadline:
        time.sleep(2)
        try:
            cookies = page.cookies()
        except Exception:  # noqa: BLE001
            continue
        names = {cookie.get("name") for cookie in cookies if isinstance(cookie, dict)}
        if "web_session" in names or "xsecappid" in names and "a1" in names:
            with open(COOKIE_FILE, "w", encoding="utf-8") as handle:
                json.dump(cookies, handle, ensure_ascii=False, indent=2)
            print("LOGIN_OK", flush=True)
            print(f"会话已保存到 {COOKIE_FILE}，用户目录 {PROFILE_DIR}", flush=True)
            return 0
        print("等待登录…", flush=True)

    print("LOGIN_TIMEOUT：5 分钟内未检测到登录", flush=True)
    return 1


if __name__ == "__main__":
    sys.exit(main())

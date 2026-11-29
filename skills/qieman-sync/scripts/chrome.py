"""用已安装的 Google Chrome 读取且慢返回给当前账号的 JSON 页面。"""

import json
import shutil
import subprocess
import sys
from html.parser import HTMLParser

from archive import AUTHOR_ID, PAGE_SIZE, SITE, page_url


AUTHOR_URL = f"{SITE}/content/user-space?contentTab=1&spaceUserId={AUTHOR_ID}&tabKey=content"


class ChromeJSON(HTMLParser):
    """Chrome 用 pre 展示 JSON。只取其中的文本，让 HTMLParser 还原转义字符。"""

    def __init__(self):
        super().__init__()
        self.in_pre = False
        self.text = []

    def handle_starttag(self, tag, attrs):
        if tag == "pre":
            self.in_pre = True

    def handle_endtag(self, tag):
        if tag == "pre":
            self.in_pre = False

    def handle_data(self, data):
        if self.in_pre:
            self.text.append(data)


def chrome_command(binary, profile):
    if not binary:
        binary = ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
                  if sys.platform == "darwin" else "google-chrome")
    executable = shutil.which(binary)
    if executable is None:
        raise ValueError("找不到 Google Chrome，请将 CHROME_BIN 设为 Chrome 可执行文件的路径。")
    profile.mkdir(parents=True, exist_ok=True, mode=0o700)
    return [executable, "--no-first-run", "--no-default-browser-check", f"--user-data-dir={profile}"]


def read_page(command, number):
    try:
        result = subprocess.run([*command, "--headless", "--dump-dom", page_url(number, PAGE_SIZE)],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=75)
    except subprocess.TimeoutExpired as error:
        raise ValueError(f"Chrome 读取且慢第 {number} 页超时，请检查网络。") from error
    if result.returncode:
        raise ValueError(f"Chrome 读取第 {number} 页失败（退出码 {result.returncode}），请确认采集用 Chrome 已退出。")
    document = ChromeJSON()
    document.feed(result.stdout.decode("utf-8"))
    document.close()
    try:
        rows = json.loads("".join(document.text))
    except json.JSONDecodeError as error:
        raise ValueError(f"第 {number} 页未显示且慢帖子列表，请运行 --login 检查登录和网络，再退出采集用 Chrome。") from error
    if not isinstance(rows, list):
        raise ValueError(f"且慢第 {number} 页没有返回帖子列表，请在 Chrome 确认账号可读原帖。")
    return rows

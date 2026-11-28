"""Browser channel: mimic Xiaohongshu search and read notes plus A/B comments."""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, List, Optional, Sequence
from urllib.parse import quote

from config import Config
from models import Comment, Note
from utils import (
    clean_text,
    dedupe_notes,
    delay,
    extract_list,
    extract_note_id,
    extract_token,
    normalize_comment,
    normalize_note,
    parse_count,
    pick,
)

SEARCH_URL = "https://www.xiaohongshu.com/search_result?keyword={keyword}&source=web_explore_feed"
NOTE_URL = "https://www.xiaohongshu.com/explore/{note_id}"
SEARCH_APIS = ("api/sns/web/v1/search/notes", "search/notes", "fe_api/burdock/search")
FEED_APIS = ("api/sns/web/v1/feed", "api/sns/web/v1/note", "fe_api/burdock/v2/note")
COMMENT_APIS = ("comment/page", "comment/sub/page", "burdock/v2/comments")
SAFETY_WORDS = ("安全验证", "访问频繁", "验证码", "滑动验证", "异常请求", "请稍后重试", "操作频繁")


class SafetyLimitError(RuntimeError):
    """Raised when Xiaohongshu shows an anti-bot challenge."""


class LoginRequiredError(RuntimeError):
    """Raised when the search page redirects to the Xiaohongshu login wall."""


class BrowserCrawler:
    def __init__(self, config: Config, logger: Optional[logging.Logger] = None):
        self.config = config
        self.log = logger or logging.getLogger(__name__)
        self.page = None
        self._safety_hits = 0
        self._open_browser()

    # ------------------------------------------------------------------ setup

    def _open_browser(self) -> None:
        try:
            from DrissionPage import ChromiumOptions, ChromiumPage
        except ImportError as exc:
            raise RuntimeError("请先安装 DrissionPage：pip install -r requirements.txt") from exc

        options = ChromiumOptions()
        if self.config.browser_path:
            options.set_paths(browser_path=self.config.browser_path)
        if self.config.user_data_dir:
            options.set_user_data_path(self.config.user_data_dir)
        if self.config.headless:
            options.headless(True)
        options.set_argument("--disable-blink-features=AutomationControlled")
        options.set_argument("--disable-gpu")
        proxy = (os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
                 or os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy", ""))
        if proxy:
            options.set_argument(f"--proxy-server={proxy}")
        self.page = ChromiumPage(options)
        if self.config.login_required:
            self.log.info("请在浏览器中完成小红书登录，完成后按回车继续…")
            self.page.get("https://www.xiaohongshu.com/explore")
            input()

    def close(self) -> None:
        if self.page is not None:
            try:
                self.page.quit()
            except Exception:  # noqa: BLE001 - best effort cleanup
                pass
            self.page = None

    # --------------------------------------------------------------- utilities

    def _check_safety(self) -> None:
        try:
            body = self.page.ele("tag:body")
            text = body.text[:5000] if body else self.page.html[:5000]
        except Exception:  # noqa: BLE001
            try:
                text = self.page.html[:5000]
            except Exception:  # noqa: BLE001
                return
        current_url = str(getattr(self.page, "url", "") or "")
        if "website-login" in current_url or "login?" in current_url:
            raise LoginRequiredError("小红书要求登录，请配置 login_required 后扫码登录")
        for word in SAFETY_WORDS:
            if word in text:
                self._safety_hits += 1
                raise SafetyLimitError(f"检测到安全限制（{word}），需要暂停")

    def _guard(self, action: str, func):
        """Run a browser action with cooldown and retries on anti-bot blocks."""
        for attempt in range(self.config.max_retries + 1):
            try:
                return func()
            except SafetyLimitError as exc:
                if attempt >= self.config.max_retries:
                    raise
                self.log.warning("%s 触发风控：%s，暂停 %.0f 秒后重试", action, exc,
                                 self.config.cooldown_seconds)
                delay(self.config.cooldown_seconds, self.config.cooldown_seconds + 5)
        return None

    def _listen_packets(self, patterns: Sequence[str], timeout: float = 4.0) -> List[Any]:
        packets: List[Any] = []
        try:
            self.page.listen.start(list(patterns))
        except Exception as exc:  # noqa: BLE001
            self.log.debug("监听启动失败：%s", exc)
            return packets
        deadline_packets = 8
        for _ in range(deadline_packets):
            try:
                packet = self.page.listen.wait(timeout=timeout)
            except Exception:  # noqa: BLE001 - timeout is expected between packets
                break
            if packet is None or isinstance(packet, bool) or not hasattr(packet, "response"):
                break
            packets.append(packet)
        try:
            self.page.listen.stop()
        except Exception:  # noqa: BLE001
            pass
        return packets

    @staticmethod
    def _packet_json(packet: Any) -> Any:
        try:
            return packet.response.body
        except Exception:  # noqa: BLE001
            return None

    # ------------------------------------------------------------------ search

    def search(self, keyword: str, limit: int = 20) -> List[Note]:
        """Search a keyword, auto-scroll the feed and collect de-duplicated links."""
        url = SEARCH_URL.format(keyword=quote(keyword))
        self.log.info("搜索关键词：%s", keyword)

        def navigate() -> List[Note]:
            self.page.get(url, timeout=30)
            self._check_safety()
            notes: List[Note] = []
            for round_index in range(self.config.scroll_rounds):
                self.page.scroll.down(self.config.scroll_pixels)
                delay(0.4, 0.9)
                self._check_safety()
                packets = self._listen_packets(SEARCH_APIS, timeout=2.0)
                for packet in packets:
                    notes.extend(self._notes_from_payload(self._packet_json(packet)))
                notes.extend(self._notes_from_dom())
                notes = dedupe_notes(notes)
                if limit and len(notes) >= max(limit, 40):
                    break
                if round_index % 2 == 1:
                    delay(self.config.delay_min, self.config.delay_max)
            self.log.info("关键词 %s 收集到 %d 条笔记链接", keyword, len(notes))
            return notes[:limit] if limit else notes

        return self._guard(f"搜索[{keyword}]", navigate) or []

    def _notes_from_payload(self, payload: Any) -> List[Note]:
        notes: List[Note] = []
        for item in extract_list(payload):
            note = normalize_note(item, "browser")
            if note.note_id:
                notes.append(note)
        return notes

    def _notes_from_dom(self) -> List[Note]:
        notes: List[Note] = []
        try:
            elements = self.page.eles('css:a[href^="/explore/"],a[href^="/discovery/item/"]')
        except Exception:  # noqa: BLE001
            return notes
        for element in elements:
            try:
                href = element.attr("href")
            except Exception:  # noqa: BLE001
                continue
            note_id = extract_note_id(href)
            if not note_id:
                continue
            token = extract_token(href)
            url = f"https://www.xiaohongshu.com/explore/{note_id}"
            if token:
                url += f"?xsec_token={token}&xsec_source=pc_search"
            notes.append(Note(note_id=note_id, url=url, token=token, source="browser"))
        return notes

    # ------------------------------------------------------------------ detail

    def detail(self, note: Note) -> Note:
        """Open a note and read its metadata from the feed API or the DOM."""
        def navigate() -> Note:
            self.page.get(note.detail_url, timeout=30)
            self._check_safety()
            delay(self.config.delay_min, self.config.delay_max)
            for packet in self._listen_packets(FEED_APIS, timeout=3.0):
                payload = self._packet_json(packet)
                cards = extract_list(payload)
                if not cards:
                    cards = [pick(payload, "data", default={})]
                for card in cards:
                    update = normalize_note(card, "browser")
                    if update.note_id and update.note_id != note.note_id:
                        continue
                    for field_name in ("title", "content", "publish_time", "likes",
                                       "collects", "comments", "author", "author_id"):
                        value = getattr(update, field_name)
                        if value:
                            setattr(note, field_name, value)
            self._detail_from_dom(note)
            note.source = "browser"
            return note

        return self._guard(f"笔记详情[{note.note_id}]", navigate) or note

    def _detail_from_dom(self, note: Note) -> None:
        try:
            if not note.title:
                title = self.page.ele("css:#detail-title,css:.title")
                if title:
                    note.title = clean_text(title.text)
            if not note.content:
                desc = self.page.ele("css:#detail-desc,css:.desc")
                if desc:
                    note.content = clean_text(desc.text)
            if not note.publish_time:
                date = self.page.ele("css:.bottom-container .date,css:.publish-date")
                if date:
                    note.publish_time = clean_text(date.text)
        except Exception:  # noqa: BLE001
            return

    # ---------------------------------------------------------------- comments

    def comments(self, note: Note) -> List[Comment]:
        """Collect level-1 comments and expand every 'reply' thread for level-2."""
        def navigate() -> List[Comment]:
            self.page.get(note.detail_url, timeout=30)
            self._check_safety()
            delay(self.config.delay_min, self.config.delay_max)
            collected: List[Comment] = []
            for round_index in range(max(3, self.config.scroll_rounds)):
                self.page.scroll.down(self.config.scroll_pixels)
                delay(0.5, 1.1)
                self._check_safety()
                for packet in self._listen_packets(COMMENT_APIS, timeout=2.0):
                    payload = self._packet_json(packet)
                    path = str(getattr(packet, "url", "") or "")
                    level = 2 if "sub/page" in path or "sub_comment" in path else 1
                    for item in extract_list(payload):
                        comment = normalize_comment(item, level)
                        if comment:
                            collected.append(comment)
                self._click_reply_buttons()
            return self._merge_comments(collected)

        return self._guard(f"评论[{note.note_id}]", navigate) or []

    def _click_reply_buttons(self) -> None:
        """Expand '展开回复 / 更多回复' so the sub-comment API is triggered."""
        for label in ("展开回复", "更多回复", "查看全部回复"):
            try:
                elements = self.page.eles(f"text:{label}")
            except Exception:  # noqa: BLE001
                continue
            for element in elements[:10]:
                try:
                    element.click()
                    delay(0.3, 0.7)
                except Exception:  # noqa: BLE001
                    continue

    @staticmethod
    def _merge_comments(comments: List[Comment]) -> List[Comment]:
        unique: Dict[str, Comment] = {}
        for comment in comments:
            key = comment.comment_id or f"{comment.author}:{comment.content}"
            if not key:
                continue
            existing = unique.get(key)
            if existing is None:
                unique[key] = comment
                continue
            if comment.level == 2 and existing.level == 1:
                existing.sub_comments.append(comment)
            elif not existing.content:
                unique[key] = comment
        return list(unique.values())

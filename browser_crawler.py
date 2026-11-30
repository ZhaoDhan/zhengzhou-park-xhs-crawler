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
    parse_time,
    pick,
)

SEARCH_URL = "https://www.xiaohongshu.com/search_result?keyword={keyword}&source=web_explore_feed"
NOTE_URL = "https://www.xiaohongshu.com/explore/{note_id}"
SEARCH_APIS = ("api/sns/web/v1/search/notes", "search/notes", "fe_api/burdock/search")
FEED_APIS = ("api/sns/web/v1/feed", "api/sns/web/v1/note", "fe_api/burdock/v2/note")
COMMENT_APIS = ("comment/page", "comment/sub/page", "burdock/v2/comments")
SAFETY_WORDS = (
    "安全验证", "访问频繁", "验证码", "滑动验证", "异常请求", "请稍后重试",
    "操作频繁", "安全限制", "检测到异常访问", "300013", "本次访问已被限制",
)


class SafetyLimitError(RuntimeError):
    """Raised when Xiaohongshu shows an anti-bot challenge."""


class LoginRequiredError(RuntimeError):
    """Raised when the search page redirects to the Xiaohongshu login wall."""


def is_disconnect(exc: Exception) -> bool:
    """Detect DrissionPage's 'connection lost' style errors."""
    text = str(exc)
    return "连接已断开" in text or "Target closed" in text or "Browser closed" in text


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
        # The same website-login/error page is used for BOTH "not logged in"
        # and "rate-limited". Check the body first: a real login wall asks for
        # QR login, while a block shows 安全限制 / 300013. Misclassifying a
        # block as a login failure would skip every note in the batch.
        blocked = next((word for word in SAFETY_WORDS if word in text), None)
        if blocked:
            self._safety_hits += 1
            raise SafetyLimitError(f"检测到安全限制（{blocked}），需要暂停")

        current_url = str(getattr(self.page, "url", "") or "")
        if "website-login" in current_url or "login?" in current_url:
            raise LoginRequiredError("小红书要求登录，请配置 login_required 后扫码登录")

    def _guard(self, action: str, func):
        """Run a browser action, recovering from anti-bot blocks and disconnects."""
        for attempt in range(self.config.max_retries + 1):
            try:
                return func()
            except LoginRequiredError:
                raise
            except SafetyLimitError as exc:
                if attempt >= self.config.max_retries:
                    raise
                # Escalate cooldown: repeated blocks need a longer rest.
                cooldown = self.config.cooldown_seconds * (2 ** attempt)
                self.log.warning("%s 触发风控：%s，暂停 %.0f 秒后重试", action, exc, cooldown)
                delay(cooldown, cooldown + 5)
            except Exception as exc:  # noqa: BLE001 - reconnect on browser death
                if not is_disconnect(exc) or attempt >= self.config.max_retries:
                    raise
                self.log.warning("%s 浏览器连接断开，重开后重试（%d/%d）",
                                 action, attempt + 1, self.config.max_retries)
                try:
                    self.close()
                except Exception:  # noqa: BLE001
                    pass
                delay(3, 6)
                self._open_browser()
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
                # DOM links carry xsec_token; keep them ahead of API-only records.
                notes.extend(self._notes_from_dom())
                for packet in packets:
                    notes.extend(self._notes_from_payload(self._packet_json(packet)))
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
            elements = self.page.eles(
                'css:a[href^="/search_result/"],a[href^="/explore/"],a[href^="/discovery/item/"]'
            )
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

    def _first_text(self, *selectors: str) -> str:
        for selector in selectors:
            try:
                element = self.page.ele(f"css:{selector}")
            except Exception:  # noqa: BLE001
                continue
            if element:
                text = clean_text(element.text)
                if text:
                    return text
        return ""

    def _detail_from_dom(self, note: Note) -> None:
        try:
            if not note.title:
                note.title = self._first_text("#detail-title", ".note-content .title")
            if not note.content:
                note.content = self._first_text("#detail-desc", ".desc", ".note-content")
            if not note.publish_time:
                raw_date = self._first_text(".bottom-container .date", ".publish-date", ".info .date")
                note.publish_time = parse_time(raw_date)

            # Interaction counts live in the note footer, not in the feed API.
            # Clicking like/collect would mutate state, so read text only.
            if not note.likes:
                counts = self.page.eles("css:.like-wrapper .count")
                if counts:
                    note.likes = parse_count(counts[0].text)
            if not note.collects:
                counts = self.page.eles("css:.collect-wrapper .count")
                if counts:
                    note.collects = parse_count(counts[0].text)
            if not note.comments:
                total = self._first_text(".comments-container .total")
                note.comments = parse_count(total)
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
                collected.extend(self._comments_from_dom())
            return self._merge_comments(collected)

        return self._guard(f"评论[{note.note_id}]", navigate) or []

    def _click_reply_buttons(self) -> None:
        """Expand '展开 N 条回复 / 更多回复' to trigger the sub-comment API."""
        try:
            elements = self.page.eles("text:展开")
        except Exception:  # noqa: BLE001
            return
        for element in elements[:15]:
            try:
                if "回复" not in element.text:
                    continue
                element.click()
                delay(0.3, 0.7)
            except Exception:  # noqa: BLE001
                continue

    def _comments_from_dom(self) -> List[Comment]:
        """Parse rendered comment cards as a fallback when the API is not emitted."""
        result: List[Comment] = []
        try:
            items = self.page.eles("css:.comment-item")
        except Exception:  # noqa: BLE001
            return result
        for item in items:
            try:
                comment_id = (item.attr("id") or "").replace("comment-", "")
                classes = item.attr("class") or ""
                level = 2 if "comment-item-sub" in classes else 1
                author_el = item.ele("css:a.name")
                author = clean_text(author_el.text) if author_el else ""
                user_el = item.ele("css:a[data-user-id]")
                author_id = user_el.attr("data-user-id") if user_el else ""
                content_el = item.ele("css:.content .note-text")
                content = clean_text(content_el.text) if content_el else ""
                date_el = item.ele("css:.info .date")
                time_text = ""
                ip_text = ""
                if date_el:
                    spans = date_el.eles("css:span")
                    if spans:
                        time_text = clean_text(spans[0].text)
                    location = date_el.ele("css:.location")
                    ip_text = clean_text(location.text) if location else ""
                like_el = item.ele("css:.interactions .like .count")
                likes = parse_count(like_el.text) if like_el else 0
                parent_id = ""
                if level == 2:
                    parent = item.parent()
                    for _ in range(5):
                        if parent is None:
                            break
                        parent_classes = parent.attr("class") or ""
                        if "comment-item" in parent_classes and "comment-item-sub" not in parent_classes:
                            parent_id = (parent.attr("id") or "").replace("comment-", "")
                            break
                        parent = parent.parent()
                if not content and (author or ip_text):
                    content = "[图片或表情评论]"
                comment = Comment(
                    comment_id=comment_id,
                    parent_id=parent_id,
                    level=level,
                    author=author,
                    author_id=author_id or "",
                    time=parse_time(time_text),
                    ip=ip_text,
                    content=content,
                    likes=likes,
                )
                if comment.comment_id or comment.content:
                    result.append(comment)
            except Exception:  # noqa: BLE001 - skip malformed cards
                continue
        return result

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

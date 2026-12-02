"""Data models shared by the search, fetch and export stages."""

from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class Park:
    """One row from the Amap park sample workbook."""

    row: int
    seq: str
    name: str
    district: str = ""
    address: str = ""
    keyword_override: str = ""

    @property
    def keyword(self) -> str:
        """A more specific search term avoids collisions for generic park names."""
        if self.keyword_override:
            return self.keyword_override
        if self.district and self.name in GENERIC_NAMES:
            return f"{self.district}{self.name}"
        return self.name


GENERIC_NAMES = {
    "文化公园", "人民广场", "滨河公园", "序园", "儿童公园",
    "月季公园", "绿城公园", "五一公园", "科学公园", "森林",
}


@dataclass
class Note:
    note_id: str = ""
    title: str = ""
    content: str = ""
    publish_time: str = ""
    likes: int = 0
    collects: int = 0
    comments: int = 0
    url: str = ""
    author: str = ""
    author_id: str = ""
    token: str = ""
    source: str = ""
    comments_data: List["Comment"] = field(default_factory=list)

    @property
    def detail_url(self) -> str:
        url = self.url or f"https://www.xiaohongshu.com/explore/{self.note_id}"
        if self.token and "xsec_token=" not in url:
            separator = "&" if "?" in url else "?"
            url += f"{separator}xsec_token={self.token}&xsec_source=pc_search"
        return url


@dataclass
class Comment:
    comment_id: str = ""
    parent_id: str = ""
    level: int = 1
    author: str = ""
    author_id: str = ""
    time: str = ""
    ip: str = ""
    content: str = ""
    likes: int = 0
    sub_comments: List["Comment"] = field(default_factory=list)

    def flatten(self) -> List["Comment"]:
        """Return this comment followed by its nested replies."""
        result = [self]
        for child in self.sub_comments:
            child.level = 2
            child.parent_id = child.parent_id or self.comment_id
            result.extend(child.flatten())
        return result

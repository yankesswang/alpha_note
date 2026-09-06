"""頻道 label —— 筆記 frontmatter 的 channel property 與 #頻道/xxx nested tag。

檔案本來就已經按頻道分資料夾（影片筆記/<頻道>/、Podcast/<節目>/notes/），但
frontmatter 只有 source:，Obsidian 的 tag pane / graph / Bases 都抓不到頻道這個
維度。這裡補上 channel property + nested tag。

Obsidian 的 tag 不能含空白，也不吃 , & ' " 這類標點，而頻道名幾乎都有：
「No Priors AI, Machine Learning, Tech, & Startups」「Lenny's Podcast」
「Cognitive Revolution "How AI Changes Everything"」。channel_tag() 把名稱壓成
安全 slug；YouTube pipeline、Podcast pipeline、回填腳本共用這一份，同一個頻道
才不會在 vault 裡長出兩種寫法的 tag。
"""

from __future__ import annotations

import re

TAG_ROOT = "頻道"
UNKNOWN = "未分類"

# 撇號直接吃掉（Lenny's → Lennys），其餘非 \w 的字元一律折成 -
_APOSTROPHE = re.compile(r"[’'`]")
_NON_TAG = re.compile(r"[^\w-]+", re.UNICODE)
# 檔名／資料夾名不能有的字元（跟 generate_note.py 既有的規則一致）
_UNSAFE_PATH = re.compile(r'[/\\:*?"<>|]')


def channel_slug(name: str) -> str:
    """頻道名 → tag slug（不含 頻道/ 前綴）。"""
    slug = _APOSTROPHE.sub("", (name or "").strip())
    slug = _NON_TAG.sub("-", slug)
    slug = re.sub(r"-{2,}", "-", slug).strip("-")
    return slug or UNKNOWN


def channel_tag(name: str) -> str:
    """頻道名 → Obsidian nested tag，例如 頻道/AI-Engineer。"""
    return f"{TAG_ROOT}/{channel_slug(name)}"


def channel_folder(name: str) -> str:
    """頻道名 → 資料夾名（去掉檔案系統不接受的字元）。"""
    folder = _UNSAFE_PATH.sub(" ", (name or "").strip())
    folder = re.sub(r"\s+", " ", folder).strip()
    return folder or UNKNOWN

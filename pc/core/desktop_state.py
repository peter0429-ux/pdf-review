"""桌面复习卡的「状态」层：从牌组目录攒池子、记窗口位置。

分成两层是刻意的：

- `core/rotation.py` 只管数学（这一刻该看第几轮），纯函数、不碰磁盘，
  所以能用固定向量验证它和 Swift 算得一模一样。
- 这个模块管「现实世界」：牌组放在哪个目录、哪些卡能进池子、窗口拖到
  哪儿了要不要记住。它会读文件，但**绝不碰 tkinter** —— 界面崩了不该
  影响状态能存下来，反之亦然。

池子里的卡片 id 由题面派生（`stable_card_id`），不是随机 UUID。这样重新
生成一份牌组时，同一道题的 id 不变：收藏不会丢，「这张刚看过」的判断
也不会因为重跑一次分析就失效。
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from dataclasses import dataclass
from typing import Iterable, Optional

from . import project, rotation

#: 桌面窗口位置的存放文件名，放在应用数据目录（不是牌组目录）。
DESKTOP_STATE_FILE_NAME = "desktop-window.json"

#: 洗牌种子。池子内容变了就换新种子，否则新加的卡永远排在后半段。
#: 用固定前缀 + 卡片数量：数量变了说明池子变了，这一步足够便宜也足够准。
SALT_PREFIX = "desktop-wheel"


def stable_card_id(question: str) -> str:
    """由题面文本派生稳定 id（UUID 形状的字符串）。

    算法与 `scripts/build_seed_cache.py` 的 `stable_uuid` 一致：md5 摘要
    改写成 RFC 4122 v5 的样子。用 md5 不是为了安全，只是为了「同一段文字
    永远得到同一个 id」，任何稳定哈希都行 —— 与种子牌组保持同一套写法，
    是为了将来两边的 id 能对上。
    """
    digest = bytearray(hashlib.md5(question.encode("utf-8")).digest())
    digest[6] = (digest[6] & 0x0F) | 0x50
    digest[8] = (digest[8] & 0x3F) | 0x80
    return str(uuid.UUID(bytes=bytes(digest)))


def build_pool(
    *,
    cards: Iterable[rotation.RotationCard],
    interval_hours: float,
    cards_per_slot: int,
    signatures: Iterable[str] = (),
) -> rotation.RotationPool:
    """把一批卡装成轮换池。

    `signatures` 是参与本次轮换的牌组指纹（例如「牌组名 + 卡片数」）。
    它们一起决定洗牌种子：删掉一个牌组、或者某个牌组重新生成了卡片，
    种子就变，顺序随之重排。不这么做的话，新内容会一直排在老内容后面，
    用户要等一整圈才能看到新卡。
    """
    pooled = list(cards)
    salt = "|".join([SALT_PREFIX, *sorted(signatures)])
    return rotation.RotationPool(
        cards=pooled,
        interval_hours=interval_hours,
        cards_per_slot=cards_per_slot,
        order_salt=salt,
    )


def collect_cards(
    store: Optional[project.DeckStore] = None,
    *,
    limit_decks: Optional[int] = None,
) -> tuple[list[rotation.RotationCard], list[str]]:
    """从牌组目录读出所有能轮换的卡片。

    返回 `(卡片列表, 牌组指纹列表)`。指纹交给 `build_pool` 当洗牌种子的一部分。

    读不动某个牌组就跳过它，而不是整个失败：桌面窗是常驻的，一份坏掉的
    牌组文件不该让整张卡窗变空白。跳过的数量由调用方决定要不要提示 ——
    这里只保证「能读的都读出来」。
    """
    deck_store = store if store is not None else project.DeckStore()
    cards: list[rotation.RotationCard] = []
    signatures: list[str] = []

    try:
        entries = deck_store.list()
    except OSError:
        return cards, signatures

    if limit_decks is not None:
        entries = entries[: max(0, limit_decks)]

    for entry in entries:
        try:
            document, meta = deck_store.load(entry.folder)
        except (OSError, ValueError, KeyError):
            continue
        if not document.cards:
            continue

        deck_title = document.deck.title or meta.title or entry.folder
        for card in document.cards:
            if not card.question or not card.answer:
                continue
            cards.append(
                rotation.RotationCard(
                    id=stable_card_id(card.question),
                    deck_title=deck_title,
                    question=card.question,
                    answer=card.answer,
                    detail=card.detail or None,
                    # `Card.tags` 是 Optional：不写标签时是 None 而不是空列表，
                    # 直接 tuple() 会炸。
                    tags=tuple(card.tags or ()),
                    source_page=card.source_page,
                )
            )
        signatures.append(f"{entry.folder}:{len(document.cards)}")

    return cards, signatures


# ---------------------------------------------------------------------------
# 窗口位置
# ---------------------------------------------------------------------------


@dataclass
class DesktopWindowState:
    """桌面卡窗上次摆在哪儿。`None` 表示还没摆过，由界面自己选个位置。"""

    x: Optional[int] = None
    y: Optional[int] = None

    def is_set(self) -> bool:
        return self.x is not None and self.y is not None


def state_path() -> str:
    """位置文件放应用数据目录 —— 便携模式下就是程序目录旁边。"""
    return os.path.join(settings_dir(), DESKTOP_STATE_FILE_NAME)


def settings_dir() -> str:
    """与 `settings.json` 同目录，复用 `settings.app_data_dir()` 的判断。"""
    from . import settings as settings_mod

    directory = settings_mod.app_data_dir()
    try:
        os.makedirs(directory, exist_ok=True)
    except OSError:
        pass
    return directory


def load_window_state() -> DesktopWindowState:
    """读位置。文件不存在、内容坏了、坐标不是整数，一律当作「没摆过」。"""
    try:
        with open(state_path(), "r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError):
        return DesktopWindowState()

    if not isinstance(payload, dict):
        return DesktopWindowState()

    x = _safe_int(payload.get("x"))
    y = _safe_int(payload.get("y"))
    if x is None or y is None:
        return DesktopWindowState()
    return DesktopWindowState(x=x, y=y)


def save_window_state(state: DesktopWindowState) -> None:
    """记下位置。先写临时文件再替换，写到一半断电也不会留下半个 JSON。

    保存失败不抛异常：拖一下窗口而已，磁盘满了不该弹错误框打断用户。
    """
    if not state.is_set():
        return
    payload = {"x": int(state.x), "y": int(state.y)}
    path = state_path()
    temp = path + ".tmp"
    try:
        with open(temp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(temp, path)
    except OSError:
        try:
            os.remove(temp)
        except OSError:
            pass


def _safe_int(value: object) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None

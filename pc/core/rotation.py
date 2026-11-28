"""轮换数学：哪一刻该显示哪张卡。

这份代码是 iOS 侧 `Shared/Core/RotationScheduler.swift` 的**逐位移植**，
不是「参考它的思路重写一遍」。槽位公式写在 `docs/architecture.md` 3.2 节，
是设计红线：

    slotIndex(t) = floor((t - epoch) / (intervalHours * 3600)) + manualOffset

为什么必须逐位一致：同一个 `epoch`、同一份 `orderSalt`、同样的间隔，手机
和电脑应该在同一时刻算出同一张卡。差一个取整方向、差一次洗牌的循环顺序，
两边的卡片顺序就会整个错开——而且错开之后没有任何表象能提示「这里出错了」，
只会让人觉得「轮换怎么有点乱」。

三个不能动的地方：

1. `epoch` 是**固定常量**，不是「第一次启动的时间」。取启动时间的话，每台
   机器槽位不同、重装之后还会跳变，轮换就退化成随机换。
2. 洗牌是**确定性**的：FNV-1a 哈希当种子、SplitMix64 出随机数、从后往前的
   Fisher–Yates。不能用 `random.shuffle`：它的实现随 Python 版本变，而且
   不保证跨语言一致。
3. 所有算术都在 64 位无符号整数上回绕（Swift 的 `&+` / `&*`）。Python 的
   大整数不会自动回绕，必须手动 `& MASK64`，否则哈希与随机数序列全不一样。

这个模块**不碰文件、不碰界面**，只吃「时刻 + 池子」吐「槽位」。桌面上那张
卡窗、以后的托盘图标、命令行 `--rotation` 都能直接复用。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional, Sequence

#: 64 位无符号整数的掩码。Swift 的 `&+` / `&*` 等价于「算完取低 64 位」。
MASK64 = 0xFFFF_FFFF_FFFF_FFFF

#: FNV-1a 64 位的初始值与质数。
_FNV_OFFSET_BASIS = 0xCBF2_9CE4_8422_2325
_FNV_PRIME = 0x0000_0100_0000_01B3

#: SplitMix64 的黄金分割增量。
_SPLITMIX_GOLDEN = 0x9E37_79B9_7F4A_7C15
_SPLITMIX_MIX1 = 0xBF58_476D_1CE4_E5B9
_SPLITMIX_MIX2 = 0x94D0_49BB_1331_11EB

#: 轮换间隔的合法区间（小时）。与 `RotationCache.applySettings` 一致。
MIN_INTERVAL_HOURS = 0.25
MAX_INTERVAL_HOURS = 24.0
DEFAULT_INTERVAL_HOURS = 3.0

#: 一轮显示几张的合法区间。与 iOS 小组件一致。
MIN_CARDS_PER_SLOT = 1
MAX_CARDS_PER_SLOT = 10

#: 种子牌组用的固定起点（2026-01-01T00:00:00Z，POSIX 秒）。
#: 刻意与 `scripts/build_seed_cache.py` 的 `EPOCH` 取同一个值：这样电脑上
#: 第一次装上就能和手机上的种子轮换对上，用户不会觉得「两边节奏不一样」。
DEFAULT_EPOCH = 1_767_225_600.0


@dataclass(frozen=True)
class RotationCard:
    """轮换池里的一张卡 —— 只含显示需要的字段。

    不直接复用 `cards.Card`：那个是「文件格式」的模型，带 schema 版本、
    可选的 difficulty/importance 之类；轮换只关心「显示什么、属于哪个牌组」。
    两层分开之后，以后给轮换池加「只轮某些牌组」这类过滤不会污染格式层。

    `id` 由题面文本派生（见 `desktop_state.stable_card_id`），不是随机
    UUID：重新生成牌组时同一道题的 id 不变，收藏与「刚看过」的判断才不会丢。
    """

    id: str
    deck_title: str
    question: str
    answer: str
    detail: Optional[str] = None
    tags: tuple[str, ...] = ()
    source_page: Optional[int] = None


@dataclass
class RotationPool:
    """当前可轮换的全部卡片，加上决定顺序的几个参数。

    对应 Swift 的 `RotationCache`，但只保留调度要用的部分：那边还要
    `generatedAt` / `signature` / `decks` 快照，是给小组件读 JSON 用的，
    电脑上每次都从牌组目录现读，不需要另存一份快照。
    """

    cards: list[RotationCard] = field(default_factory=list)
    #: 槽位的零点，POSIX 秒（UTC）。必须是固定常量，见模块开头第 1 条。
    epoch: float = DEFAULT_EPOCH
    interval_hours: float = DEFAULT_INTERVAL_HOURS
    cards_per_slot: int = 1
    #: 洗牌种子。池子变了就要换一个，否则新加的卡会一直排在后面。
    order_salt: str = ""
    #: 手动往前翻了几轮。右键「换一张」把它 +1，于是立刻跳到下一轮。
    manual_offset: int = 0

    def __post_init__(self) -> None:
        self.cards_per_slot = _clamp_int(
            self.cards_per_slot, MIN_CARDS_PER_SLOT, MAX_CARDS_PER_SLOT, 1
        )
        if not math.isfinite(self.interval_hours):
            self.interval_hours = DEFAULT_INTERVAL_HOURS


@dataclass(frozen=True)
class RotationSlot:
    """一轮。`start` 是这一轮开始的时刻（POSIX 秒）。"""

    index: int
    start: float
    cards: tuple[RotationCard, ...]


# ---------------------------------------------------------------------------
# 基础算法
# ---------------------------------------------------------------------------


def fnv1a(text: str) -> int:
    """64 位 FNV-1a。Swift 侧按 UTF-8 字节遍历，这里保持一致。"""
    digest = _FNV_OFFSET_BASIS
    for byte in text.encode("utf-8"):
        digest ^= byte
        digest = (digest * _FNV_PRIME) & MASK64
    return digest


class SplitMix64:
    """SplitMix64。算法与常量逐位照抄 Swift 侧的同名结构。

    自己实现而不是用 `random.Random`：后者是 Mersenne Twister，出的是
    53 位浮点，跟 Swift 的 64 位整数序列没有任何对应关系。
    """

    __slots__ = ("_state",)

    def __init__(self, seed: int) -> None:
        self._state = seed & MASK64

    def next(self) -> int:
        self._state = (self._state + _SPLITMIX_GOLDEN) & MASK64
        z = self._state
        z = ((z ^ (z >> 30)) * _SPLITMIX_MIX1) & MASK64
        z = ((z ^ (z >> 27)) * _SPLITMIX_MIX2) & MASK64
        return z ^ (z >> 31)


def ordered(cards: Sequence[RotationCard], salt: str) -> list[RotationCard]:
    """确定性洗牌。同样的 (cards, salt) 永远得到同一个顺序。

    循环从末尾往前，`j = next() % (i + 1)` 取在 `[0, i]` 内 —— 这是
    Fisher–Yates 的标准写法，也是 Swift 侧写的那一种。反过来从前往后
    也能洗匀，但结果完全不同，两端就对不上了。
    """
    result = list(cards)
    if len(result) <= 1:
        return result

    generator = SplitMix64(fnv1a(salt))
    index = len(result) - 1
    while index > 0:
        swap = generator.next() % (index + 1)
        result[index], result[swap] = result[swap], result[index]
        index -= 1
    return result


def interval_seconds(pool: RotationPool) -> float:
    """轮换间隔（秒）。非法值回落到 3 小时，与 Swift 的 `intervalSeconds` 一致。"""
    hours = pool.interval_hours
    if not math.isfinite(hours) or hours < MIN_INTERVAL_HOURS or hours > MAX_INTERVAL_HOURS:
        return DEFAULT_INTERVAL_HOURS * 3600
    return hours * 3600


def slot_index(at: float, pool: RotationPool) -> int:
    """某个时刻落在第几个槽位。

    `math.floor` 对应 Swift 的 `.rounded(.down)`：两者对负数都是「向负无穷
    取整」。这一点必须一致——epoch 之前的时刻会算出负序号，如果用
    `int()` 截断，负方向会差一轮。
    """
    elapsed = at - pool.epoch
    raw = math.floor(elapsed / interval_seconds(pool))
    if not math.isfinite(raw):
        return pool.manual_offset
    return int(raw) + pool.manual_offset


def slot_start(index: int, pool: RotationPool) -> float:
    """第 index 个槽位的开始时刻。

    减掉 `manual_offset`：手动翻页之后，槽位号变了，但「每 3 小时的边界」
    还是原来那个网格，不能因为翻页让边界整体挪走。
    """
    steps = index - pool.manual_offset
    return pool.epoch + steps * interval_seconds(pool)


def slot(index: int, pool: RotationPool) -> Optional[RotationSlot]:
    """取第 index 个槽位。池子空时返回 None。

    `slotsPerCycle` 是一圈能排几轮：4 张卡、每轮 3 张 → 一圈 2 轮
    （第 2 轮只剩 1 张，会绕回开头补满）。用向上取整，保证一圈刚好把
    池子走一遍，不会漏掉尾部那几张。
    """
    if not pool.cards:
        return None

    pool_cards = ordered(pool.cards, pool.order_salt)
    per_slot = max(1, pool.cards_per_slot)
    total = len(pool_cards)
    slots_per_cycle = max(1, (total + per_slot - 1) // per_slot)

    # Python 的 `%` 对正模数已经返回非负，再套一层与 Swift 的写法保持字面一致。
    normalized = ((index % slots_per_cycle) + slots_per_cycle) % slots_per_cycle

    picked: list[RotationCard] = []
    for offset in range(per_slot):
        position = (normalized * per_slot + offset) % total
        picked.append(pool_cards[position])

    return RotationSlot(index=index, start=slot_start(index, pool), cards=tuple(picked))


def slot_at(at: float, pool: RotationPool) -> Optional[RotationSlot]:
    """某个时刻该显示的那一轮。"""
    if not pool.cards:
        return None
    return slot(slot_index(at, pool), pool)


def upcoming(at: float, count: int, pool: RotationPool) -> list[RotationSlot]:
    """从当前时刻起往后数 count 轮（含当前轮）。"""
    if not pool.cards or count <= 0:
        return []
    base = slot_index(at, pool)
    result: list[RotationSlot] = []
    for step in range(count):
        item = slot(base + step, pool)
        if item is not None:
            result.append(item)
    return result


def recent_history(
    at: float,
    count: int,
    pool: RotationPool,
    *,
    excluding_current: bool = True,
) -> list[RotationCard]:
    """最近几轮显示过的卡，时间倒序。

    同一轮里如果有多张，按 `reversed()` 遍历：后显示的先回来，这样
    「刚才看过什么」的顺序才和实际看到的顺序一致。
    """
    if not pool.cards or count <= 0:
        return []

    base = slot_index(at, pool)
    start = base - 1 if excluding_current else base
    seen: set[str] = set()
    result: list[RotationCard] = []
    for step in range(count):
        item = slot(start - step, pool)
        if item is None:
            continue
        for card in reversed(item.cards):
            if card.id in seen:
                continue
            seen.add(card.id)
            result.append(card)
    return result


def seconds_remaining(at: float, pool: RotationPool) -> float:
    """离下一轮还有几秒。已经过点时返回 0。"""
    end = slot_start(slot_index(at, pool) + 1, pool)
    return max(0.0, end - at)


def next_change_at(at: float, pool: RotationPool) -> float:
    """下一轮开始的绝对时刻。定时器用它算睡多久。"""
    return slot_start(slot_index(at, pool) + 1, pool)


def _clamp_int(value: int, low: int, high: int, fallback: int) -> int:
    if isinstance(value, bool):
        return fallback
    try:
        number = int(value)
    except (TypeError, ValueError):
        return fallback
    return max(low, min(high, number))

"""轮换数学的向量验证。

跑法（在 `pc/` 目录下）：

    .\\.venv\\Scripts\\python.exe scripts\\rotation_vectors.py

这个脚本**不依赖 pytest**，也不需要网络或牌组文件：它只喂固定输入、
比对固定输出，不通过就 `sys.exit(1)`。

为什么值得单独写一份：`core/rotation.py` 是 iOS 侧 `RotationScheduler.swift`
的逐位移植，两边必须算出同一个顺序。这类「纯算数」的代码最容易被「顺手
优化一下」改坏，而改坏之后界面上完全看不出来 —— 只是卡片顺序悄悄错位了。
所以这里钉两组东西：

1. **不变量**：无论参数怎么变都必须成立的性质（槽位边界、循环周期、
   每种卡在一圈里恰好出现一次、间隔非法时回落……）。
2. **金标准向量**：具体输入 → 具体卡片序列。数字是当前实现算出来的，
   一旦有人动了哈希、随机数或洗牌循环，这里立刻失败。
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import rotation as r  # noqa: E402

PASSED: list[str] = []
FAILED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if condition:
        PASSED.append(name)
    else:
        FAILED.append(f"{name}{(' — ' + detail) if detail else ''}")


def make_cards(count: int) -> list[r.RotationCard]:
    return [
        r.RotationCard(
            id=f"c{index}",
            deck_title="测试牌组",
            question=f"第 {index} 个问题",
            answer=f"第 {index} 个答案",
        )
        for index in range(count)
    ]


# ---------------------------------------------------------------------------
# 1. 哈希与随机数：公开测试向量
# ---------------------------------------------------------------------------


def test_hash_vectors() -> None:
    # FNV-1a 64 位的标准测试向量。
    vectors = {
        "": 0xCBF2_9CE4_8422_2325,
        "a": 0xAF63_DC4C_8601_EC8C,
        "b": 0xAF63_DF4C_8601_F1A5,
        "foobar": 0x8594_4171_F739_67E8,
    }
    for text, expected in vectors.items():
        actual = r.fnv1a(text)
        check(f"FNV-1a({text!r})", actual == expected, f"{actual:#x} != {expected:#x}")

    # SplitMix64 种子 0 的前四个输出（公开参考序列）。
    generator = r.SplitMix64(0)
    expected_outputs = [
        0xE220_A839_7B1D_CDAF,
        0x6E78_9E6A_A1B9_65F4,
        0x06C4_5D18_8009_454F,
        0xF88B_B8A8_724C_81EC,
    ]
    actual_outputs = [generator.next() for _ in range(4)]
    check(
        "SplitMix64 种子 0 前四个输出",
        actual_outputs == expected_outputs,
        f"{[hex(v) for v in actual_outputs]}",
    )


# ---------------------------------------------------------------------------
# 2. 槽位边界与周期
# ---------------------------------------------------------------------------


def test_slot_boundaries() -> None:
    pool = r.build_pool_for_test = r.RotationPool(cards=make_cards(10), order_salt="t")
    interval = r.interval_seconds(pool)
    check("间隔 3 小时 = 10800 秒", interval == 3 * 3600, f"{interval}")

    # epoch 本身是第 0 个槽位的起点。
    check("epoch 落在第 0 槽", r.slot_index(r.DEFAULT_EPOCH, pool) == 0)
    check("第 0 槽起点 = epoch", r.slot_start(0, pool) == r.DEFAULT_EPOCH)

    # 槽位内的任意时刻都指向同一个槽，且起点不晚于该时刻。
    for offset in (0.0, 1.0, interval - 1.0, interval, interval + 1.0, interval * 2.5):
        at = r.DEFAULT_EPOCH + offset
        index = r.slot_index(at, pool)
        start = r.slot_start(index, pool)
        end = r.slot_start(index + 1, pool)
        check(
            f"offset={offset:.0f}s 落在 [{start:.0f}, {end:.0f})",
            start <= at < end,
            f"at={at:.0f}",
        )

    # 负方向：epoch 之前必须是「向负无穷取整」，不是截断。
    before = r.slot_index(r.DEFAULT_EPOCH - 1, pool)
    check("epoch 前 1 秒是第 -1 槽", before == -1, f"{before}")
    check(
        "epoch 前 1 秒的槽起点更早",
        r.slot_start(before, pool) <= r.DEFAULT_EPOCH - 1,
    )


def test_cycle() -> None:
    # 10 张卡、每轮 3 张 → 一圈 4 轮（第 4 轮只有 1 张）。
    pool = r.RotationPool(cards=make_cards(10), cards_per_slot=3, order_salt="cycle")
    per_slot = pool.cards_per_slot
    total = len(pool.cards)
    slots_per_cycle = (total + per_slot - 1) // per_slot
    check("一圈 4 轮", slots_per_cycle == 4, f"{slots_per_cycle}")

    for index in range(slots_per_cycle):
        a = r.slot(index, pool)
        b = r.slot(index + slots_per_cycle, pool)
        ids_a = [card.id for card in a.cards]
        ids_b = [card.id for card in b.cards]
        check(f"第 {index} 槽与 +一圈 相同", ids_a == ids_b, f"{ids_a} vs {ids_b}")

    # 一圈之内覆盖全部卡片。注意**不是**「每张恰好一次」：10 张卡每轮 3 张，
    # 一圈要取 12 次，末尾会绕回开头补两张（Swift 侧 `% total` 就是这个行为）。
    # 换成「每张恰好一次」会逼着实现丢掉尾部溢出的那两张，两端就错开了。
    picked: list[str] = []
    for index in range(slots_per_cycle):
        picked.extend(card.id for card in r.slot(index, pool).cards)
    expected_count = slots_per_cycle * per_slot
    check(
        "一圈取满 12 次（含绕回补位）",
        len(picked) == expected_count,
        f"{len(picked)} != {expected_count}",
    )
    check(
        "一圈覆盖全部 10 张",
        set(picked) == {card.id for card in pool.cards},
        f"缺 {sorted({card.id for card in pool.cards} - set(picked))}",
    )
    # 把洗好的序列首尾相接铺开，一圈就是从第一个开始连续取 12 个 —— 这是
    # `position = (normalized * per_slot + offset) % total` 直接推出来的形状。
    unwrapped = [card.id for card in r.ordered(pool.cards, pool.order_salt)] * 2
    check(
        "绕回补的是池子开头那几张",
        picked == unwrapped[:expected_count],
        f"{picked} != {unwrapped[:expected_count]}",
    )

    # 负序号也要落到合法的循环位置上。
    normalized = r.slot(-1, pool)
    equivalent = r.slot(slots_per_cycle - 1, pool)
    check(
        "负序号 -1 等价于上一圈末尾",
        [c.id for c in normalized.cards] == [c.id for c in equivalent.cards],
    )


def test_single_slot() -> None:
    pool = r.RotationPool(cards=make_cards(3), cards_per_slot=1, order_salt="one")
    for index in range(6):
        item = r.slot(index, pool)
        check(f"每轮 1 张：第 {index} 槽只有 1 张", len(item.cards) == 1)


# ---------------------------------------------------------------------------
# 3. 确定性洗牌
# ---------------------------------------------------------------------------


def test_ordered() -> None:
    cards = make_cards(20)

    first = r.ordered(cards, "salt-a")
    second = r.ordered(cards, "salt-a")
    check("同一 salt 洗出同一顺序", [c.id for c in first] == [c.id for c in second])

    other = r.ordered(cards, "salt-b")
    check(
        "不同 salt 洗出不同顺序",
        [c.id for c in first] != [c.id for c in other],
    )

    check(
        "洗牌不增不减（是排列）",
        sorted(c.id for c in first) == sorted(c.id for c in cards),
    )

    check("0 张不炸", r.ordered([], "x") == [])
    single = r.ordered(make_cards(1), "x")
    check("1 张原样返回", len(single) == 1 and single[0].id == "c0")

    # 原列表不能被就地改动。
    original = make_cards(5)
    r.ordered(original, "mutate")
    check("不改动传入的列表", [c.id for c in original] == ["c0", "c1", "c2", "c3", "c4"])


# ---------------------------------------------------------------------------
# 4. 参数回落
# ---------------------------------------------------------------------------


def test_clamping() -> None:
    duration = r.interval_seconds(r.RotationPool(cards=[], interval_hours=0.1))
    check("间隔 0.1 小时回落到 3 小时", duration == 3 * 3600, f"{duration}")

    duration = r.interval_seconds(r.RotationPool(cards=[], interval_hours=25))
    check("间隔 25 小时回落到 3 小时", duration == 3 * 3600, f"{duration}")

    duration = r.interval_seconds(r.RotationPool(cards=[], interval_hours=0.25))
    check("间隔 0.25 小时合法", duration == 900, f"{duration}")

    duration = r.interval_seconds(r.RotationPool(cards=[], interval_hours=24))
    check("间隔 24 小时合法", duration == 24 * 3600, f"{duration}")

    nan = float("nan")
    pool = r.RotationPool(cards=[], interval_hours=nan)
    check("NaN 间隔回落", r.interval_seconds(pool) == 3 * 3600)

    pool = r.RotationPool(cards=[], cards_per_slot=99)
    check("每轮 99 张夹到 10", pool.cards_per_slot == 10, f"{pool.cards_per_slot}")

    pool = r.RotationPool(cards=[], cards_per_slot=0)
    check("每轮 0 张夹到 1", pool.cards_per_slot == 1, f"{pool.cards_per_slot}")

    pool = r.RotationPool(cards=[], cards_per_slot=True)
    check("布尔值不当张数", pool.cards_per_slot == 1, f"{pool.cards_per_slot}")


# ---------------------------------------------------------------------------
# 5. 时间窗口
# ---------------------------------------------------------------------------


def test_windows() -> None:
    pool = r.RotationPool(cards=make_cards(7), cards_per_slot=2, order_salt="win")
    now = r.DEFAULT_EPOCH + 12_345.0

    remaining = r.seconds_remaining(now, pool)
    check("剩余时间非负", remaining >= 0, f"{remaining}")
    check(
        "剩余时间小于一个间隔",
        remaining <= r.interval_seconds(pool),
        f"{remaining}",
    )
    check(
        "剩余时间加上已过时间 = 间隔",
        abs((remaining + (now - r.slot_start(r.slot_index(now, pool), pool)))
            - r.interval_seconds(pool)) < 1e-6,
    )

    change = r.next_change_at(now, pool)
    check("下一次切换晚于现在", change > now)
    check("下一次切换在剩余时间内", abs((change - now) - remaining) < 1e-6)

    future = r.upcoming(now, 5, pool)
    check("upcoming 返回 5 轮", len(future) == 5, f"{len(future)}")
    check(
        "upcoming 首轮就是当前轮",
        future[0].index == r.slot_index(now, pool),
    )
    check(
        "upcoming 序号递增",
        [item.index for item in future] == list(range(future[0].index, future[0].index + 5)),
    )

    history_pool = r.RotationPool(cards=make_cards(5), cards_per_slot=1, order_salt="hist")
    probe = r.DEFAULT_EPOCH + 3600 * 3 * 10 + 60
    history = r.recent_history(probe, 3, history_pool)
    check("历史返回 3 张", len(history) == 3, f"{len(history)}")
    current = r.slot_at(probe, history_pool).cards[0]
    check(
        "历史默认不含当前这张",
        current.id not in [card.id for card in history],
        f"current={current.id} history={[c.id for c in history]}",
    )
    with_current = r.recent_history(probe, 3, history_pool, excluding_current=False)
    check(
        "包含当前时首张就是当前",
        with_current[0].id == current.id,
        f"{[c.id for c in with_current]}",
    )


def test_empty_pool() -> None:
    empty = r.RotationPool(cards=[])
    check("空池取槽位返回 None", r.slot(0, empty) is None)
    check("空池 slot_at 返回 None", r.slot_at(r.DEFAULT_EPOCH, empty) is None)
    check("空池 upcoming 为空", r.upcoming(r.DEFAULT_EPOCH, 10, empty) == [])
    check("空池 history 为空", r.recent_history(r.DEFAULT_EPOCH, 5, empty) == [])


# ---------------------------------------------------------------------------
# 6. 手动翻页
# ---------------------------------------------------------------------------


def test_manual_offset() -> None:
    base = r.RotationPool(cards=make_cards(9), order_salt="manual", manual_offset=0)
    shifted = r.RotationPool(cards=make_cards(9), order_salt="manual", manual_offset=1)

    now = r.DEFAULT_EPOCH + 3600
    check(
        "手动 +1 让槽位号 +1",
        r.slot_index(now, shifted) == r.slot_index(now, base) + 1,
        f"{r.slot_index(now, shifted)} vs {r.slot_index(now, base)}",
    )

    # 关键性质：手动翻页只改「现在算第几轮」，不改时间网格本身。
    # 注意 `slot_start(i)` 内部会减掉 manual_offset，所以要把 offset 加回到
    # index 上才是「同一个时刻网格点」。
    for index in (0, 1, 5):
        check(
            f"第 {index} 个网格点的时刻不受 manual_offset 影响",
            r.slot_start(index + 1, shifted) == r.slot_start(index, base),
            f"{r.slot_start(index + 1, shifted)} vs {r.slot_start(index, base)}",
        )

    # 于是「下一次切换」的时刻是同一个，不会因为翻页而整体挪走。
    check(
        "手动翻页不挪动下一次切换的时刻",
        r.next_change_at(now, base) == r.next_change_at(now, shifted),
    )

    # 于是立刻能取到下一轮的卡。
    now_slot = r.slot_at(now, base)
    later_slot = r.slot_at(now, shifted)
    check(
        "手动 +1 后显示的是下一轮的卡",
        [c.id for c in later_slot.cards] != [c.id for c in now_slot.cards],
    )


# ---------------------------------------------------------------------------
# 7. 金标准向量
# ---------------------------------------------------------------------------
#
# 这些数字是当前实现算出来的。它们的存在不是为了「证明算法对」——算法是否
# 与 Swift 一致由人工逐行核对保证——而是为了钉死行为：以后谁改了哈希常量、
# 随机数实现或洗牌循环顺序，这里会立刻红。
#
# 万一将来确实需要改洗牌（例如 iOS 侧改了），**两端一起改并同时更新这张
# 表**，绝不能只改一边。

GOLDEN_SALT = "golden-seed"
GOLDEN_EXPECTED = [
    ("c4", "c9", "c7"),  # 第 0 槽
    ("c5", "c1", "c3"),  # 第 1 槽
    ("c8", "c2", "c0"),  # 第 2 槽
    ("c6", "c4", "c9"),  # 第 3 槽（绕回池子开头补位）
]


def test_golden_vectors() -> None:
    pool = r.RotationPool(
        cards=make_cards(10),
        cards_per_slot=3,
        order_salt=GOLDEN_SALT,
    )
    for index, expected in enumerate(GOLDEN_EXPECTED):
        actual = tuple(card.id for card in r.slot(index, pool).cards)
        check(f"金标准第 {index} 槽", actual == expected, f"{actual} != {expected}")

    single = r.RotationPool(cards=make_cards(5), cards_per_slot=1, order_salt=GOLDEN_SALT)
    single_expected = ["c3", "c2", "c4", "c0", "c1"]
    actual = [r.slot(index, single).cards[0].id for index in range(5)]
    check("金标准每轮 1 张的顺序", actual == single_expected, f"{actual}")

    # 种子牌组（iOS 侧 bundled-wheel.json）用的那组参数：如果哪天 PC 端把
    # 默认 epoch 或种子改了，这里会红，提醒「两端不再同步」。
    check(
        "默认 epoch = 2026-01-01T00:00:00Z",
        r.DEFAULT_EPOCH == 1_767_225_600.0,
        f"{r.DEFAULT_EPOCH}",
    )


def main() -> int:
    test_hash_vectors()
    test_slot_boundaries()
    test_cycle()
    test_single_slot()
    test_ordered()
    test_clamping()
    test_windows()
    test_empty_pool()
    test_manual_offset()
    test_golden_vectors()

    for name in PASSED:
        print(f"PASS {name}")
    for name in FAILED:
        print(f"FAIL {name}")

    print()
    print(f"{len(PASSED)} 项通过，{len(FAILED)} 项失败")
    if FAILED:
        return 1
    print("轮换数学与金标准向量一致")
    return 0


if __name__ == "__main__":
    sys.exit(main())

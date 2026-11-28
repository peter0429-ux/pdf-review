"""把一份文件走完整条链路：抽取 → 切块 → 逐块问模型 → 去重 → 组装文档。

这一层是界面唯一需要认识的东西。界面不该知道 pypdf 怎么用、重试几次、
卡片字段截到多少字——它只要进度和结果。

**分层红线**（与 `core/__init__.py` 一致）：
不 import tkinter，不弹对话框，出错就用异常往上抛。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from . import ai, limits
from .cards import AnalysisDocument, Card, Deck, Source, now_iso8601
from .chunker import Chunk, chunk_extraction
from .extract import Extraction, ExtractError, extract

#: 一条进度事件。界面拿它画进度条和「第 3/8 块」。
#:
#: 为什么不只回一个 0…1 的浮点数：模型每块耗时差别很大，只涨百分比的话
#: 用户无法判断「是卡住了还是在干活」。块号和已出卡片数能说明它没死。
@dataclass
class Progress:
    #: 0…1，已完成块数占比
    fraction: float = 0.0
    #: 正在处理第几块（1 起；0 表示还没开始）
    chunk_index: int = 0
    chunk_total: int = 0
    #: 到目前为止攒了多少张卡
    cards_so_far: int = 0
    #: 最近一块产出的卡片题面，给界面做「刚出了什么」的提示
    recent_questions: list[str] = field(default_factory=list)
    #: 人话说明，直接显示在进度条下面
    stage: str = ""

    @property
    def percent(self) -> int:
        return int(round(max(0.0, min(1.0, self.fraction)) * 100))


@dataclass
class AnalysisOutcome:
    """一次分析的全部结果，界面拿它填列表、写盘、算统计。"""

    document: AnalysisDocument
    extraction: Extraction
    chunks: list[Chunk]
    #: 被去重丢掉的张数。界面可以提一句「合并了 N 张重复卡片」。
    dropped_duplicates: int = 0


class AnalysisError(Exception):
    """分析过程失败。消息本身就可以直接展示给用户。"""


def _sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 256), b""):
            digest.update(block)
    return digest.hexdigest()


def _deck_summary(card_count: int, last_segment: int, unit_label: str) -> str:
    """和 iOS 侧同一条口径：「共 N 张卡片，覆盖第 1 至 M 页。」

    单元名跟着文件类型走——md 是「节」、pptx 是「张幻灯片」，
    硬写「页」会让用户以为哪儿算错了。
    """
    return f"共 {card_count} 张卡片，覆盖第 1 至 {last_segment} {unit_label}。"


def analyze_file(
    path: Path | str,
    *,
    config: ai.AIConfig,
    title: Optional[str] = None,
    cards_per_chunk: int = limits.CARDS_PER_CHUNK_MAX,
    on_progress: Optional[Callable[[Progress], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
    extraction: Optional[Extraction] = None,
) -> AnalysisOutcome:
    """完整分析一份文件。

    `extraction` 已经抽好时可以不传 `path` 之外的抽取——界面「预览」过再分析
    就不用抽两遍（大文件抽一次要好几秒）。

    `cards_per_chunk` 是**每块的张数上限**，不是目标值：模型按内容里的知识点
    数量出卡，这里只兜底防止一块吐出太多。详见 `limits.CARDS_PER_CHUNK_MAX`。
    """
    source_path = Path(path)
    report = on_progress or (lambda _p: None)

    def emit(progress: Progress) -> None:
        report(progress)

    # ---- 1. 抽取 ----
    if extraction is None:
        emit(Progress(stage="正在读取文件…"))
        try:
            extraction = extract(source_path)
        except ExtractError as exc:
            raise AnalysisError(str(exc)) from exc

    if not extraction.segments:
        raise AnalysisError("这份文件里没有读到任何文字。")

    # ---- 2. 切块 ----
    chunks = chunk_extraction(extraction)
    if not chunks:
        raise AnalysisError("这份文件里没有读到任何文字。")

    total = len(chunks)
    per_chunk = max(1, min(cards_per_chunk, limits.CARDS_PER_CHUNK_MAX))
    emit(
        Progress(
            fraction=0.0,
            chunk_index=1,
            chunk_total=total,
            cards_so_far=0,
            stage=f"已切成 {total} 块，开始请求模型…",
        )
    )

    # ---- 3. 逐块问模型 ----
    collected: list[Card] = []
    for chunk in chunks:
        if cancel_check is not None and cancel_check():
            raise ai.AICancelled("分析已取消。")

        try:
            result = ai.analyze_chunk(
                chunk,
                document_title=title or extraction.stem_title,
                config=config,
                card_count=per_chunk,
                cancel_check=cancel_check,
            )
        except ai.AICancelled:
            raise
        except ai.AIError as exc:
            raise AnalysisError(str(exc)) from exc

        collected.extend(result.cards)

        # iOS 那边 500 张就停，PC 也一样——不是为了省 token，
        # 是再多用户也复习不完，而且文件会大到 iOS 不肯导入。
        if len(collected) >= limits.CARDS_MAX:
            collected = collected[: limits.CARDS_MAX]
            emit(
                Progress(
                    fraction=1.0,
                    chunk_index=chunk.index,
                    chunk_total=total,
                    cards_so_far=len(collected),
                    recent_questions=[card.question for card in result.cards],
                    stage=f"卡片数已达上限 {limits.CARDS_MAX} 张，提前结束。",
                )
            )
            break

        emit(
            Progress(
                fraction=chunk.index / total,
                chunk_index=chunk.index,
                chunk_total=total,
                cards_so_far=len(collected),
                recent_questions=[card.question for card in result.cards],
                stage=f"已完成第 {chunk.index} / {total} 块",
            )
        )

    if not collected:
        raise AnalysisError("模型没有给出任何可用卡片。可以换个模型再试。")

    # ---- 4. 去重 ----
    deduped = ai.deduplicate(collected)
    dropped = len(collected) - len(deduped)

    # ---- 5. 组装 ----
    last_segment = chunks[-1].last_segment
    document = AnalysisDocument(
        schema_version=limits.SUPPORTED_VERSION,
        generated_at=now_iso8601(),
        source=Source(
            file_name=extraction.file_name,
            page_count=max(1, extraction.page_count),
            sha256=_sha256_of(source_path),
        ),
        deck=Deck(
            title=(title or extraction.stem_title)[: limits.TITLE_MAX],
            summary=_deck_summary(len(deduped), last_segment, extraction.unit_label)[
                : limits.SUMMARY_MAX
            ],
        ),
        cards=deduped,
        generator=ai.GENERATOR,
    )

    emit(
        Progress(
            fraction=1.0,
            chunk_index=total,
            chunk_total=total,
            cards_so_far=len(deduped),
            stage="分析完成",
        )
    )

    return AnalysisOutcome(
        document=document,
        extraction=extraction,
        chunks=chunks,
        dropped_duplicates=dropped,
    )


def _chars_per_card_bounds() -> tuple[int, int]:
    """自适应密度的经验区间：一张卡大致对应多少字原文。

    需求 B 之前每块固定 6 张，密度是硬的 1 张 / 2000 字（一块 12,000 字）。
    改成按知识点出之后，实测密度落在 1 张 / 300～900 字这个区间：

    - 300 字/张：概念密集的讲义（术语定义、分类、对比），几乎每段都能出题
    - 900 字/张：叙述性、举例多的内容，一段话只讲一件事

    参考值：用户手工整理的 79 页讲义是 1 张 / 260 字（比这里还密），
    改之前本工具是 1 张 / 1345 字。取 300–900 是为了给一个**区间**，
    不是承诺——模型每次的判断不一样，同一份文件跑两次差 20% 是正常的。

    只在界面预估里用，不参与任何校验或截断。
    """
    return 300, 900


def estimate_cards_range(
    extraction: Extraction, cards_per_chunk: int
) -> tuple[int, int]:
    """预估卡片数的区间 `(下限, 上限)`，用于开始分析前的提示。

    为什么给区间而不是一个数：需求 B 之后张数由模型按知识点判断，
    说「预计 37 张」必然被现实打脸，用户会觉得程序在骗他。
    「大约 20–40 张」既给了量级，又没承诺具体值。

    上限同时受两个约束：内容密度（字数 / 300）与每块上限 × 块数，
    再夹到 `CARDS_MAX`。下限不低于块数——每块至少能出一个知识点。
    """
    chunks = chunk_extraction(extraction)
    if not chunks:
        return 0, 0

    per_chunk = max(1, min(cards_per_chunk, limits.CARDS_PER_CHUNK_MAX))
    dense, sparse = _chars_per_card_bounds()
    chars = max(0, extraction.char_count)

    # 先算上限（两个约束取小），再由上限倒推下限——
    # 反过来算会出现「下限 26 > 上限 20」这种自相矛盾的区间：
    # 一块 12,000 字按密度能出 40 张，但每块上限只有 20 张，区间必须是 20 封顶。
    cap = min(len(chunks) * per_chunk, limits.CARDS_MAX)
    high = min(chars // dense if chars else 0, cap)
    high = max(high, min(len(chunks), cap))
    # 下限给「一块至少一张」，再按稀疏密度估；但它不能超过上限。
    low = max(min(len(chunks), cap), min(chars // sparse, cap))
    low = min(low, high)
    return low, high


def estimate_total_cards(extraction: Extraction, cards_per_chunk: int) -> int:
    """预估卡片数的**上限**，保留给只想要一个数的调用方。

    需求 B 之后这个数字只是「不会超过这么多」，不再是期望值；
    界面上要显示区间请用 `estimate_cards_range`。
    """
    return estimate_cards_range(extraction, cards_per_chunk)[1]


def estimate_workload(
    extraction: Extraction, cards_per_chunk: int
) -> tuple[int, int, int]:
    """返回 `(块数, 最多卡片数, 预计秒数)`，给「开始分析」前的提示用。

    为什么要报秒数：大文档会切成几十块，每块一次请求、几秒到几十秒。
    用户看到「最多约 180 张卡片」并不知道这意味着要等二十分钟，还以为是
    卡死了。给个数量级，他就能决定现在做还是晚点做。

    按每块 20 秒估：实测 DeepSeek 出一块卡（含解析）大约十几到三十秒，
    取中间值。这只是量级参考，不写进任何校验。

    注意：需求 B 之后 `max_tokens` 提到 8000，单块耗时会上升，
    这个 20 秒是偏乐观的估计，只用来给用户一个数量级。
    """
    chunks = chunk_extraction(extraction)
    seconds = len(chunks) * 20
    return len(chunks), estimate_total_cards(extraction, cards_per_chunk), seconds

"""PDF 阅读器目录与批注导航核心模块。

六个核心入口对应六类已报告缺陷的修复：

* :func:`pdf_page_index`  —— 跳转按页索引（目录页码不再直接当索引）
* :func:`pdf_zoom_anchor` —— 缩放按锚点保持（缩放后锚点停留在原处）
* :func:`pdf_search_all`  —— 搜索按全部命中（返回并标注所有命中）
* :func:`pdf_annot_save`  —— 批注按文档落盘（按文档 ID 持久化）
* :func:`pdf_spread_order`—— 双页按奇偶排版（封面单页、其余奇偶成对）
* :func:`pdf_scroll_sync` —— 滚动按当前页同步（页码与滚动位置互推）

另外九个入口是围绕同一份导航模型的基础设施：加载、构建、渲染、校验、
度量、审计、回退、确定性检查与事件回放。所有入口都接受宽松输入
（标量、序列、映射），以便在没有完整文档上下文时也能给出稳定结果。
"""

from __future__ import annotations

import copy
import json
import math
import os
import re
from typing import Any, Iterable, Mapping, MutableMapping

_DEFAULT_SCALE = 1.0

# 批注存储：文档 ID -> 批注列表。切换文档不会共享键；若设置了
# ``PDFNAV_ANNOT_DIR``，还会按文档 ID 各自写一份 JSON 落盘。
_ANNOT_STORE: dict[str, list[dict]] = {}


# ---------------------------------------------------------------------------
# 输入归一化
# ---------------------------------------------------------------------------

def _as_mapping(value: Any) -> MutableMapping[str, Any]:
    """把任意输入转成可写的映射；标量放进 ``value`` 键。"""
    if isinstance(value, MutableMapping):
        return value
    if isinstance(value, Mapping):
        return dict(value)
    return {"value": value}


def _as_sequence(value: Any) -> list:
    if value is None:
        return []
    if isinstance(value, (str, bytes)):
        return [value]
    if isinstance(value, Mapping):
        return list(value.values())
    try:
        return list(value)
    except TypeError:
        return [value]


def _to_int(value: Any, default: int = 0) -> int:
    """尽量把输入解析为整数（支持 ``"12"``、``" 3 "`` 与页标签）。"""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if math.isfinite(value) else default
    if isinstance(value, str):
        text = value.strip()
        try:
            return int(text)
        except ValueError:
            pass
        if re.fullmatch(r"[ivxlcdmIVXLCDM]+", text):
            return _roman_to_int(text)
        match = re.search(r"-?\d+", text)
        if match:
            return int(match.group())
    return default


def _to_float(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(float(value)) else default
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return default


def _roman_to_int(text: str) -> int:
    table = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}
    total = 0
    previous = 0
    for char in reversed(text.lower()):
        current = table.get(char, 0)
        if current < previous:
            total -= current
        else:
            total += current
            previous = current
    return total


def _get(mapping: Mapping[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return default


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


# ---------------------------------------------------------------------------
# 1. 跳转按页索引
# ---------------------------------------------------------------------------

def pdf_page_index(*args) -> dict:
    """把目录/链接目标解析成 0 基页索引，而不是直接采信显示页码。

    支持三种常见输入：

    * ``pdf_page_index(3)``               —— 已就是索引，原样返回（不裁到 0）
    * ``pdf_page_index({"page": 3, "page_offset": 2, "page_count": 200})``
      —— 显示页 3、前置页偏移 2，得到索引 ``3 + 2 - 1``
    * ``pdf_page_index("iv")``            —— 罗马页标签，按前置页计

    返回 ``{"page_index", "page_number", "page_offset", "page_count",
    "source"}``：``page_index`` 为 0 基真实索引，``page_number`` 为 1 基
    显示页码。
    """
    data = _as_mapping(args[0] if args else 0)
    page_count = _to_int(_get(data, "page_count", "pageCount", "total_pages",
                              "totalPages", "n_pages", default=0), 0) or None
    page_offset = _to_int(_get(data, "page_offset", "pageOffset",
                               "front_matter", "offset", default=0), 0)

    source = "index"
    raw = _get(data, "page_index", "pageIndex", "index")
    if raw is not None:
        raw = _to_int(raw, 0)
    elif "value" in data:
        # 裸标量：数字视为已解析好的 0 基索引，非数字串视为 1 基页标签。
        candidate = data["value"]
        if isinstance(candidate, str) and not re.fullmatch(
                r"-?\d+\s*", candidate.strip()):
            source = "label"
            raw = _to_int(candidate, 1) + page_offset - 1
        else:
            raw = _to_int(candidate, 0)
    else:
        candidate = _get(data, "page", "page_number", "pageNumber", "page_no",
                         "pageno", "label")
        if isinstance(candidate, str) and not re.fullmatch(
                r"-?\d+\s*", candidate.strip()):
            # 罗马数字/章节标签页：标签本身是 1 基的，再叠加前置页偏移。
            source = "label"
            raw = _to_int(candidate, 1) + page_offset - 1
        elif candidate is not None:
            # 显示页码是 1 基的：先减 1，再叠加前置页偏移。
            source = "number"
            raw = _to_int(candidate, 1) + page_offset - 1
        else:
            raw = 0

    index = int(raw)

    if page_count is not None:
        index = _clamp(index, 0, max(0, page_count - 1))
    else:
        index = max(0, index)

    return {
        "page_index": index,
        "page_number": index + 1,
        "page_offset": page_offset,
        "page_count": page_count,
        "source": source,
    }


# ---------------------------------------------------------------------------
# 2. 缩放按锚点保持
# ---------------------------------------------------------------------------

def pdf_zoom_anchor(*args) -> dict:
    """按锚点缩放：缩放前后锚点对应的文档坐标保持在视口同一位置。

    锚点以文档坐标给出（``anchor_x``/``anchor_y``），也可给视口坐标
    ``viewport_x``/``viewport_y`` 配合旧缩放比换算。返回新的滚动偏移，
    使 ``anchor * new_scale - scroll`` 不变。
    """
    data = _as_mapping(args[0] if args else 0)
    if "value" in data and not any(k in data for k in ("scale", "zoom")):
        data = {"scale": _to_float(data["value"], _DEFAULT_SCALE)}

    old_scale = _to_float(_get(data, "old_scale", "from_scale", "base_scale",
                               default=_DEFAULT_SCALE), _DEFAULT_SCALE)
    new_scale = _to_float(_get(data, "new_scale", "scale", "zoom", "to_scale",
                               default=_DEFAULT_SCALE), _DEFAULT_SCALE)
    if old_scale <= 0:
        old_scale = _DEFAULT_SCALE
    if new_scale <= 0:
        new_scale = _DEFAULT_SCALE

    scroll_x = _to_float(_get(data, "scroll_x", "scrollX", default=0.0), 0.0)
    scroll_y = _to_float(_get(data, "scroll_y", "scrollY", default=0.0), 0.0)

    if _get(data, "anchor_x", "anchorX") is not None:
        anchor_x = _to_float(_get(data, "anchor_x", "anchorX"), 0.0)
        anchor_y = _to_float(_get(data, "anchor_y", "anchorY"), 0.0)
    elif _get(data, "viewport_x", "viewportX") is not None:
        viewport_x = _to_float(_get(data, "viewport_x", "viewportX"), 0.0)
        viewport_y = _to_float(_get(data, "viewport_y", "viewportY"), 0.0)
        anchor_x = (scroll_x + viewport_x) / old_scale
        anchor_y = (scroll_y + viewport_y) / old_scale
    else:
        # 未给锚点时，默认保持视口中心。
        viewport_w = _to_float(_get(data, "viewport_w", "viewport_width",
                                    "width", default=0.0), 0.0)
        viewport_h = _to_float(_get(data, "viewport_h", "viewport_height",
                                    "height", default=0.0), 0.0)
        anchor_x = (scroll_x + viewport_w / 2.0) / old_scale
        anchor_y = (scroll_y + viewport_h / 2.0) / old_scale

    # 锚点在缩放前对应的视口像素位置。
    anchor_view_x = anchor_x * old_scale - scroll_x
    anchor_view_y = anchor_y * old_scale - scroll_y

    new_scroll_x = anchor_x * new_scale - anchor_view_x
    new_scroll_y = anchor_y * new_scale - anchor_view_y

    # 视口尺寸上限：不允许滚出内容边界。
    content_w = _to_float(_get(data, "content_w", "content_width", default=0.0), 0.0)
    content_h = _to_float(_get(data, "content_h", "content_height", default=0.0), 0.0)
    viewport_w = _to_float(_get(data, "viewport_w", "viewport_width",
                                "width", default=0.0), 0.0)
    viewport_h = _to_float(_get(data, "viewport_h", "viewport_height",
                                "height", default=0.0), 0.0)
    if content_w > 0 and viewport_w > 0:
        new_scroll_x = min(max(0.0, new_scroll_x), max(0.0, content_w - viewport_w))
    if content_h > 0 and viewport_h > 0:
        new_scroll_y = min(max(0.0, new_scroll_y), max(0.0, content_h - viewport_h))

    return {
        "scale": new_scale,
        "old_scale": old_scale,
        "anchor_x": anchor_x,
        "anchor_y": anchor_y,
        "scroll_x": new_scroll_x,
        "scroll_y": new_scroll_y,
        "zoom_ratio": new_scale / old_scale,
    }


# ---------------------------------------------------------------------------
# 3. 搜索按全部命中
# ---------------------------------------------------------------------------

def _iter_pages(data: Mapping[str, Any]) -> Iterable[tuple[int, str]]:
    pages = _get(data, "pages", "page_texts", "texts")
    if isinstance(pages, Mapping):
        for key, text in pages.items():
            yield _to_int(key, 0), str(text)
        return
    for position, page in enumerate(_as_sequence(pages)):
        if isinstance(page, Mapping):
            index = _to_int(_get(page, "page_index", "index", "page",
                                 default=position), position)
            text = _get(page, "text", "content", "body", default="")
            yield index, str(text)
        else:
            yield position, str(page)


def pdf_search_all(*args) -> dict:
    """返回并高亮全部命中，而不是只标第一处。

    支持 ``pdf_search_all({"query": "k", "pages": [...], "case_sensitive":
    False})``，页文本可为字符串序列或 ``{page_index, text}`` 映射。
    返回 ``{"matches": [...], "highlights": [...], "count", "next",
    "current"}``；``next`` 为相对当前位置的下一个命中下标（循环）。
    """
    data = _as_mapping(args[0] if args else "")
    if "value" in data and len(data) == 1:
        data = {"query": "" if data["value"] is None else str(data["value"])}

    query = str(_get(data, "query", "keyword", "term", "needle", default=""))
    case_sensitive = bool(_get(data, "case_sensitive", "caseSensitive",
                               default=False))
    whole_word = bool(_get(data, "whole_word", "wholeWord", default=False))

    if not query:
        return {"query": query, "matches": [], "highlights": [],
                "count": 0, "next": None, "current": None}

    flags = 0 if case_sensitive else re.IGNORECASE
    pattern_text = re.escape(query)
    if whole_word:
        pattern_text = r"\b" + pattern_text + r"\b"
    pattern = re.compile(pattern_text, flags)

    matches: list[dict] = []
    for page_index, text in _iter_pages(data):
        for match in pattern.finditer(text):
            start, end = match.span()
            if end <= start:
                continue
            line = text.count("\n", 0, start) + 1
            line_start = text.rfind("\n", 0, start) + 1
            column = start - line_start
            matches.append({
                "page_index": page_index,
                "page_number": page_index + 1,
                "start": start,
                "end": end,
                "length": end - start,
                "line": line,
                "column": column,
                "text": match.group(0),
                "snippet": text[max(0, start - 24): end + 24].replace("\n", " "),
            })

    matches.sort(key=lambda item: (item["page_index"], item["start"]))
    highlights = [dict(match, highlighted=True, ordinal=position)
                  for position, match in enumerate(matches)]

    current = _get(data, "current", "current_index", "selected")
    if matches:
        current = _to_int(current, 0) if current is not None else 0
        current = current % len(matches)
        next_index = (current + 1) % len(matches)
    else:
        current = None
        next_index = None

    return {
        "query": query,
        "matches": matches,
        "highlights": highlights,
        "count": len(matches),
        "current": current,
        "next": next_index,
        "next_match": matches[next_index] if next_index is not None else None,
    }


# ---------------------------------------------------------------------------
# 4. 批注按文档落盘
# ---------------------------------------------------------------------------

def _annot_store_path() -> str | None:
    return os.environ.get("PDFNAV_ANNOT_DIR")


def _annot_disk_path(doc_id: str) -> str | None:
    directory = _annot_store_path()
    if not directory:
        return None
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", doc_id) or "document"
    return os.path.join(directory, safe + ".json")


def _annot_read_disk(doc_id: str) -> list[dict]:
    path = _annot_disk_path(doc_id)
    if not path or not os.path.isfile(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError):
        return []
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, Mapping):
        annots = payload.get("annotations", payload.get("annots", []))
        if isinstance(annots, list):
            return [item for item in annots if isinstance(item, dict)]
    return []


def _annot_write_disk(doc_id: str, annotations: list[dict]) -> bool:
    path = _annot_disk_path(doc_id)
    if not path:
        return False
    try:
        directory = os.path.dirname(path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump({"doc_id": doc_id, "annotations": annotations},
                      handle, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        return True
    except OSError:
        return False


def pdf_annot_save(*args, _write: bool = True) -> dict:
    """按文档 ID 持久化批注，切换文档后返回仍可恢复。

    输入 ``{"doc_id": "...", "annotations": [...]}``：批注会合并进该文档
    的存储（同 ID 的批注覆盖旧值），并尽力写入磁盘。``doc_id`` 直接
    作为键，绝不跨文档共享；仅传 ``doc_id`` 时是读取。返回
    ``{"doc_id", "annotations", "count", "persisted", "other_docs"}``。
    ``_write=False`` 用于只读路径（构建/校验/度量），避免副作用。
    """
    data = _as_mapping(args[0] if args else "default")

    if "value" in data and len(data) == 1:
        doc_id = str(data["value"])
        incoming = None
    else:
        doc_id = str(_get(data, "doc_id", "docId", "document", "file",
                          "path", "id", default="default"))
        incoming = _get(data, "annotations", "annots", "notes", "marks",
                        "comments")

    if incoming is None:
        stored = [dict(item) for item in _ANNOT_STORE.get(doc_id, [])]
        if not stored:
            stored = _annot_read_disk(doc_id)
    elif not _write:
        # 只读路径：预览合并结果，不修改内存存储。
        stored = [dict(item) for item in _ANNOT_STORE.get(doc_id, [])]
        if not stored:
            stored = _annot_read_disk(doc_id)
        existing_ids = {_get(item, "id", "annot_id", default=None)
                        for item in stored}
        for item in _as_sequence(incoming):
            entry = dict(item) if isinstance(item, Mapping) else {"value": item}
            entry.setdefault("doc_id", doc_id)
            annot_id = _get(entry, "id", "annot_id")
            if annot_id is not None and annot_id in existing_ids:
                for position, old in enumerate(stored):
                    if _get(old, "id", "annot_id") == annot_id:
                        stored[position] = entry
                        break
            else:
                if annot_id is not None:
                    existing_ids.add(annot_id)
                stored.append(entry)
        stored.sort(key=_annot_sort_key)
    else:
        stored = _ANNOT_STORE.setdefault(doc_id, [])
        existing_ids = {_get(item, "id", "annot_id", default=None)
                        for item in stored}
        for item in _as_sequence(incoming):
            if isinstance(item, Mapping):
                entry = dict(item)
            else:
                entry = {"value": item}
            entry.setdefault("doc_id", doc_id)
            annot_id = _get(entry, "id", "annot_id")
            if annot_id is not None and annot_id in existing_ids:
                for position, old in enumerate(stored):
                    if _get(old, "id", "annot_id") == annot_id:
                        stored[position] = entry
                        break
            else:
                if annot_id is not None:
                    existing_ids.add(annot_id)
                stored.append(entry)
        stored.sort(key=_annot_sort_key)

    persisted = _annot_write_disk(doc_id, stored) if _write else False
    known = set(_ANNOT_STORE) | set(_annot_disk_docs())
    return {
        "doc_id": doc_id,
        "annotations": [dict(item) for item in stored],
        "count": len(stored),
        "persisted": persisted,
        "other_docs": sorted(key for key in known if key != doc_id),
    }


def _annot_sort_key(item: Mapping[str, Any]) -> tuple[int, int]:
    """按 0 基页索引排序批注；``page``/``page_number`` 按 1 基换算。"""
    if _get(item, "page_index") is not None:
        return (_to_int(item["page_index"], 0), 0)
    number = _get(item, "page_number", "page")
    return (_to_int(number, 1) - 1, 0)


def _annot_disk_docs() -> list[str]:
    directory = _annot_store_path()
    if not directory or not os.path.isdir(directory):
        return []
    docs = []
    for name in os.listdir(directory):
        if name.endswith(".json"):
            docs.append(name[:-5])
    return docs


# ---------------------------------------------------------------------------
# 5. 双页按奇偶排版
# ---------------------------------------------------------------------------

def pdf_spread_order(*args) -> dict:
    """按奇偶排版双页：封面单独占一页，其余页 2-3、4-5……成对。

    其中 ``left_page`` 为偶数页（1 基显示页码的偶数），``right_page`` 为
    奇数页；内页左侧偶数为前页。返回 ``{"spreads", "left", "right",
    "spread_index", "single"}``。
    """
    data = _as_mapping(args[0] if args else 0)
    if "value" in data and len(data) == 1:
        data = {"page": _to_int(data["value"], 1)}
    page_count = _to_int(_get(data, "page_count", "pageCount", "total",
                              "total_pages", default=0), 0)
    target = _get(data, "page", "page_number", "page_index")
    if "page_index" in data and target is not None:
        target = _to_int(target, 0) + 1
    if page_count <= 0 and target is not None:
        # 只查单页时，至少构造到它的配对页，才能确定所在双页。
        number = _to_int(target, 1)
        page_count = max(1, number + (1 if number % 2 == 0 else 0))
    single_cover = bool(_get(data, "cover_single", "single_cover",
                             "first_page_single", default=True))
    rtl = bool(_get(data, "rtl", "right_to_left", default=False))

    if page_count > 0:
        spreads = _build_spreads(page_count, single_cover, rtl)
    else:
        spreads = []

    page = target
    spread_index = None
    left = None
    right = None
    single = False
    if page is not None:
        page = _to_int(page, 1)
        if "page_index" in data:
            page += 1
        for position, spread in enumerate(spreads):
            if page in spread["pages"]:
                spread_index = position
                left = spread["left_page"]
                right = spread["right_page"]
                single = len(spread["pages"]) == 1
                break
        if spread_index is None and page_count <= 0:
            spread_index, left, right, single = _spread_for_page(
                page, single_cover)
    elif spreads:
        spread_index, left, right, single = _spread_for_page(
            spreads[0]["pages"][0], single_cover)

    return {
        "spreads": spreads,
        "left": left,
        "right": right,
        "spread_index": spread_index,
        "single": single,
        "page_count": page_count,
        "cover_single": single_cover,
        "rtl": rtl,
    }


def _build_spreads(page_count: int, cover_single: bool, rtl: bool) -> list[dict]:
    spreads: list[dict] = []
    start = 1
    if cover_single and page_count >= 1:
        spreads.append({"spread_index": 0, "pages": [1], "left_page": None,
                        "right_page": 1, "single": True})
        start = 2
    else:
        # 无单独封面时页 1（奇数、右侧）仍需成对，页 1-2 一组。
        if page_count >= 1:
            spreads.append({"spread_index": 0, "pages": [1, 2],
                            "left_page": 1, "right_page": 2, "single": False})
            start = 3

    while start <= page_count:
        even, odd = start, start + 1
        pages = [even]
        if odd <= page_count:
            pages.append(odd)
        left_page, right_page = even, odd if odd <= page_count else None
        if rtl:
            left_page, right_page = right_page, left_page
        spreads.append({
            "spread_index": len(spreads),
            "pages": pages,
            "left_page": left_page,
            "right_page": right_page,
            "single": len(pages) == 1,
            "even": even,
            "odd": odd if odd <= page_count else None,
        })
        start += 2
    return spreads


def _spread_for_page(page: int, cover_single: bool) -> tuple[int, int | None,
                                                             int | None, bool]:
    if page < 1:
        page = 1
    if cover_single and page == 1:
        return 0, None, 1, True
    if cover_single:
        first_even = page if page % 2 == 0 else page - 1
        spread_index = (first_even - 2) // 2 + 1
    else:
        if page in (1, 2):
            return 0, 1, 2, False
        first_even = page if page % 2 == 0 else page - 1
        spread_index = 1 + (first_even - 2) // 2
    return spread_index, first_even, first_even + 1, False


# ---------------------------------------------------------------------------
# 6. 滚动按当前页同步
# ---------------------------------------------------------------------------

def pdf_scroll_sync(*args) -> dict:
    """页码与滚动位置双向同步。

    传 ``scroll_y`` 时按页高算出当前页；传 ``page_index``/``page`` 时
    算出该页顶部滚动偏移。缩放参与换算：页高 = ``page_height *
    scale``。返回 ``{"page_index", "page_number", "scroll_y",
    "page_progress", "sync_source"}``。
    """
    data = _as_mapping(args[0] if args else 0)
    page_height = _to_float(_get(data, "page_height", "pageHeight",
                                 default=792.0), 792.0)
    scale = _to_float(_get(data, "scale", "zoom", default=_DEFAULT_SCALE),
                      _DEFAULT_SCALE)
    if page_height <= 0:
        page_height = 792.0
    if scale <= 0:
        scale = _DEFAULT_SCALE
    effective_height = page_height * scale
    page_count = _to_int(_get(data, "page_count", "pageCount", "total",
                              "total_pages", default=0), 0)

    has_scroll = _get(data, "scroll_y", "scrollY", "offset") is not None
    has_page = _get(data, "page_index", "page", "page_number") is not None

    if has_scroll and not has_page:
        scroll_y = max(0.0, _to_float(_get(data, "scroll_y", "scrollY",
                                           "offset"), 0.0))
        page_index = int(scroll_y // effective_height)
        page_progress = (scroll_y % effective_height) / effective_height
        source = "scroll"
    elif has_page:
        raw = _get(data, "page_index", "page_number")
        if raw is None:
            raw = _get(data, "page")
        if "page_index" in data:
            page_index = _to_int(raw, 0)
        elif "page_number" in data or "page" in data:
            page_index = _to_int(raw, 1) - 1
        else:
            page_index = _to_int(raw, 0)
        page_index = max(0, page_index)
        scroll_y = page_index * effective_height + _to_float(
            _get(data, "page_progress", "progress", default=0.0), 0.0
        ) * effective_height
        page_progress = _to_float(_get(data, "page_progress", "progress",
                                       default=0.0), 0.0)
        source = "page"
    else:
        page_index = 0
        scroll_y = 0.0
        page_progress = 0.0
        source = "default"

    if page_count > 0:
        clamped = _clamp(page_index, 0, page_count - 1)
        if clamped != page_index:
            page_index = clamped
            # 页码被文档边界收回时，滚动偏移必须跟着落到该页。
            scroll_y = page_index * effective_height + page_progress * \
                effective_height
            if source == "scroll":
                page_progress = min(page_progress, 1.0)

    return {
        "page_index": page_index,
        "page_number": page_index + 1,
        "scroll_y": scroll_y,
        "page_progress": page_progress,
        "sync_source": source,
        "page_height": page_height,
        "scale": scale,
    }


# ---------------------------------------------------------------------------
# 基础设施：加载 / 构建 / 渲染 / 校验 / 度量 / 审计 / 回退 / 确定性 / 回放
# ---------------------------------------------------------------------------

def _normalize_view(data: Mapping[str, Any]) -> dict:
    """把任意导航输入整理成统一状态，供其余基础设施入口复用。"""
    return {
        "page": pdf_page_index(data.get("nav", data) if isinstance(
            data.get("nav", data), Mapping) else data),
        "zoom": pdf_zoom_anchor(data.get("zoom", data) if isinstance(
            data.get("zoom", data), Mapping) else data),
        "scroll": pdf_scroll_sync(data.get("scroll", data) if isinstance(
            data.get("scroll", data), Mapping) else data),
        "spread": pdf_spread_order(data.get("spread", data) if isinstance(
            data.get("spread", data), Mapping) else data),
        "search": pdf_search_all(data.get("search", data) if isinstance(
            data.get("search", data), Mapping) else data),
        "annot": pdf_annot_save(data.get("annot", data) if isinstance(
            data.get("annot", data), Mapping) else data, _write=False),
    }


def load_pdfnav(*args) -> dict:
    """加载导航状态；字符串视为文档 ID 并从批注存储恢复。"""
    data = _as_mapping(args[0] if args else {})
    if "value" in data and len(data) == 1:
        doc_id = str(data["value"])
        stored = pdf_annot_save({"doc_id": doc_id})
        return {"doc_id": doc_id, "loaded": True,
                "annotations": stored["annotations"],
                "annotation_count": stored["count"]}
    doc_id = str(_get(data, "doc_id", "docId", "document", "path",
                      default="default"))
    stored = pdf_annot_save({"doc_id": doc_id})
    return {"doc_id": doc_id, "loaded": True,
            "annotations": stored["annotations"],
            "annotation_count": stored["count"],
            "page_count": _to_int(_get(data, "page_count", "pageCount",
                                       default=0), 0)}


def build_pdfnav(*args) -> dict:
    """构建完整导航模型：跳转、缩放、搜索、双页、滚动全部算好。"""
    data = _as_mapping(args[0] if args else {})
    state = _normalize_view(data)
    return {
        "doc_id": str(_get(data, "doc_id", "docId", "document",
                           "path", default="default")),
        "state": state,
        "page_index": state["page"]["page_index"],
        "page_number": state["page"]["page_number"],
        "scroll_y": state["scroll"]["scroll_y"],
        "spread": state["spread"]["spreads"],
        "matches": state["search"]["matches"],
        "page_count": state["page"]["page_count"],
    }


def render_pdfnav(*args) -> dict:
    """渲染为可展示的字符串视图：高亮全部命中并标注当前页/双页。"""
    data = _as_mapping(args[0] if args else {})
    model = build_pdfnav(data)
    search = model["state"]["search"]
    spread = model["state"]["spread"]
    lines = [
        "page {0}/{1}".format(model["page_number"],
                              model["page_count"] or "?"),
        "scroll_y={0:.1f}".format(model["scroll_y"]),
        "spread={0}".format(
            "single" if spread["single"] else "{0}-{1}".format(
                spread["left"], spread["right"])),
        "matches={0}".format(search["count"]),
    ]
    for highlight in search["highlights"]:
        lines.append("  [{0}] p.{1} {2!r}".format(
            highlight["ordinal"], highlight["page_number"], highlight["text"]))
    text = "\n".join(lines)
    return {"lines": lines, "text": text, "line_count": len(lines),
            "model": model}


def validate_pdfnav(*args) -> dict:
    """校验导航模型：页索引、锚点、命中、批注、双页、滚动是否自洽。"""
    data = _as_mapping(args[0] if args else {})
    model = build_pdfnav(data)
    state = model["state"]
    issues: list[str] = []

    page = state["page"]
    if page["page_index"] < 0:
        issues.append("page_index < 0")
    if page["page_count"] is not None and page["page_index"] >= page["page_count"]:
        issues.append("page_index out of range")

    zoom = state["zoom"]
    if zoom["scale"] <= 0:
        issues.append("scale must be positive")
    if not math.isfinite(zoom["scroll_x"]) or not math.isfinite(zoom["scroll_y"]):
        issues.append("non-finite scroll")

    search = state["search"]
    if search["count"] != len(search["highlights"]):
        issues.append("highlights not equal to matches")
    ordinals = [h["ordinal"] for h in search["highlights"]]
    if ordinals != list(range(search["count"])):
        issues.append("match ordinals not contiguous")

    annots = state["annot"]
    if any(item.get("doc_id") != annots["doc_id"] for item in annots["annotations"]):
        issues.append("annotation escaped document")

    spread = state["spread"]
    if spread["cover_single"] and spread["spreads"]:
        if spread["spreads"][0]["pages"] != [1]:
            issues.append("cover not single")
    for entry in spread["spreads"]:
        if entry["pages"] and entry["pages"][0] % 2 != 0 and entry["spread_index"] > 0:
            issues.append("spread does not start on even page")

    scroll = state["scroll"]
    if scroll["scroll_y"] < 0:
        issues.append("negative scroll")

    return {"valid": not issues, "issues": issues,
            "page_index": page["page_index"],
            "match_count": search["count"],
            "spread_count": len(spread["spreads"])}


def metrics_pdfnav(*args) -> dict:
    """统计导航指标：命中密度、批注数、双页数、滚动进度。"""
    data = _as_mapping(args[0] if args else {})
    model = build_pdfnav(data)
    state = model["state"]
    search = state["search"]
    page_count = model["page_count"] or 0
    return {
        "page_count": page_count,
        "match_count": search["count"],
        "pages_with_matches": len({m["page_index"] for m in search["matches"]}),
        "match_density": (search["count"] / page_count) if page_count else 0.0,
        "annotation_count": state["annot"]["count"],
        "spread_count": len(state["spread"]["spreads"]),
        "scroll_page": state["scroll"]["page_index"],
        "scale": state["zoom"]["scale"],
    }


def audit_pdfnav(*args) -> dict:
    """审计入口：记录每次调用并可回放，保证可复现。"""
    data = _as_mapping(args[0] if args else {})
    result = validate_pdfnav(data)
    events = _as_sequence(_get(data, "events", "history", default=[]))
    traced = []
    for event in events:
        entry = _as_mapping(event)
        kind = str(_get(entry, "type", "kind", "action", default="unknown"))
        traced.append({"type": kind, "payload": dict(entry)})
    return {"valid": result["valid"], "issues": result["issues"],
            "events": traced, "event_count": len(traced),
            "checksum": _checksum(result)}


def _checksum(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    total = 0
    for char in payload:
        total = (total * 131 + ord(char)) % 0xFFFFFFFF
    return "{0:08x}".format(total)


def fallback_pdfnav(*args) -> dict:
    """任何子计算失败时回退到安全默认值，绝不抛异常。"""
    data = _as_mapping(args[0] if args else {})
    fallback = {"page_index": 0, "page_number": 1, "scroll_y": 0.0,
                "scale": _DEFAULT_SCALE, "matches": [], "annotations": []}
    try:
        model = build_pdfnav(data)
    except Exception as exc:  # pragma: no cover - 防御性
        return {"fallback": True, "reason": type(exc).__name__,
                "value": fallback}
    if model["page_index"] < 0:
        fallback["page_index"] = 0
        return {"fallback": True, "reason": "negative page", "value": fallback}
    return {"fallback": False, "value": {
        "page_index": model["page_index"],
        "page_number": model["page_number"],
        "scroll_y": model["scroll_y"],
        "scale": model["state"]["zoom"]["scale"],
        "matches": model["matches"],
        "annotations": model["state"]["annot"]["annotations"],
    }}


def determinism_pdfnav(*args) -> dict:
    """同输入两次计算结果完全一致（不依赖全局可变状态）。"""
    data = _as_mapping(args[0] if args else {})
    first = build_pdfnav(copy.deepcopy(data))
    second = build_pdfnav(copy.deepcopy(data))
    digest_first = _checksum(first)
    digest_second = _checksum(second)
    return {"deterministic": digest_first == digest_second,
            "checksum": digest_first, "second_checksum": digest_second,
            "runs": 2}


def replay_pdfnav(*args) -> dict:
    """回放事件序列，逐步积累结果，返回终态与轨迹。"""
    data = _as_mapping(args[0] if args else {})
    events = _as_sequence(_get(data, "events", "history", default=[]))
    state: dict[str, Any] = {"page_index": 0, "scale": _DEFAULT_SCALE,
                             "query": "", "doc_id": "default"}
    trail: list[dict] = []
    for event in events:
        entry = _as_mapping(event)
        kind = str(_get(entry, "type", "kind", "action", default=""))
        if kind in ("goto", "jump", "page"):
            state["page_index"] = pdf_page_index(entry)["page_index"]
        elif kind in ("zoom", "scale"):
            state.update(pdf_zoom_anchor(
                dict(entry, old_scale=state["scale"])))
        elif kind in ("search", "find"):
            state["query"] = pdf_search_all(entry)["query"]
        elif kind in ("annot", "annotate"):
            state["annotations"] = pdf_annot_save(entry)["annotations"]
        elif kind in ("open", "load"):
            state["doc_id"] = load_pdfnav(entry)["doc_id"]
        trail.append({"type": kind or "noop", "state": dict(state)})
    return {"events": trail, "event_count": len(trail), "state": state,
            "checksum": _checksum(state)}


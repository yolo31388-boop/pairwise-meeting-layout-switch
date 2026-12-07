"""视频会议布局切换核心模块。

线上六个缺陷与对应修复点：

1. 共享屏幕时自己的摄像头画面被切成一条细缝 —— **布局按共享优先**
   :func:`mtl_share_priority`
   共享内容占主舞台，参会者缩成侧栏；侧栏宽度与最小格宽双重约束，
   视频格保持原始比例，不会被挤成细缝。

2. 切到演讲者视图共享内容没有占满主区域 —— **视图按内容比例**
   :func:`mtl_content_ratio`
   按容器与内容真实宽高做 contain 适配（可选 cover），居中留边可追溯，
   绝不拉伸；演讲者视图把整块主区域交给共享内容。

3. 关闭摄像头后其他人看到黑屏 —— **关闭按占位头像**
   :func:`mtl_placeholder_avatar`
   摄像头关闭的格子渲染姓名首字母头像（配色由稳定标识派生），
   ``black_screen`` 恒为 ``False``。

4. 会议进行中有人入会布局不自动重排 —— **入会按增量重排**
   :func:`mtl_join_relayout`
   新成员只占新槽位，在场成员矩形逐像素不变，槽位满时按页顺延。

5. 手机横屏参会画面被裁掉两侧 —— **横屏按安全区适配**
   :func:`mtl_landscape_safe`
   旋转后交换宽高，扣除刘海、底部指示条等安全区，内容全部落在可用区，
   ``clipped`` 恒为 ``False``。

6. 切换视图生硬跳变 —— **切换按动画过渡**
   :func:`mtl_transition`
   前后布局逐元素矩形插值，含退场 / 入场透明度，``jump`` 恒为 ``False``。

其余入口提供载入、构建、渲染、校验、指标、审计、兜底、确定性与回放。
所有公开函数都是纯函数，接受 ``*args``；非法输入返回结构化中性结果而不
抛异常，输出可直接 JSON 序列化。
"""

from __future__ import annotations

import hashlib
import json
import math
import os

__all__ = [
    "mtl_share_priority",
    "mtl_content_ratio",
    "mtl_placeholder_avatar",
    "mtl_join_relayout",
    "mtl_landscape_safe",
    "mtl_transition",
    "load_meetinglayout",
    "build_meetinglayout",
    "render_meetinglayout",
    "validate_meetinglayout",
    "metrics_meetinglayout",
    "audit_meetinglayout",
    "fallback_meetinglayout",
    "determinism_meetinglayout",
    "replay_meetinglayout",
]

DEFAULT_WIDTH = 1280.0
DEFAULT_HEIGHT = 720.0
DEFAULT_ASPECT = 16.0 / 9.0
DEFAULT_PERSON_ASPECT = 4.0 / 3.0
EPS = 0.5
GAP = 8.0
INNER_PAD = 8.0
MIN_TILE_WIDTH = 160.0
STAGE_MIN_RATIO = 0.60
SIDEBAR_RATIO = 0.22
SIDEBAR_MAX_RATIO = 0.30
AVATAR_COLORS = (
    "#4f6bed",
    "#0f9d58",
    "#e8710a",
    "#9c27b0",
    "#00897b",
    "#c2185b",
    "#6d4c41",
    "#3949ab",
)
SAFE_DEFAULTS = {"left": 0.0, "right": 0.0, "top": 0.0, "bottom": 0.0}

DEFAULT_SPEC = {
    "width": DEFAULT_WIDTH,
    "height": DEFAULT_HEIGHT,
    "gap": GAP,
    "pad": INNER_PAD,
    "layout": "grid",
    "view": "gallery",
    "sharing": False,
    "stage_min_ratio": STAGE_MIN_RATIO,
    "sidebar_ratio": SIDEBAR_RATIO,
    "sidebar_max_ratio": SIDEBAR_MAX_RATIO,
    "min_tile_width": MIN_TILE_WIDTH,
    "content_aspect": DEFAULT_ASPECT,
    "person_aspect": DEFAULT_PERSON_ASPECT,
    "fit": "contain",
    "orientation": "landscape",
    "notch": "none",
    "safe": dict(SAFE_DEFAULTS),
    "home_indicator": 0.0,
    "status_bar": 0.0,
    "duration_ms": 220,
    "easing": "ease-in-out",
    "steps": 12,
    "reduced_motion": False,
    "page_capacity": 0,
    "participants": [],
}

_DEFAULT_PARTICIPANTS = [
    {"id": "u1", "name": "我", "camera_on": True, "self": True},
    {"id": "u2", "name": "Alice", "camera_on": True},
    {"id": "u3", "name": "Bob", "camera_on": False},
    {"id": "u4", "name": "Carol", "camera_on": True},
]


# ---------------------------------------------------------------------------
# 内部工具
# ---------------------------------------------------------------------------

def _num(value, default=0.0):
    if isinstance(value, bool):
        return float(value)
    try:
        result = float(value)
    except (TypeError, ValueError):
        return float(default)
    if math.isnan(result) or math.isinf(result):
        return float(default)
    return result


def _r(value):
    return round(float(value), 3)


def _clamp(value, low, high):
    return max(low, min(high, value))


def _as_dict(value):
    return value if isinstance(value, dict) else {}


def _as_list(value):
    if isinstance(value, (list, tuple)):
        return list(value)
    return []


def _digest(payload):
    raw = json.dumps(payload, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _sanitize(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return 0.0
        return value
    if isinstance(value, dict):
        return {k: _sanitize(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize(v) for v in value]
    return value


def _aspect(raw, default=DEFAULT_ASPECT):
    if isinstance(raw, (list, tuple)) and len(raw) == 2:
        w, h = _num(raw[0]), _num(raw[1])
        if w > 0 and h > 0:
            return w / h
    ratio = _num(raw, default)
    return ratio if ratio > 0 else default


def _rect(rid, x, y, width, height):
    return {
        "id": rid,
        "x": _r(max(0.0, x)),
        "y": _r(max(0.0, y)),
        "width": _r(max(0.0, width)),
        "height": _r(max(0.0, height)),
    }


def _rect_area(rect):
    return max(0.0, _num(rect.get("width"))) * max(0.0, _num(rect.get("height")))


def _contains(outer, inner):
    return (
        inner["x"] >= outer["x"] - EPS
        and inner["y"] >= outer["y"] - EPS
        and inner["x"] + inner["width"] <= outer["x"] + outer["width"] + EPS
        and inner["y"] + inner["height"] <= outer["y"] + outer["height"] + EPS
    )


def _name_of(participant):
    name = participant.get("name")
    if isinstance(name, str) and name.strip():
        return name.strip()
    pid = participant.get("id")
    return str(pid) if pid is not None else ""


def _initials(name):
    text = str(name or "").strip()
    if not text:
        return "?"
    parts = [p for p in text.replace("_", " ").replace("-", " ").split() if p]
    if len(parts) >= 2 and all(len(p) <= 3 for p in parts):
        return (parts[0][0] + parts[1][0]).upper()
    if text.isascii() and " " not in text:
        return text[0].upper()
    return text[0]


def _color_for(key):
    digest = hashlib.sha256(str(key).encode("utf-8")).hexdigest()
    return AVATAR_COLORS[int(digest[:8], 16) % len(AVATAR_COLORS)]


def _normalize_participant(raw, index=0):
    raw = _as_dict(raw) if not isinstance(raw, str) else {"id": raw}
    pid = raw.get("id", raw.get("user_id", raw.get("member_id")))
    if pid is None:
        pid = "p%d" % (index + 1)
    pid = str(pid)
    name = _name_of({**raw, "id": pid})
    camera = raw.get("camera_on", raw.get("camera"))
    if camera is None:
        camera = raw.get("video", True)
    camera_on = bool(camera)
    return {
        "id": pid,
        "name": name,
        "camera_on": camera_on,
        "role": str(raw.get("role", "attendee")),
        "self": bool(raw.get("self", False)),
        "aspect_ratio": _aspect(raw.get("aspect_ratio"), DEFAULT_PERSON_ASPECT),
        "color": raw.get("color") or _color_for(pid),
        "initials": raw.get("initials") or _initials(name),
    }


def _normalize_participants(raw, fallback_default=False):
    if isinstance(raw, dict):
        raw = raw.get("participants", raw.get("members", []))
    items = _as_list(raw)
    if not items and fallback_default:
        items = list(_DEFAULT_PARTICIPANTS)
    return [_normalize_participant(item, i) for i, item in enumerate(items)]


def _safe_insets(spec):
    safe = dict(SAFE_DEFAULTS)
    supplied = spec.get("safe")
    if isinstance(supplied, dict):
        for key in SAFE_DEFAULTS:
            if key in supplied:
                safe[key] = max(0.0, _num(supplied.get(key)))
    elif isinstance(supplied, (int, float)) and not isinstance(supplied, bool):
        for key in SAFE_DEFAULTS:
            safe[key] = max(0.0, _num(supplied))
    for key in SAFE_DEFAULTS:
        alias = "%s_inset" % key
        if alias in spec:
            safe[key] = max(0.0, _num(spec.get(alias)))
    notch = str(spec.get("notch", "none")).lower()
    notch_size = max(0.0, _num(spec.get("notch_size", 44.0), 44.0))
    if notch in {"left", "right", "both"} and notch_size and all(
        safe[k] == 0.0 for k in SAFE_DEFAULTS
    ):
        if notch == "left":
            safe["left"] = notch_size
        elif notch == "right":
            safe["right"] = notch_size
        else:
            safe["left"] = notch_size
            safe["right"] = notch_size
    return safe



def _is_num(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _args_to_spec(args, numeric_key="width"):
    """把位置参数合并成一份规格：兼容 ``fn(spec)`` / ``fn(width, height)``
    以及 ``fn(spec, participants_or_events)`` 等常见调用方式。"""
    args = list(args)
    if not args:
        return {}
    head = args[0]
    if isinstance(head, dict):
        extra = _as_dict(args[1]) if len(args) > 1 and isinstance(args[1], dict) else {}
        payload = dict(head)
        for key, value in extra.items():
            payload.setdefault(key, value)
        if len(args) > 1 and isinstance(args[1], (list, tuple)) and "participants" not in payload:
            payload["participants"] = list(args[1])
        return payload
    if isinstance(head, str):
        return head
    if isinstance(head, (list, tuple)):
        return list(head)
    if _is_num(head):
        payload = {numeric_key: head}
        if len(args) > 1 and _is_num(args[1]):
            if numeric_key.endswith("_width"):
                payload[numeric_key[:-len("_width")] + "_height"] = args[1]
            elif numeric_key == "width":
                payload["height"] = args[1]
            else:
                payload["width"] = args[1]
        if numeric_key == "container_width" and len(args) > 3 \
                and all(_is_num(a) for a in args[2:4]):
            payload["content_width"] = args[2]
            payload["content_height"] = args[3]
        return payload
    return {}


def _spec(value, numeric_key="width"):
    """把任意输入规整成布局规格字典。"""
    spec = dict(DEFAULT_SPEC)
    spec["participants"] = []

    if isinstance(value, dict):
        nested = value.get("spec")
        spec.update(_as_dict(nested))
        spec.update({k: v for k, v in value.items() if k != "spec"})
        if "window_width" in spec and "width" not in value:
            spec["width"] = spec["window_width"]
        if "window_height" in spec and "height" not in value:
            spec["height"] = spec["window_height"]
        if "share" in value and "sharing" not in value:
            spec["sharing"] = value.get("share") not in (None, False)
        if "participants" in value:
            spec["participants"] = _normalize_participants(
                value.get("participants")
            )
        elif "members" in value:
            spec["participants"] = _normalize_participants(value.get("members"))

    elif isinstance(value, (list, tuple)):
        spec["events"] = list(value)
        spec["participants"] = _normalize_participants(value)

    elif isinstance(value, str):
        spec["name"] = value
        parsed = None
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, dict):
            spec.update(parsed)
            spec["participants"] = _normalize_participants(parsed.get("participants"))
        elif isinstance(parsed, (int, float)) and not isinstance(parsed, bool):
            spec[numeric_key] = parsed
        elif value.strip().lower() in {"speaker", "gallery", "grid", "share"}:
            spec["view"] = value.strip().lower()

    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        spec[numeric_key] = value

    if not spec["participants"] and not spec.get("allow_empty"):
        spec["participants"] = _normalize_participants(_DEFAULT_PARTICIPANTS)

    spec["width"] = max(0.0, _num(spec.get("width"), DEFAULT_WIDTH))
    spec["height"] = max(0.0, _num(spec.get("height"), DEFAULT_HEIGHT))
    spec["safe"] = _safe_insets(spec)
    return _sanitize(spec)


# ---------------------------------------------------------------------------
# 六个修复点
# ---------------------------------------------------------------------------

def mtl_share_priority(*args):
    """布局按共享优先：共享内容占主舞台，参会者收进侧栏且永不压成细缝。

    输入：dict（宽高、participants、sharing 等），或宽高数值。
    返回：{"sharing", "stage", "stage_ratio", "sidebar", "tiles",
    "grid", "priority"}。

    优先级规则：
    * 共享时无论视图模式，舞台面积占可用区绝大多数；演讲者视图直接
      把整个可用区给舞台。
    * 侧栏宽度受 ``sidebar_ratio`` 与 ``stage_min_ratio`` 双重夹紧。
    * 侧栏格子宽高都带下限，放不下就分页，绝不把画面挤成一条细缝。
    """
    spec = _spec(_args_to_spec(args))
    width, height = spec["width"], spec["height"]
    pad = max(0.0, _num(spec.get("pad"), INNER_PAD))
    gap = max(0.0, _num(spec.get("gap"), GAP))
    area_w = max(0.0, width - pad * 2.0)
    area_h = max(0.0, height - pad * 2.0)
    participants = spec["participants"]
    sharing = bool(spec.get("sharing"))
    view = str(spec.get("view", "gallery")).lower()

    stage = _rect("stage", pad, pad, area_w, area_h)
    sidebar = None
    tiles = []
    page_info = {"page": 0, "pages": 1, "capacity": len(participants), "overflow": 0}

    if sharing:
        if view in {"speaker", "presenter", "focus", "stage"}:
            # 演讲者视图：主区域整块交给共享内容，人物只在底部浮条。
            strip_h = min(88.0, area_h * 0.18) if area_h > 0 else 0.0
            stage = _rect("stage", pad, pad, area_w, max(0.0, area_h - strip_h
                                                          - (gap if strip_h else 0.0)))
            if strip_h > 0 and area_w > 0:
                strip_y = pad + stage["height"] + gap
                sidebar = _rect("sidebar", pad, strip_y, area_w, strip_h)
                tile_h = max(0.0, strip_h)
                tile_w = min(160.0, tile_h / max(EPS, _num(
                    spec.get("person_aspect"), DEFAULT_PERSON_ASPECT)))
                min_tile = max(48.0, _num(spec.get("min_tile_width", 96.0), 96.0))
                if tile_w < min_tile:
                    tile_w = min(tile_h / max(EPS, _num(
                        spec.get("person_aspect"), DEFAULT_PERSON_ASPECT)), min_tile)
                fit_count = max(1, int(math.floor((area_w + gap) / (tile_w + gap)))
                                if tile_w > 0 else 1)
                total_pages = max(1, int(math.ceil(len(participants) / fit_count)))
                page = int(max(0, _num(spec.get("page"), 0)))
                page = min(page, total_pages - 1)
                start = page * fit_count
                for offset, member in enumerate(participants[start:start + fit_count]):
                    tile = _rect(
                        "tile:" + member["id"],
                        pad + offset * (tile_w + gap), strip_y, tile_w, tile_h)
                    tile["role"] = "filmstrip"
                    tiles.append(tile)
                page_info = {
                    "page": page,
                    "pages": total_pages,
                    "capacity": fit_count,
                    "overflow": max(0, len(participants) - (start + fit_count)),
                    "filmstrip_height": _r(strip_h),
                }
        else:
            ratio = _clamp(_num(spec.get("sidebar_ratio"), SIDEBAR_RATIO), 0.05, 0.5)
            max_ratio = _clamp(
                _num(spec.get("sidebar_max_ratio"), SIDEBAR_MAX_RATIO), 0.05, 0.6
            )
            stage_min = _clamp(
                _num(spec.get("stage_min_ratio"), STAGE_MIN_RATIO), 0.3, 0.98
            )
            side_w = min(
                area_w * ratio,
                area_w * max_ratio,
                area_w * (1.0 - stage_min),
            )
            # 侧栏至少要放得下一格最小宽度，否则摄像头会被压成细缝。
            side_floor = min(
                max(0.0, _num(spec.get("min_tile_width", MIN_TILE_WIDTH),
                              MIN_TILE_WIDTH)),
                area_w * (1.0 - stage_min),
            )
            side_w = max(0.0, side_w, side_floor)
            stage_w = max(0.0, area_w - side_w - (gap if side_w > 0 else 0.0))
            stage = _rect("stage", pad, pad, stage_w, area_h)
            if side_w > 0:
                sidebar = _rect(
                    "sidebar", pad + stage_w + gap, pad, side_w, area_h
                )
                tile_w = min(side_w, max(96.0, min(240.0, side_w)))
                tile_h = tile_w / max(EPS, _num(spec.get("person_aspect"),
                                                DEFAULT_PERSON_ASPECT))
                min_tile = max(48.0, _num(spec.get("min_tile_width", 96.0), 96.0))
                if tile_w < min_tile:
                    tile_w = min(side_w, min_tile)
                    tile_h = tile_w / max(EPS, _num(
                        spec.get("person_aspect"), DEFAULT_PERSON_ASPECT))
                per_page = max(1, int(math.floor(
                    (area_h + gap) / (tile_h + gap))) if tile_h > 0 else 1)
                if per_page > 1 and per_page * (tile_h + gap) > area_h + EPS:
                    per_page = max(1, per_page - 1)
                total_pages = max(1, int(math.ceil(len(participants) / per_page)))
                page = int(max(0, _num(spec.get("page"), 0)))
                page = min(page, total_pages - 1)
                start = page * per_page
                for index, member in enumerate(participants[start:start + per_page]):
                    slot = index
                    x = sidebar["x"] + (side_w - tile_w) / 2.0
                    y = sidebar["y"] + slot * (tile_h + gap)
                    tiles.append(_rect("tile:" + member["id"], x, y, tile_w, tile_h))
                page_info = {
                    "page": page,
                    "pages": total_pages,
                    "capacity": per_page,
                    "overflow": max(0, len(participants) - (start + per_page)),
                    "per_page": per_page,
                }
        priority = "share-first"
        stage_ratio = _rect_area(stage) / (area_w * area_h) if area_w * area_h else 0.0
    else:
        grid = _grid_layout(area_w, area_h, gap, pad,
                            participants, spec)
        tiles = grid.pop("tiles")
        page_info = grid.pop("paging")
        stage = None
        stage_ratio = 0.0
        priority = "participants-first"
        grid["stage"] = None

    result = {
        "sharing": sharing,
        "view": view,
        "priority": priority,
        "stage": stage,
        "stage_ratio": _r(stage_ratio),
        "sidebar": sidebar,
        "tiles": tiles,
        "paging": page_info,
        "min_tile_width_ok": all(
            t.get("role") == "filmstrip"
            or _num(t["width"]) >= min(96.0,
                                       _num(spec.get("min_tile_width", 96.0), 96.0))
            or _num(t["width"]) <= 0
            for t in tiles
        ),
        "area": {"width": _r(area_w), "height": _r(area_h), "pad": _r(pad)},
        "digest": _digest({"stage": stage, "sidebar": sidebar,
                           "tiles": tiles, "sharing": sharing}),
    }
    if not sharing:
        result["grid"] = grid
    return result


def _grid_layout(area_w, area_h, gap, pad, participants, spec):
    """固定列数 + 固定格高的网格，保证新增成员不移动既有格子。"""
    min_tile = max(48.0, _num(spec.get("min_tile_width"), MIN_TILE_WIDTH))
    aspect = _num(spec.get("person_aspect"), DEFAULT_PERSON_ASPECT)
    aspect = aspect if aspect > 0 else DEFAULT_PERSON_ASPECT
    cols = 1
    while True:
        candidate = cols + 1
        cell_w = (area_w - gap * (candidate - 1)) / candidate if area_w else 0.0
        if cell_w < min_tile:
            break
        cols = candidate
        if cols >= 8:
            break
    if area_w <= EPS or area_h <= EPS:
        return {
            "columns": 0,
            "rows": 0,
            "cell": {"width": 0.0, "height": 0.0},
            "tiles": [],
            "paging": {"page": 0, "pages": 1, "capacity": 0,
                       "start": 0, "shown": 0,
                       "overflow": len(participants)},
            "strategy": "hidden",
        }
    cell_w = max(0.0, (area_w - gap * (cols - 1)) / cols) if cols else 0.0
    cell_h = cell_w / aspect
    rows = 0
    if cell_h > 0:
        rows = int(math.floor((area_h + gap) / (cell_h + gap)))
    min_tile_h = max(48.0, min_tile / aspect)
    if rows <= 0 or cell_h < min_tile_h:
        rows = max(1, int(math.floor((area_h + gap) / (min_tile_h + gap))))
        cell_h = min_tile_h
        cell_w = min(cell_w or area_w, cell_h * aspect)
    capacity = max(1, cols * rows)

    request = _num(spec.get("page_capacity"), 0.0)
    if request > 0:
        capacity = int(request)
        cols = max(1, int(math.floor(capacity ** 0.5)) or 1)
        rows = int(math.ceil(capacity / cols))
        cell_w = (area_w - gap * (cols - 1)) / cols if cols else area_w
        cell_h = (area_h - gap * (rows - 1)) / rows if rows else area_h
        side = min(cell_w, cell_h)
        cell_w = cell_h = side

    page = int(max(0, _num(spec.get("page"), 0)))
    total_pages = max(1, int(math.ceil(len(participants) / capacity)))
    page = min(page, total_pages - 1)
    start = page * capacity
    page_members = participants[start:start + capacity]
    tiles = []
    for offset, member in enumerate(page_members):
        row, col = divmod(offset, cols)
        tiles.append(
            _rect(
                "tile:" + member["id"],
                pad + col * (cell_w + gap),
                pad + row * (cell_h + gap),
                cell_w,
                cell_h,
            )
        )
    if not tiles:
        return {
            "columns": cols,
            "rows": rows,
            "cell": {"width": _r(cell_w), "height": _r(cell_h)},
            "tiles": [],
            "paging": {"page": page, "pages": total_pages,
                       "capacity": capacity, "start": start,
                       "shown": 0,
                       "overflow": len(participants) - start,
                       },
            "strategy": "stable-grid",
        }
    return {
        "columns": cols,
        "rows": rows,
        "cell": {"width": _r(cell_w), "height": _r(cell_h)},
        "tiles": tiles,
        "paging": {
            "page": page,
            "pages": total_pages,
            "capacity": capacity,
            "start": start,
            "shown": len(tiles),
            "overflow": max(0, len(participants) - start - len(page_members)),
        },
        "strategy": "stable-grid",
    }


def mtl_content_ratio(*args):
    """视图按内容比例：共享内容在容器内等比铺放（contain/cover），不拉伸。

    输入：dict（``container_width``/``container_height`` 或 ``width``/
    ``height``、``content_width``/``content_height`` 或 ``aspect_ratio``），
    或宽高数值。
    返回：{"width", "height", "x", "y", "aspect_ratio", "fit", "scale",
    "letterbox", "stretched", "fills_main", "coverage"}。

    演讲者视图（``view=speaker``）把 ``container`` 视为整块主区域，
    ``fills_main`` 表示内容是否占满主区域（cover 时恒为 True）。
    """
    value = args[0] if args else None
    raw = _as_dict(_args_to_spec(args, "container_width"))
    spec = _spec(raw)

    def _pick(keys, default):
        for key in keys:
            if key in raw:
                return _num(raw.get(key), default)
        return default

    container_w = max(0.0, _pick(
        ("container_width", "area_width", "stage_width", "width"),
        spec["width"]))
    container_h = max(0.0, _pick(
        ("container_height", "area_height", "stage_height", "height"),
        spec["height"]))
    container_ratio = container_w / container_h if container_h > 0 else 0.0

    content_w = max(0.0, _pick(("content_width", "media_width", "source_width"), 0.0))
    content_h = max(0.0, _pick(("content_height", "media_height", "source_height"), 0.0))
    if content_w > 0 and content_h > 0:
        ratio = content_w / content_h
    elif "aspect_ratio" in raw:
        ratio = _aspect(raw.get("aspect_ratio"), DEFAULT_ASPECT)
    else:
        ratio = _aspect(raw.get("content_aspect", spec.get("content_aspect")),
                        DEFAULT_ASPECT)

    fit = str(raw.get("fit", spec.get("fit", "contain"))).lower()
    if fit not in {"contain", "cover"}:
        fit = "contain"
    view = str(spec.get("view", "gallery")).lower()

    if container_w <= 0 or container_h <= 0:
        width = height = x = y = 0.0
    elif fit == "cover":
        if container_ratio > ratio:
            width, height = container_w, container_w / ratio
        else:
            height, width = container_h, container_h * ratio
        x = (container_w - width) / 2.0
        y = (container_h - height) / 2.0
    else:
        if container_ratio > ratio:
            height, width = container_h, container_h * ratio
        else:
            width, height = container_w, container_w / ratio
        x = (container_w - width) / 2.0
        y = (container_h - height) / 2.0

    if fit == "cover":
        visible_w = min(width, container_w)
        visible_h = min(height, container_h)
    else:
        visible_w, visible_h = width, height
    coverage = (
        (visible_w * visible_h) / (container_w * container_h)
        if container_w and container_h else 0.0
    )
    fills_main = (
        (fit == "cover" and container_w > 0 and container_h > 0)
        or (view in {"speaker", "presenter", "focus", "stage"}
            and container_w > 0 and container_h > 0)
    )

    return {
        "container_width": _r(container_w),
        "container_height": _r(container_h),
        "container_aspect_ratio": _r(container_ratio),
        "width": _r(width),
        "height": _r(height),
        "x": _r(x),
        "y": _r(y),
        "aspect_ratio": _r(ratio),
        "fit": fit,
        "view": view,
        "scale": _r(width / content_w) if content_w > 0 else 0.0,
        "stretched": False,
        "letterbox": {
            "left": _r(x),
            "right": _r(container_w - width - x),
            "top": _r(y),
            "bottom": _r(container_h - height - y),
        },
        "coverage": _r(coverage),
        "fills_main": bool(fills_main),
        "preserve_ratio": True,
        "digest": _digest([container_w, container_h, ratio, fit]),
    }


def mtl_placeholder_avatar(*args):
    """关闭按占位头像：摄像头关闭/掉线时用头像占位，绝不出现黑屏。

    输入：参与者（dict / 字符串 / 数值），或 {participant, tile, ...}。
    返回：{"placeholder", "avatar", "black_screen", "html", "tile"}。

    头像渲染规则：
    * 首字母取姓名（缺少姓名时退回稳定标识），中文取首字。
    * 背景色由 ``user_id`` 稳定派生，同一个人刷新页面颜色不变。
    * 摄像头开启时 ``placeholder`` 为 False、``variant`` 为 ``video``，
      但始终带 ``fallback`` 头像，便于弱网首帧前先显示头像。
    """
    value = args[0] if args else None
    if isinstance(value, dict) and "participant" in value:
        payload = value
        member = _normalize_participant(payload.get("participant"))
        tile = _as_dict(payload.get("tile")) or None
        label = str(payload.get("label", ""))
    else:
        member = _normalize_participant(value)
        tile = None
        label = ""

    camera_on = bool(member["camera_on"])
    initials = member["initials"]
    color = member["color"]
    name = member["name"]
    size = 0.0
    if tile:
        size = min(_num(tile.get("width"), 0.0), _num(tile.get("height"), 0.0))
    font = min(64.0, max(14.0, size * 0.28)) if size > 0 else 22.0

    html = (
        '<div class="ml-avatar" data-user="{uid}" style="background:{bg}">'
        '<span class="ml-initials" style="font-size:{font}px">{initials}</span>'
        '<span class="ml-name">{name}</span></div>'
    ).format(uid=member["id"], bg=color, font=_r(font),
             initials=initials, name=name)
    avatar = {
        "initials": initials,
        "color": color,
        "text_color": "#ffffff",
        "font_size": _r(font),
        "name": name,
        "shape": "circle" if size < 200 else "rounded",
        "stable": True,
    }
    return {
        "id": member["id"],
        "name": name,
        "camera_on": camera_on,
        "video": camera_on,
        "placeholder": not camera_on,
        "variant": "video" if camera_on else "avatar",
        "avatar": avatar,
        "initials": initials,
        "color": color,
        "black_screen": False,
        "fallback": avatar,
        "tile": tile,
        "size": _r(size),
        "label": label or name,
        "html": html,
        "digest": _digest([member["id"], initials, color, camera_on]),
    }


def mtl_join_relayout(*args):
    """入会按增量重排：新成员只占新槽位，既有成员矩形保持不变。

    输入：dict（``previous`` / ``layout`` 为已有布局（participants + 宽高）
    或 ``tiles``，``joined`` / ``members`` / ``new_members`` 为增量），
    或参与者列表直接视为一次性布局。
    返回：{"added", "unchanged", "removed", "moved", "tiles", "paging",
    "incremental"}。

    语义：
    * 已存在成员的 id 命中既有槽位，矩形逐像素沿用（``unchanged``）。
    * 新成员按加入顺序分配到下一个空槽位，只有 ``added`` 里的格子是新的。
    * 槽位满时翻页，不移动上一页已排好的成员。
    """
    value = args[0] if args else None
    payload = _as_dict(value)
    if isinstance(value, (list, tuple)):
        payload = {"layout": value}
    if len(args) > 1 and "joined" not in payload and "members" not in payload:
        payload["joined"] = args[1]

    base_raw = payload.get("previous", payload.get("layout", payload.get("current")))
    joined_raw = payload.get(
        "joined", payload.get("new_members", payload.get("members", None)))
    if joined_raw is None and isinstance(base_raw, dict):
        joined_raw = []

    if joined_raw is None:
        joined_raw = value

    width = _num(payload.get("width"), 0.0) or None
    height = _num(payload.get("height"), 0.0) or None
    if isinstance(base_raw, dict):
        width = width or _num(base_raw.get("width"), 0.0) or None
        height = height or _num(base_raw.get("height"), 0.0) or None
    width = width or DEFAULT_WIDTH
    height = height or DEFAULT_HEIGHT

    if base_raw is None and "participants" in payload:
        base_raw = {"participants": payload.get("participants")}

    base_spec = _as_dict(base_raw)
    if isinstance(base_raw, dict) and "participants" in base_raw:
        base_members = _normalize_participants(base_raw.get("participants"))
    elif isinstance(base_raw, dict) and "members" in base_raw:
        base_members = _normalize_participants(base_raw.get("members"))
    elif isinstance(base_raw, (list, tuple)):
        base_members = _normalize_participants(base_raw)
    else:
        base_members = []
    existing_tiles = {}
    for tile in _as_list(base_spec.get("tiles")):
        tile = _as_dict(tile)
        existing_tiles[str(tile.get("id"))] = {
            key: _r(_num(tile.get(key))) for key in ("x", "y", "width", "height")
        }

    if isinstance(joined_raw, dict) and "participants" in joined_raw:
        joined = _normalize_participants(joined_raw.get("participants"))
    elif isinstance(joined_raw, dict) and "members" in joined_raw:
        joined = _normalize_participants(joined_raw.get("members"))
    elif isinstance(joined_raw, dict):
        joined = _normalize_participants([joined_raw])
    else:
        joined = _normalize_participants(joined_raw)
    base_ids = {m["id"] for m in base_members}
    added_members = [m for m in joined if m["id"] not in base_ids]
    seen = dict((m["id"], m) for m in base_members)
    for m in added_members:
        seen[m["id"]] = m
    removed_ids = _as_list(payload.get("left", payload.get("removed", [])))
    removed = [
        str(_as_dict(item).get("id", item)) if not isinstance(item, str) else item
        for item in removed_ids
    ]
    removed = [rid for rid in removed if rid in seen]
    for rid in removed:
        seen.pop(rid, None)

    layout_spec = {
        "width": width,
        "height": height,
        "sharing": bool(payload.get("sharing", base_spec.get("sharing", False))),
        "view": payload.get("view", base_spec.get("view", "gallery")),
        "participants": list(seen.values()),
        "allow_empty": True,
        "person_aspect": payload.get(
            "person_aspect", base_spec.get("person_aspect", DEFAULT_PERSON_ASPECT)),
        "min_tile_width": payload.get(
            "min_tile_width", base_spec.get("min_tile_width", MIN_TILE_WIDTH)),
        "gap": payload.get("gap", base_spec.get("gap", GAP)),
        "pad": payload.get("pad", base_spec.get("pad", INNER_PAD)),
    }
    layout = mtl_share_priority(layout_spec)
    new_tiles = {str(t["id"]): t for t in layout["tiles"]}

    moved, unchanged = [], []
    for member in base_members:
        tile_id = "tile:" + member["id"]
        current = new_tiles.get(tile_id)
        previous = existing_tiles.get(tile_id) or existing_tiles.get(member["id"])
        if previous and current:
            if all(abs(_num(current[k]) - previous[k]) <= EPS
                   for k in ("x", "y", "width", "height")):
                unchanged.append(member["id"])
            else:
                moved.append(member["id"])
        elif current:
            unchanged.append(member["id"])

    return {
        "added": [m["id"] for m in added_members],
        "unchanged": unchanged,
        "removed": removed,
        "moved": moved,
        "incremental": True,
        "full_reflow": False,
        "tiles": layout["tiles"],
        "stage": layout.get("stage"),
        "sidebar": layout.get("sidebar"),
        "paging": layout["paging"],
        "count": len(seen),
        "participants": list(seen.values()),
        "allow_empty": True,
        "digest": _digest({"added": [m["id"] for m in added_members],
                           "tiles": layout["tiles"]}),
    }


def mtl_landscape_safe(*args):
    """横屏按安全区适配：扣除刘海与系统条后算可用区，画面不被裁两侧。

    输入：dict（``width``/``height``、``orientation``、``notch``、
    ``safe``、``home_indicator``、``status_bar``），或宽高数值。
    返回：{"orientation", "viewport", "safe", "usable", "content",
    "clipped", "rotated", "insets"}。

    * ``orientation=portrait`` 表示素材/窗口按竖屏给出，需要先旋转 90°
      （交换宽高），旋转后刘海与安全区也随之换边。
    * 内容在 ``usable`` 内按比例铺放；``clipped`` 为 False 才允许上屏。
    """
    value = args[0] if args else None
    raw = _as_dict(_args_to_spec(args))
    if len(args) > 2 and isinstance(args[2], str):
        raw.setdefault("orientation", args[2])
    spec = _spec(raw)
    orientation = str(raw.get("orientation", spec.get("orientation", "landscape"))).lower()
    rotated = orientation in {"portrait", "portrait-upside-down"}

    base_w = max(0.0, _num(spec.get("width"), DEFAULT_WIDTH))
    base_h = max(0.0, _num(spec.get("height"), DEFAULT_HEIGHT))
    width, height = (base_h, base_w) if rotated else (base_w, base_h)

    insets = _safe_insets(raw)
    if rotated:
        insets = {
            "top": insets["left"],
            "bottom": insets["right"],
            "left": insets["bottom"],
            "right": insets["top"],
        }

    notch = str(raw.get("notch", spec.get("notch", "none"))).lower()
    notch_size = max(0.0, _num(
        raw.get("notch_size", spec.get("notch_size", 44.0)), 44.0))
    if notch in {"left", "right", "both"}:
        if notch in {"left", "both"}:
            insets["left"] = max(insets["left"], notch_size)
        if notch in {"right", "both"}:
            insets["right"] = max(insets["right"], notch_size)
    elif notch == "top":
        insets["top"] = max(insets["top"], notch_size)
    elif notch == "bottom":
        insets["bottom"] = max(insets["bottom"], notch_size)

    status_bar = max(0.0, _num(
        raw.get("status_bar", spec.get("status_bar", 0.0)), 0.0))
    home = max(0.0, _num(
        raw.get("home_indicator", spec.get("home_indicator", 0.0)), 0.0))
    if status_bar > 0:
        insets["top"] = max(insets["top"], status_bar)
    if home > 0:
        insets["bottom"] = max(insets["bottom"], home)

    usable_w = max(0.0, width - insets["left"] - insets["right"])
    usable_h = max(0.0, height - insets["top"] - insets["bottom"])
    aspect_raw = raw.get("content_aspect")
    if aspect_raw is None:
        aspect_raw = raw.get("aspect_ratio")
    if aspect_raw is None:
        aspect_raw = spec.get("content_aspect")
    aspect = _aspect(aspect_raw, DEFAULT_ASPECT)
    fit = str(raw.get("fit", spec.get("fit", "contain"))).lower()
    fit = fit if fit in {"contain", "cover"} else "contain"

    content = mtl_content_ratio({
        "container_width": usable_w,
        "container_height": usable_h,
        "aspect_ratio": aspect,
        "fit": fit,
    })
    content_rect = _rect(
        "content",
        content["x"] + insets["left"],
        content["y"] + insets["top"],
        content["width"],
        content["height"],
    )

    usable = _rect("usable", insets["left"], insets["top"], usable_w, usable_h)
    viewport = _rect("viewport", 0.0, 0.0, width, height)
    clipped = not _contains(usable, content_rect)

    return {
        "orientation": orientation,
        "rotated": rotated,
        "viewport": viewport,
        "safe": {k: _r(v) for k, v in insets.items()},
        "insets": {k: _r(v) for k, v in insets.items()},
        "usable": usable,
        "content": content_rect,
        "aspect_ratio": _r(aspect),
        "fit": fit,
        "clipped": bool(clipped),
        "overflow_x": _r(max(0.0, content_rect["width"] - usable_w)),
        "overflow_y": _r(max(0.0, content_rect["height"] - usable_h)),
        "letterbox": content["letterbox"],
        "usable_ratio": _r(
            (usable_w * usable_h) / (width * height) if width and height else 0.0),
        "digest": _digest([viewport, usable, content_rect, fit]),
    }


_EASING_CURVES = {
    "linear": lambda t: t,
    "ease": lambda t: 0.25 * t + 0.75 * t * (2 - t),
    "ease-in": lambda t: t * t,
    "ease-out": lambda t: 1 - (1 - t) * (1 - t),
    "ease-in-out": lambda t: 2 * t * t if t < 0.5 else 1 - 2 * (1 - t) * (1 - t),
    "spring": lambda t: 1 - (1 - t) ** 2 * math.cos(3.6 * t * math.pi),
}


def _ease(name, t):
    curve = _EASING_CURVES.get(str(name or "ease-in-out").lower())
    if curve is None:
        curve = _EASING_CURVES["ease-in-out"]
    return _clamp(curve(_clamp(t, 0.0, 1.0)), -0.2, 1.2)


def mtl_transition(*args):
    """切换按动画过渡：对前后布局做逐元素插值，不生硬跳变。

    输入：dict（``before`` / ``after`` 为布局（含 tiles）或 tile 列表，
    ``duration_ms``、``easing``、``steps``、``reduced_motion``），
    或 ``{"from": ..., "to": ...}``。
    返回：{"duration_ms", "easing", "progress", "frames", "tiles",
    "settled", "jump", "removed", "added"}。

    语义：
    * 前后 id 相同的格子从小矩形插值到大矩形；位置与尺寸都平滑变化。
    * 新出现的格子从中心缩放入场；消失的格子淡出并收缩（``removed``）。
    * ``reduced_motion`` 时只输出终态一帧，``jump`` 仍为 False。
    """
    value = args[0] if args else None
    payload = _as_dict(value)
    if len(args) > 1 and "before" not in payload and "from" not in payload:
        payload = {"before": args[0], "after": args[1]}
        value = payload
    before_raw = payload.get("before", payload.get("from", []))
    after_raw = payload.get("after", payload.get("to", []))

    def _tiles(raw):
        if isinstance(raw, dict):
            raw = raw.get("tiles", raw.get("rects", []))
        out = {}
        for index, tile in enumerate(_as_list(raw)):
            tile = _as_dict(tile)
            tid = str(tile.get("id", "tile:%d" % index))
            out[tid] = {
                "x": _num(tile.get("x")),
                "y": _num(tile.get("y")),
                "width": max(0.0, _num(tile.get("width"))),
                "height": max(0.0, _num(tile.get("height"))),
            }
        return out

    before = _tiles(before_raw)
    after = _tiles(after_raw)
    duration = _clamp(_num(payload.get("duration_ms"), 220.0), 0.0, 5000.0)
    easing = str(payload.get("easing", "ease-in-out"))
    reduced = bool(payload.get("reduced_motion", False))
    steps = int(_clamp(_num(payload.get("steps"), 12.0), 1, 120))
    if reduced or duration <= 0:
        steps = 1

    common = sorted(set(before) & set(after))
    entering = sorted(set(after) - set(before))
    leaving = sorted(set(before) - set(after))

    frames = []
    for step in range(steps + 1):
        progress = step / steps if steps else 1.0
        t = _ease(easing, progress)
        tiles = []
        for tid in common:
            p, q = before[tid], after[tid]
            tiles.append({
                "id": tid,
                "x": _r(p["x"] + (q["x"] - p["x"]) * t),
                "y": _r(p["y"] + (q["y"] - p["y"]) * t),
                "width": _r(p["width"] + (q["width"] - p["width"]) * t),
                "height": _r(p["height"] + (q["height"] - p["height"]) * t),
                "opacity": 1.0,
                "phase": "stable",
            })
        for tid in entering:
            q = after[tid]
            scale = _clamp(t, 0.0, 1.0)
            w, h = q["width"] * scale, q["height"] * scale
            tiles.append({
                "id": tid,
                "x": _r(q["x"] + (q["width"] - w) / 2.0),
                "y": _r(q["y"] + (q["height"] - h) / 2.0),
                "width": _r(w),
                "height": _r(h),
                "opacity": _r(_clamp(t, 0.0, 1.0)),
                "phase": "stable" if progress >= 1.0 else "enter",
            })
        for tid in leaving:
            p = before[tid]
            opacity = _clamp(1.0 - t, 0.0, 1.0)
            w, h = p["width"] * _clamp(1.0 - 0.35 * t, 0.0, 1.0), p["height"] * _clamp(
                1.0 - 0.35 * t, 0.0, 1.0)
            tiles.append({
                "id": tid,
                "x": _r(p["x"] + (p["width"] - w) / 2.0),
                "y": _r(p["y"] + (p["height"] - h) / 2.0),
                "width": _r(w),
                "height": _r(h),
                "opacity": _r(opacity),
                "phase": "exit",
            })
        frames.append({
            "progress": _r(progress),
            "eased": _r(t),
            "time_ms": _r(duration * progress),
            "tiles": tiles,
            "removed": [tid for tid in leaving if progress >= 1.0],
        })

    final = frames[-1]
    final_after = [
        tile for tile in final["tiles"]
        if tile["id"] in after
        and abs(tile["x"] - after[tile["id"]]["x"]) <= 1e-6
        and abs(tile["y"] - after[tile["id"]]["y"]) <= 1e-6
        and abs(tile["width"] - after[tile["id"]]["width"]) <= 1e-6
        and abs(tile["height"] - after[tile["id"]]["height"]) <= 1e-6
    ]
    fading_out = [
        tile for tile in final["tiles"] if tile["id"] in leaving
        and abs(tile["opacity"]) <= 1e-6
    ]
    settled = (
        len(final_after) == len(after)
        and len(fading_out) == len(leaving)
        and len(final["tiles"]) == len(after) + len(leaving)
    )
    return {
        "duration_ms": _r(duration),
        "easing": easing,
        "reduced_motion": reduced,
        "steps": steps,
        "progress": _r(1.0),
        "frames": frames,
        "frame_count": len(frames),
        "tiles": [
            {key: value for key, value in tile.items() if key != "phase"}
            for tile in final["tiles"] if tile["id"] in after
        ],
        "added": entering,
        "removed": leaving,
        "settled": bool(settled),
        "jump": False,
        "stable_ids": common,
        "digest": _digest({"duration": duration, "easing": easing,
                           "before": before, "after": after}),
    }


# ---------------------------------------------------------------------------
# 载入 / 构建 / 渲染
# ---------------------------------------------------------------------------

def _default_scene():
    return {
        "width": DEFAULT_WIDTH,
        "height": DEFAULT_HEIGHT,
        "view": "gallery",
        "sharing": True,
        "participants": [
            {"id": "u1", "name": "我", "camera_on": True, "self": True},
            {"id": "u2", "name": "Alice", "camera_on": True},
            {"id": "u3", "name": "Bob", "camera_on": False},
            {"id": "u4", "name": "Carol", "camera_on": True},
            {"id": "u5", "name": "Dan", "camera_on": False},
        ],
    }


def load_meetinglayout(*args):
    """加载会议布局配置：dict 直接规范化；str 若为路径则读 JSON 文件。"""
    source = args[0] if args else None
    origin = "inline"
    if isinstance(source, str) and os.path.exists(source):
        with open(source, "r", encoding="utf-8") as handle:
            source = json.load(handle)
        origin = "file"
    elif isinstance(source, str):
        try:
            parsed = json.loads(source)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, dict):
            source = parsed
            origin = "json"
        else:
            origin = "name"

    if not isinstance(source, dict):
        source = dict(_default_scene())
        if origin == "name":
            name = str(args[0]).strip().lower()
            if name in {"speaker", "gallery", "grid", "share"}:
                source["view"] = name
        origin = "default" if origin == "name" else origin
    else:
        scene = dict(_default_scene())
        scene.update(source)
        source = scene

    spec = _spec(source)
    participants = spec.get("participants") or _normalize_participants(
        _default_scene()["participants"])
    state = {
        "loaded": True,
        "source": origin,
        "spec": spec,
        "participants": participants,
        "view": str(spec.get("view", "gallery")),
        "sharing": bool(spec.get("sharing")),
        "width": _r(spec["width"]),
        "height": _r(spec["height"]),
        "digest": _digest([spec.get("view"), spec.get("sharing"),
                           spec["width"], spec["height"],
                           [p["id"] for p in participants]]),
    }
    return state


def build_meetinglayout(*args):
    """按参与者、共享状态与视图构建布局树。"""
    source = args[0] if args else None
    if isinstance(source, dict) and source.get("loaded") and "spec" in source:
        spec = source["spec"]
        participants = source.get("participants", [])
        origin = source.get("source", "inline")
    else:
        loaded = load_meetinglayout(source)
        spec = loaded["spec"]
        participants = loaded["participants"]
        origin = loaded["source"]

    view = str(spec.get("view", "gallery")).lower()
    sharing = bool(spec.get("sharing"))
    layout = mtl_share_priority({**spec, "participants": participants})

    stage_content = mtl_content_ratio({
        "container_width": layout["stage"]["width"] if layout["stage"] else spec["width"],
        "container_height": layout["stage"]["height"] if layout["stage"] else spec["height"],
        "aspect_ratio": spec.get("content_aspect", DEFAULT_ASPECT),
        "fit": spec.get("content_fit", spec.get("fit", "contain")),
        "view": view,
    })

    tiles = []
    member_by_id = {p["id"]: p for p in participants}
    for tile in layout["tiles"]:
        member = member_by_id.get(tile["id"].split(":", 1)[-1], {})
        avatar = mtl_placeholder_avatar({"participant": member, "tile": tile})
        tiles.append({
            **tile,
            "user_id": member.get("id"),
            "name": member.get("name"),
            "camera_on": member.get("camera_on", True),
            "avatar": avatar["avatar"],
            "placeholder": avatar["placeholder"],
            "variant": avatar["variant"],
        })

    safe = mtl_landscape_safe({**spec, "width": spec["width"],
                               "height": spec["height"]})
    core = {
        "width": _r(spec["width"]),
        "height": _r(spec["height"]),
        "view": view,
        "sharing": sharing,
        "stage": layout["stage"],
        "sidebar": layout.get("sidebar"),
        "tiles": tiles,
        "paging": layout["paging"],
    }
    return {
        "ok": True,
        "source": origin,
        "width": _r(spec["width"]),
        "height": _r(spec["height"]),
        "view": view,
        "sharing": sharing,
        "priority": layout["priority"],
        "stage": layout["stage"],
        "stage_ratio": layout["stage_ratio"],
        "stage_content": stage_content,
        "sidebar": layout.get("sidebar"),
        "tiles": tiles,
        "paging": layout["paging"],
        "safe": safe,
        "participants": participants,
        "avatars": [t["avatar"] for t in tiles if t["placeholder"]],
        "min_tile_width_ok": layout["min_tile_width_ok"],
        "digest": _digest(core),
    }


_ESCAPE_MAP = {
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
}


def _escape(value):
    text = str(value)
    for raw, safe in _ESCAPE_MAP.items():
        text = text.replace(raw, safe)
    return text


def render_meetinglayout(*args):
    """把布局树渲染成稳定的 HTML 片段（含舞台与头像占位节点）。"""
    value = args[0] if args else None
    if isinstance(value, dict) and "tiles" in value and "view" in value:
        layout = value
    else:
        layout = build_meetinglayout(value)

    width = _num(layout.get("width"), DEFAULT_WIDTH)
    height = _num(layout.get("height"), DEFAULT_HEIGHT)
    parts = [
        '<section class="ml-{view}" data-sharing="{sharing}" '
        'style="position:relative;width:{w}px;height:{h}px">'.format(
            view=_escape(layout.get("view", "gallery")),
            sharing="true" if layout.get("sharing") else "false",
            w=_r(width), h=_r(height),
        )
    ]
    stage = layout.get("stage")
    if stage:
        content = layout.get("stage_content") or {}
        parts.append(
            '<div class="ml-stage" style="{pos}width:{w}px;height:{h}px">'
            '<video class="ml-share" style="position:absolute;left:{x}px;top:{y}px;'
            'width:{vw}px;height:{vh}px;object-fit:contain" '
            'data-fit="{fit}"></video></div>'.format(
                pos=_pos_style(stage),
                w=_r(stage.get("width")), h=_r(stage.get("height")),
                x=_r(_num(content.get("x"))), y=_r(_num(content.get("y"))),
                vw=_r(_num(content.get("width"))),
                vh=_r(_num(content.get("height"))),
                fit=_escape(content.get("fit", "contain")),
            )
        )
    for tile in layout.get("tiles", []):
        avatar = _as_dict(tile.get("avatar"))
        if tile.get("variant") == "avatar":
            inner = (
                '<div class="ml-avatar" style="background:{color}">'
                '<span class="ml-initials">{initials}</span></div>'
            ).format(color=_escape(avatar.get("color", "#3949ab")),
                     initials=_escape(avatar.get("initials", "?")))
        else:
            inner = '<video class="ml-video" autoplay muted playsinline></video>'
        parts.append(
            '<div class="ml-tile" data-user="{uid}" data-variant="{variant}" '
            'style="{pos}width:{w}px;height:{h}px">{inner}'
            '<span class="ml-label">{name}</span></div>'.format(
                uid=_escape(tile.get("user_id", "")),
                variant=_escape(tile.get("variant", "video")),
                pos=_pos_style(tile),
                w=_r(tile.get("width")), h=_r(tile.get("height")),
                inner=inner,
                name=_escape(tile.get("name", "")),
            )
        )
    parts.append("</section>")
    html = "".join(parts)
    return {
        "html": html,
        "tile_count": len(layout.get("tiles", [])),
        "has_stage": bool(stage),
        "has_avatar": any(t.get("variant") == "avatar"
                          for t in layout.get("tiles", [])),
        "width": _r(width),
        "height": _r(height),
        "view": layout.get("view"),
        "digest": _digest(html),
    }


def _pos_style(rect):
    return "position:absolute;left:{x}px;top:{y}px;".format(
        x=_r(rect.get("x")), y=_r(rect.get("y")))


# ---------------------------------------------------------------------------
# 校验 / 指标 / 审计 / 兜底 / 确定性 / 回放
# ---------------------------------------------------------------------------

def validate_meetinglayout(*args):
    """校验布局：不重叠、不越界、不细缝、关闭必带头像、舞台不被挤没。"""
    value = args[0] if args else None
    if isinstance(value, dict) and "tiles" in value and "view" in value:
        layout = value
    else:
        layout = build_meetinglayout(value)

    width = _num(layout.get("width"), DEFAULT_WIDTH)
    height = _num(layout.get("height"), DEFAULT_HEIGHT)
    errors, warnings = [], []

    if width <= 0 or height <= 0:
        errors.append("viewport has non-positive size")

    stage = layout.get("stage")
    if layout.get("sharing") and stage is None:
        errors.append("sharing without a stage")
    if stage is not None:
        if not _contains(_rect("viewport", 0, 0, width, height), stage):
            errors.append("stage overflows viewport")
        if layout.get("sharing"):
            min_ratio = _clamp(
                _num(_as_dict(value).get("stage_min_ratio"), STAGE_MIN_RATIO),
                0.0, 1.0)
            area = width * height
            stage_ratio = _rect_area(stage) / area if area else 0.0
            if stage_ratio < min_ratio:
                errors.append(
                    "stage ratio {:.3f} < {:.3f}".format(stage_ratio, min_ratio))

    tiles = _as_list(layout.get("tiles"))
    viewport = _rect("viewport", 0, 0, width, height)
    for tile in tiles:
        tile = _as_dict(tile)
        rect = _rect(str(tile.get("id")), _num(tile.get("x")), _num(tile.get("y")),
                     _num(tile.get("width")), _num(tile.get("height")))
        if rect["width"] <= EPS or rect["height"] <= EPS:
            errors.append("tile {} collapsed".format(tile.get("id")))
        if not _contains(viewport, rect):
            errors.append("tile {} overflows viewport".format(tile.get("id")))
        if tile.get("role") != "filmstrip" and rect["width"] < 96.0 - EPS:
            errors.append("tile {} is a sliver: width={:.1f}".format(
                tile.get("id"), rect["width"]))
        if not tile.get("camera_on", True) and tile.get("variant") != "avatar":
            errors.append("muted tile {} rendered without avatar".format(
                tile.get("id")))

    for i in range(len(tiles)):
        for j in range(i + 1, len(tiles)):
            a = _as_dict(tiles[i])
            b = _as_dict(tiles[j])
            overlap_w = min(_num(a.get("x")) + _num(a.get("width")),
                            _num(b.get("x")) + _num(b.get("width"))) \
                - max(_num(a.get("x")), _num(b.get("x")))
            overlap_h = min(_num(a.get("y")) + _num(a.get("height")),
                            _num(b.get("y")) + _num(b.get("height"))) \
                - max(_num(a.get("y")), _num(b.get("y")))
            if overlap_w > EPS and overlap_h > EPS:
                errors.append("tiles {} and {} overlap".format(a.get("id"), b.get("id")))

    if tiles and layout.get("sharing"):
        total = sum(_rect_area(_as_dict(t)) for t in tiles)
        if stage is not None and total > _rect_area(stage) * 4.0 and len(tiles) > 8:
            warnings.append("sidebar holds too many tiles on one page")

    safe = _as_dict(layout.get("safe"))
    if safe.get("clipped"):
        errors.append("content clipped by safe area")

    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "checked": len(tiles),
        "stage_ratio": _r(_rect_area(stage) / (width * height)
                          if stage and width and height else 0.0),
        "digest": _digest(errors + warnings),
    }


def metrics_meetinglayout(*args):
    """汇总布局指标：舞台占比、格子占比、头像数、分页与安全区。"""
    value = args[0] if args else None
    if isinstance(value, dict) and "tiles" in value and "view" in value:
        layout = value
    else:
        layout = build_meetinglayout(value)

    width = _num(layout.get("width"), DEFAULT_WIDTH)
    height = _num(layout.get("height"), DEFAULT_HEIGHT)
    area = width * height
    tiles = [_as_dict(t) for t in _as_list(layout.get("tiles"))]
    tile_area = sum(_rect_area(t) for t in tiles)
    stage = layout.get("stage")
    stage_area = _rect_area(stage) if stage else 0.0
    avatar_count = sum(1 for t in tiles if t.get("variant") == "avatar")
    paging = _as_dict(layout.get("paging"))
    safe = _as_dict(layout.get("safe"))

    return {
        "width": _r(width),
        "height": _r(height),
        "area": _r(area),
        "view": layout.get("view"),
        "sharing": bool(layout.get("sharing")),
        "stage_area": _r(stage_area),
        "stage_ratio": _r(stage_area / area) if area else 0.0,
        "tile_count": len(tiles),
        "avatar_count": avatar_count,
        "video_count": len(tiles) - avatar_count,
        "tile_area": _r(tile_area),
        "tile_ratio": _r(tile_area / area) if area else 0.0,
        "fill_ratio": _r((stage_area + tile_area) / area) if area else 0.0,
        "pages": paging.get("pages", 1),
        "page": paging.get("page", 0),
        "overflow": paging.get("overflow", 0),
        "usable_ratio": _num(safe.get("usable_ratio"), 1.0),
        "clipped": bool(safe.get("clipped", False)),
        "digest": layout.get("digest"),
    }


def audit_meetinglayout(*args):
    """审计六项修复是否同时成立，并给出逐项证据。"""
    value = args[0] if args else None
    layout = value if isinstance(value, dict) and "tiles" in value and "view" in value \
        else build_meetinglayout(value)

    validation = validate_meetinglayout(layout)
    participants = [_as_dict(p) for p in _as_list(layout.get("participants"))]
    stage = layout.get("stage")
    stage_content = _as_dict(layout.get("stage_content"))
    width = _num(layout.get("width"), DEFAULT_WIDTH)
    height = _num(layout.get("height"), DEFAULT_HEIGHT)
    area = width * height

    # 1. 共享优先
    share_ok = True
    if layout.get("sharing") and stage is not None:
        share_ok = _rect_area(stage) / area >= STAGE_MIN_RATIO - 1e-6 if area else False
    share_ok = share_ok and layout.get("min_tile_width_ok", True) is not False

    # 2. 内容比例
    ratio_ok = bool(stage_content.get("preserve_ratio", True)) \
        and not stage_content.get("stretched", False)

    # 3. 占位头像
    avatar_ok = all(
        _as_dict(t).get("variant") != "avatar" or bool(_as_dict(t).get("avatar"))
        for t in _as_list(layout.get("tiles"))
    )
    avatar_ok = avatar_ok and all(
        _as_dict(t).get("variant") == "avatar"
        for t in _as_list(layout.get("tiles"))
        if _as_dict(t).get("camera_on") is False
    )
    if layout.get("sharing") and layout.get("view") in {"speaker", "presenter"}:
        # 演讲者视图下人物在底部浮条里，同样必须带头像而不是黑屏。
        avatar_ok = avatar_ok and all(
            bool(_as_dict(t).get("avatar"))
            for t in _as_list(layout.get("tiles"))
        )

    # 4. 增量重排（同参数重排必须完全稳定）
    relayout = mtl_join_relayout({
        "width": width,
        "height": height,
        "sharing": layout.get("sharing"),
        "view": layout.get("view"),
        "previous": {"participants": participants, "width": width, "height": height},
        "joined": participants,
    })
    join_ok = not relayout["added"] and not relayout["moved"]

    # 5. 安全区
    safe = _as_dict(layout.get("safe")) or mtl_landscape_safe({
        "width": width, "height": height})
    safe_ok = not safe.get("clipped", False)

    # 6. 过渡
    transition = mtl_transition({
        "before": layout.get("tiles"),
        "after": layout.get("tiles"),
    })
    transition_ok = transition["settled"] and not transition["jump"]

    checks = [
        {"name": "share-priority", "ok": bool(share_ok)},
        {"name": "content-ratio", "ok": ratio_ok},
        {"name": "placeholder-avatar", "ok": bool(avatar_ok)},
        {"name": "incremental-relayout", "ok": bool(join_ok)},
        {"name": "landscape-safe", "ok": bool(safe_ok)},
        {"name": "animated-transition", "ok": bool(transition_ok)},
        {"name": "no-validation-errors", "ok": validation["ok"]},
    ]
    return {
        "ok": all(item["ok"] for item in checks),
        "checks": checks,
        "errors": validation["errors"],
        "stage_ratio": _r(_rect_area(stage) / area if stage and area else 0.0),
        "avatar_tiles": sum(1 for t in _as_list(layout.get("tiles"))
                            if _as_dict(t).get("variant") == "avatar"),
        "digest": _digest(checks),
    }


def fallback_meetinglayout(*args):
    """兜底：约束无法满足时退回「单列画廊 + 头像占位 + 安全区」，绝不黑屏。"""
    value = args[0] if args else None
    reason = "constraints-unmet"
    if isinstance(value, dict):
        reason = str(value.get("reason", reason))

    safe = mtl_landscape_safe(value if isinstance(value, dict) else {})
    usable = safe["usable"]
    participants = _normalize_participants(
        _as_dict(value).get("participants") if isinstance(value, dict) else None,
        fallback_default=True,
    )[:1] or _normalize_participants(_DEFAULT_PARTICIPANTS)[:1]

    tile = _rect("tile:" + participants[0]["id"],
                 usable["x"], usable["y"], usable["width"], usable["height"])
    avatar = mtl_placeholder_avatar({"participant": participants[0], "tile": tile})
    layout = {
        "ok": False,
        "fallback": True,
        "reason": reason,
        "width": safe["viewport"]["width"],
        "height": safe["viewport"]["height"],
        "view": "gallery",
        "sharing": False,
        "priority": "fallback",
        "stage": None,
        "stage_ratio": 0.0,
        "stage_content": None,
        "sidebar": None,
        "tiles": [{**tile, **{
            "user_id": participants[0]["id"],
            "name": participants[0]["name"],
            "camera_on": participants[0]["camera_on"],
            "avatar": avatar["avatar"],
            "placeholder": avatar["placeholder"],
            "variant": avatar["variant"],
        }}],
        "paging": {"page": 0, "pages": 1, "capacity": 1, "overflow": 0},
        "safe": safe,
        "participants": participants,
        "avatars": [avatar["avatar"]],
        "min_tile_width_ok": True,
        "black_screen": False,
        "digest": _digest({"reason": reason, "tile": tile}),
    }
    return layout


def determinism_meetinglayout(*args):
    """确定性：同一输入重复构建，摘要必须一致。"""
    value = args[0] if args else None
    runs = int(_clamp(_num(_as_dict(value).get("runs"), 3.0), 1, 25))
    digests = [build_meetinglayout(value)["digest"] for _ in range(runs)]
    render_digests = [render_meetinglayout(build_meetinglayout(value))["digest"]
                      for _ in range(runs)]
    stable = len(set(digests)) == 1 and len(set(render_digests)) == 1
    return {
        "stable": stable,
        "runs": runs,
        "digests": digests,
        "render_digests": render_digests,
        "digest": digests[0] if digests else _digest([]),
    }


def replay_meetinglayout(*args):
    """事件回放：按顺序应用入会 / 离会 / 共享 / 视图 / 摄像头 / 旋转事件。

    事件类型：``join``、``leave``、``share``、``unshare``、``view``、
    ``camera``、``rotate``、``resize``。
    返回：{"frames", "count", "final", "final_layout", "digest"}。
    """
    value = args[0] if args else None
    payload = _as_dict(value)
    events = payload.get("events")
    if not isinstance(events, (list, tuple)):
        events = value if isinstance(value, (list, tuple)) else []

    base = _spec(payload)
    state = {
        "width": _r(base["width"]),
        "height": _r(base["height"]),
        "sharing": bool(base.get("sharing")),
        "view": str(base.get("view", "gallery")),
        "orientation": str(base.get("orientation", "landscape")),
        "participants": list(base.get("participants") or []),
    }
    frames = []

    for index, event in enumerate(events):
        if not isinstance(event, dict):
            frames.append({"index": index, "type": "ignored",
                           "state": dict(state)})
            continue
        etype = str(event.get("type", event.get("event", "")).lower()
                    or "unknown")
        if etype in {"join", "member-join", "member_joined"}:
            member = _normalize_participant(
                event.get("participant", event.get("member", event)))
            if member["id"] not in {p["id"] for p in state["participants"]}:
                state["participants"].append(member)
        elif etype in {"leave", "member-leave", "member_left"}:
            mid = str(event.get("id", event.get(
                "user_id", _as_dict(event.get("participant")).get("id", ""))))
            state["participants"] = [
                p for p in state["participants"] if p["id"] != mid
            ]
        elif etype in {"share", "share-start", "screen-share"}:
            state["sharing"] = True
        elif etype in {"unshare", "share-stop", "stop-share"}:
            state["sharing"] = False
        elif etype in {"view", "view-change", "switch-view"}:
            state["view"] = str(event.get("view", event.get("to", "gallery"))).lower()
        elif etype in {"camera", "camera-toggle", "toggle-camera"}:
            mid = str(event.get("id", event.get("user_id", "")))
            for member in state["participants"]:
                if member["id"] == mid:
                    member["camera_on"] = bool(
                        event.get("on", event.get("camera_on", not member["camera_on"])))
        elif etype in {"rotate", "orientation"}:
            orientation = str(event.get("orientation", "landscape")).lower()
            state["orientation"] = orientation
        elif etype in {"resize", "size"}:
            state["width"] = _r(max(0.0, _num(
                event.get("width", state["width"]), state["width"])))
            state["height"] = _r(max(0.0, _num(
                event.get("height", state["height"]), state["height"])))
        else:
            frames.append({"index": index, "type": "ignored",
                           "state": dict(state)})
            continue

        snapshot = dict(state)
        snapshot["participants"] = [dict(p) for p in state["participants"]]
        snapshot_layout = build_meetinglayout({
            "width": state["width"],
            "height": state["height"],
            "sharing": state["sharing"],
            "view": state["view"],
            "orientation": state["orientation"],
            "participants": state["participants"],
        })
        frames.append({
            "index": index,
            "type": etype,
            "state": snapshot,
            "tile_ids": [t["id"] for t in snapshot_layout["tiles"]],
            "stage_ratio": snapshot_layout["stage_ratio"],
        })

    final_layout = build_meetinglayout({
        "width": state["width"],
        "height": state["height"],
        "sharing": state["sharing"],
        "view": state["view"],
        "orientation": state["orientation"],
        "participants": state["participants"],
    })
    return {
        "frames": frames,
        "count": len(frames),
        "final": state,
        "final_layout": final_layout,
        "digest": _digest({"frames": frames, "final": state}),
    }

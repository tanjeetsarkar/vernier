"""Deterministic pure-Python SVG (+ optional CairoSVG PNG) renderer for all 27 `VizType` specs.

Zero headless browser, zero CDN calls, zero external URLs — safe inside hardened read-only
Kubernetes pods (`readOnlyRootFilesystem: true`, `capabilities.drop: [ALL]`, strict NetworkPolicy).
"""

from __future__ import annotations

import html
import itertools
import json
import math
from functools import lru_cache
from pathlib import Path
from typing import Any

from vernier_contracts.reports_v2 import RichVizSpec

PALETTE = (
    "#0F766E",  # deep teal (brand)
    "#B45309",  # brass accent
    "#1E40AF",  # slate blue
    "#6B7280",  # neutral slate
    "#1A7F37",  # ok green
    "#CF222E",  # danger red
    "#7C3AED",  # muted violet
    "#0891B2",  # cyan
)
INK = "#1A1F24"
MUTED = "#57606A"
GRID = "#E5E9EE"
SURFACE = "#FFFFFF"
SUBTLE = "#F6F8FA"
GEO_ASSET = Path(__file__).resolve().parent / "assets" / "worldMini.json"


def _esc(val: Any) -> str:
    return html.escape("" if val is None else str(val), quote=True)


def _num(val: Any, default: float = 0.0) -> float:
    if isinstance(val, bool) or val is None:
        return default
    if isinstance(val, int | float):
        return float(val) if math.isfinite(val) else default
    try:
        cleaned = str(val).replace(",", "").replace("$", "").replace("%", "").strip()
        parsed = float(cleaned)
        return parsed if math.isfinite(parsed) else default
    except ValueError:
        return default


def _fmt(val: float) -> str:
    if abs(val) >= 1_000_000:
        return f"{val / 1_000_000:.1f}M"
    if abs(val) >= 1_000:
        return f"{val / 1_000:.1f}k"
    if val == int(val):
        return str(int(val))
    return f"{val:.1f}"


def _trunc(label: Any, max_len: int = 16) -> str:
    s = str(label or "")
    return s if len(s) <= max_len else s[: max_len - 1] + "…"


def _keys_of(rows: list[dict[str, Any]]) -> list[str]:
    seen: list[str] = []
    for row in rows:
        for k in row:
            if k not in seen:
                seen.append(k)
    return seen


def _y_fields(enc: dict[str, Any], rows: list[dict[str, Any]], x_key: str) -> list[str]:
    raw = enc.get("y") or enc.get("series")
    if isinstance(raw, list) and raw:
        return [str(v) for v in raw]
    if isinstance(raw, str) and raw.strip():
        return [raw.strip()]
    others = [k for k in _keys_of(rows) if k != x_key]
    nums = [k for k in others if any(isinstance(r.get(k), int | float) and not isinstance(r.get(k), bool) for r in rows)]
    return (nums or others or ["value"])[:6]


def _svg_wrap(width: int, height: int, title: str, subtitle: str | None, body: str) -> str:
    head = (
        f'<text x="16" y="24" font-family="Liberation Sans, DejaVu Sans, Arial, sans-serif" '
        f'font-size="13" font-weight="700" fill="{INK}">{_esc(title)}</text>'
    )
    if subtitle:
        head += (
            f'<text x="16" y="40" font-family="Liberation Sans, DejaVu Sans, Arial, sans-serif" '
            f'font-size="10" fill="{MUTED}">{_esc(_trunc(subtitle, 96))}</text>'
        )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="{width}" height="{height}" role="img" aria-label="{_esc(title)}">'
        f'<rect x="0" y="0" width="{width}" height="{height}" rx="8" fill="{SURFACE}" stroke="{GRID}" stroke-width="1"/>'
        f"{head}{body}</svg>"
    )


def _legend(names: list[str], x: int, y: int) -> str:
    if len(names) <= 1:
        return ""
    parts: list[str] = []
    cx = x
    for i, name in enumerate(names[:6]):
        color = PALETTE[i % len(PALETTE)]
        label = _trunc(name, 14)
        parts.append(f'<rect x="{cx}" y="{y - 8}" width="9" height="9" rx="2" fill="{color}"/>')
        parts.append(
            f'<text x="{cx + 13}" y="{y}" font-family="Liberation Sans, DejaVu Sans, Arial, sans-serif" '
            f'font-size="9.5" fill="{MUTED}">{_esc(label)}</text>'
        )
        cx += max(66, 22 + len(label) * 6)
    return "".join(parts)


def _grid_axes(x0: float, y0: float, pw: float, ph: float, min_v: float, max_v: float, ticks: int = 4) -> str:
    span = (max_v - min_v) or 1.0
    parts: list[str] = []
    for i in range(ticks + 1):
        frac = i / ticks
        yy = y0 + ph - frac * ph
        val = min_v + frac * span
        parts.append(f'<line x1="{x0:.1f}" y1="{yy:.1f}" x2="{x0 + pw:.1f}" y2="{yy:.1f}" stroke="{GRID}" stroke-width="1"/>')
        parts.append(
            f'<text x="{x0 - 6:.1f}" y="{yy + 3:.1f}" text-anchor="end" '
            f'font-family="Liberation Sans, DejaVu Sans, Arial, sans-serif" font-size="9" fill="{MUTED}">{_esc(_fmt(val))}</text>'
        )
    parts.append(f'<line x1="{x0:.1f}" y1="{y0 + ph:.1f}" x2="{x0 + pw:.1f}" y2="{y0 + ph:.1f}" stroke="{MUTED}" stroke-width="0.8"/>')
    return "".join(parts)


def _x_labels(cats: list[str], x0: float, y_base: float, pw: float) -> str:
    if not cats:
        return ""
    step = max(1, math.ceil(len(cats) / 8))
    parts: list[str] = []
    slot = pw / max(1, len(cats))
    for i, cat in enumerate(cats):
        if i % step != 0 and i != len(cats) - 1:
            continue
        cx = x0 + i * slot + slot / 2
        parts.append(
            f'<text x="{cx:.1f}" y="{y_base + 14:.1f}" text-anchor="middle" '
            f'font-family="Liberation Sans, DejaVu Sans, Arial, sans-serif" font-size="9" fill="{MUTED}">{_esc(_trunc(cat, 11))}</text>'
        )
    return "".join(parts)


def _render_lines(rows: list[dict[str, Any]], x_key: str, y_keys: list[str], viz_type: str, width: int, height: int, top: float) -> str:
    x0, y0, pw, ph = 54.0, top + 14, width - 74.0, height - top - 46
    cats = [str(r.get(x_key, "")) for r in rows]
    is_area = viz_type in ("area", "stacked_area")
    stacked = viz_type == "stacked_area"
    is_step = viz_type == "step_line"

    series_vals: list[list[float]] = [[_num(r.get(k)) for r in rows] for k in y_keys]
    if stacked and rows:
        totals = [sum(max(0.0, s[i]) for s in series_vals) for i in range(len(rows))]
        min_v, max_v = 0.0, max(totals or [1.0]) or 1.0
    else:
        flat = [v for s in series_vals for v in s]
        min_v = min(0.0, *(flat or [0.0]))
        max_v = max(*(flat or [1.0]), min_v + 1.0)
    span = (max_v - min_v) or 1.0

    def px(idx: int) -> float:
        return x0 + (pw / 2 if len(cats) == 1 else idx * pw / (len(cats) - 1))

    def py(val: float) -> float:
        return y0 + ph - ((val - min_v) / span) * ph

    parts = [_legend(y_keys, int(x0), int(top + 2)), _grid_axes(x0, y0, pw, ph, min_v, max_v)]
    cumulative = [0.0] * len(rows)
    for si, vals in enumerate(series_vals):
        color = PALETTE[si % len(PALETTE)]
        top_pts: list[tuple[float, float]] = []
        base_pts: list[tuple[float, float]] = []
        for i, v in enumerate(vals):
            hi = cumulative[i] + max(0.0, v) if stacked else v
            lo = cumulative[i] if stacked else 0.0
            if stacked:
                cumulative[i] = hi
            top_pts.append((px(i), py(hi)))
            base_pts.append((px(i), py(max(min_v, lo))))
        if is_step and len(top_pts) > 1:
            stepped: list[tuple[float, float]] = [top_pts[0]]
            for a, b in itertools.pairwise(top_pts):
                stepped.append((b[0], a[1]))
                stepped.append(b)
            line_pts = stepped
        else:
            line_pts = top_pts
        d_line = " ".join(f"{'M' if i == 0 else 'L'}{x:.1f},{y:.1f}" for i, (x, y) in enumerate(line_pts))
        if is_area and line_pts:
            back = " ".join(f"L{x:.1f},{y:.1f}" for x, y in reversed(base_pts))
            parts.append(f'<path d="{d_line} {back} Z" fill="{color}" fill-opacity="0.20"/>')
        parts.append(f'<path d="{d_line}" fill="none" stroke="{color}" stroke-width="2" stroke-linejoin="round"/>')
        if len(top_pts) <= 20:
            for x, y in top_pts:
                parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="2.6" fill="{color}"/>')
    parts.append(_x_labels(cats, x0, y0 + ph, pw))
    return "".join(parts)


def _render_bars(rows: list[dict[str, Any]], x_key: str, y_keys: list[str], viz_type: str, width: int, height: int, top: float) -> str:
    cats = [str(r.get(x_key, "")) for r in rows]
    stacked = viz_type == "stacked_bar"
    horizontal = viz_type == "horizontal_bar"
    if horizontal:
        x0, y0, pw, ph = 112.0, top + 12, width - 134.0, height - top - 36
        vals = [_num(r.get(y_keys[0])) for r in rows]
        max_v = max(*(abs(v) for v in vals), 1.0)
        slot = ph / max(1, len(rows))
        bh = max(4.0, slot * 0.62)
        parts = [_legend(y_keys, int(x0), int(top + 2))]
        for i, (cat, val) in enumerate(zip(cats, vals, strict=False)):
            yy = y0 + i * slot + (slot - bh) / 2
            bw = (max(0.0, val) / max_v) * pw
            parts.append(
                f'<text x="{x0 - 6:.1f}" y="{yy + bh / 2 + 3:.1f}" text-anchor="end" '
                f'font-family="Liberation Sans, DejaVu Sans, Arial, sans-serif" font-size="9" fill="{MUTED}">{_esc(_trunc(cat, 18))}</text>'
            )
            parts.append(f'<rect x="{x0:.1f}" y="{yy:.1f}" width="{max(1.0, bw):.1f}" height="{bh:.1f}" rx="2" fill="{PALETTE[0]}"/>')
            parts.append(
                f'<text x="{x0 + bw + 4:.1f}" y="{yy + bh / 2 + 3:.1f}" '
                f'font-family="Liberation Sans, DejaVu Sans, Arial, sans-serif" font-size="8.5" fill="{INK}">{_esc(_fmt(val))}</text>'
            )
        return "".join(parts)

    x0, y0, pw, ph = 54.0, top + 14, width - 74.0, height - top - 46
    series_vals = [[_num(r.get(k)) for r in rows] for k in y_keys]
    if stacked and rows:
        totals = [sum(max(0.0, s[i]) for s in series_vals) for i in range(len(rows))]
        min_v, max_v = 0.0, max(totals or [1.0]) or 1.0
    else:
        flat = [v for s in series_vals for v in s]
        min_v = min(0.0, *(flat or [0.0]))
        max_v = max(*(flat or [1.0]), min_v + 1.0)
    span = (max_v - min_v) or 1.0
    slot = pw / max(1, len(rows))
    zero_y = y0 + ph - ((0.0 - min_v) / span) * ph
    parts = [_legend(y_keys, int(x0), int(top + 2)), _grid_axes(x0, y0, pw, ph, min_v, max_v)]
    if viz_type == "lollipop":
        for i, v in enumerate(series_vals[0]):
            cx = x0 + i * slot + slot / 2
            cy = y0 + ph - ((v - min_v) / span) * ph
            parts.append(f'<line x1="{cx:.1f}" y1="{zero_y:.1f}" x2="{cx:.1f}" y2="{cy:.1f}" stroke="{PALETTE[0]}" stroke-width="2.5"/>')
            parts.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="5" fill="{PALETTE[1]}"/>')
    elif stacked:
        bw = max(4.0, slot * 0.62)
        for i in range(len(rows)):
            acc = 0.0
            bx = x0 + i * slot + (slot - bw) / 2
            for si, vals in enumerate(series_vals):
                v = max(0.0, vals[i])
                y_hi = y0 + ph - (((acc + v) - min_v) / span) * ph
                y_lo = y0 + ph - ((acc - min_v) / span) * ph
                acc += v
                parts.append(f'<rect x="{bx:.1f}" y="{y_hi:.1f}" width="{bw:.1f}" height="{max(0.5, y_lo - y_hi):.1f}" fill="{PALETTE[si % len(PALETTE)]}"/>')
    else:
        group_w = max(6.0, slot * 0.72)
        bw = max(2.0, group_w / max(1, len(y_keys)))
        for i in range(len(rows)):
            gx = x0 + i * slot + (slot - group_w) / 2
            for si, vals in enumerate(series_vals):
                v = vals[i]
                vy = y0 + ph - ((v - min_v) / span) * ph
                y_top, bh = (vy, zero_y - vy) if v >= 0 else (zero_y, vy - zero_y)
                parts.append(
                    f'<rect x="{gx + si * bw:.1f}" y="{y_top:.1f}" width="{max(1.5, bw - 1):.1f}" '
                    f'height="{max(0.8, bh):.1f}" rx="1.5" fill="{PALETTE[si % len(PALETTE)]}"/>'
                )
    parts.append(_x_labels(cats, x0, y0 + ph, pw))
    return "".join(parts)


def _render_bullet(rows: list[dict[str, Any]], enc: dict[str, Any], y_keys: list[str], x_key: str, width: int, height: int, top: float) -> str:
    x0, y0, pw, ph = 112.0, top + 12, width - 134.0, height - top - 34
    val_k = y_keys[0]
    tgt_k = str(enc.get("target") or (y_keys[1] if len(y_keys) > 1 else "target"))
    max_v = max(1.0, *(max(_num(r.get(val_k)), _num(r.get(tgt_k))) for r in rows)) * 1.12
    slot = ph / max(1, len(rows))
    parts: list[str] = []
    for i, r in enumerate(rows):
        cy = y0 + i * slot + slot / 2
        val = _num(r.get(val_k))
        tgt = _num(r.get(tgt_k), val * 1.05)
        parts.append(f'<text x="{x0 - 6:.1f}" y="{cy + 3:.1f}" text-anchor="end" font-family="Liberation Sans, DejaVu Sans, Arial, sans-serif" font-size="9" fill="{MUTED}">{_esc(_trunc(r.get(x_key), 18))}</text>')
        parts.append(f'<rect x="{x0:.1f}" y="{cy - 10:.1f}" width="{pw:.1f}" height="20" rx="2" fill="{GRID}"/>')
        parts.append(f'<rect x="{x0:.1f}" y="{cy - 5:.1f}" width="{max(1.0, (val / max_v) * pw):.1f}" height="10" rx="2" fill="{PALETTE[0]}"/>')
        tx = x0 + (tgt / max_v) * pw
        parts.append(f'<line x1="{tx:.1f}" y1="{cy - 11:.1f}" x2="{tx:.1f}" y2="{cy + 11:.1f}" stroke="{PALETTE[1]}" stroke-width="3"/>')
    return "".join(parts)


def _render_waterfall(rows: list[dict[str, Any]], x_key: str, y_key: str, width: int, height: int, top: float) -> str:
    x0, y0, pw, ph = 54.0, top + 14, width - 74.0, height - top - 46
    cats = [str(r.get(x_key, "")) for r in rows]
    running = 0.0
    bars: list[tuple[float, float, str]] = []
    bounds: list[float] = [0.0]
    for i, r in enumerate(rows):
        v = _num(r.get(y_key))
        is_total = bool(r.get("is_total") or r.get("type") == "total") or (
            i == len(rows) - 1 and len(rows) >= 3 and any(t in cats[i].lower() for t in ("total", "ending", "final", "net"))
        )
        if is_total:
            bars.append((min(0.0, v), max(0.0, v), PALETTE[0]))
            running = v
        elif v >= 0:
            bars.append((running, running + v, PALETTE[4]))
            running += v
        else:
            bars.append((running + v, running, PALETTE[5]))
            running += v
        bounds.extend([bars[-1][0], bars[-1][1]])
    min_v, max_v = min(bounds), max(bounds)
    if max_v <= min_v:
        max_v = min_v + 1.0
    span = max_v - min_v
    slot = pw / max(1, len(rows))
    bw = max(6.0, slot * 0.62)
    parts = [_grid_axes(x0, y0, pw, ph, min_v, max_v)]
    for i, (lo, hi, color) in enumerate(bars):
        bx = x0 + i * slot + (slot - bw) / 2
        y_hi = y0 + ph - ((hi - min_v) / span) * ph
        y_lo = y0 + ph - ((lo - min_v) / span) * ph
        parts.append(f'<rect x="{bx:.1f}" y="{y_hi:.1f}" width="{bw:.1f}" height="{max(1.5, y_lo - y_hi):.1f}" rx="2" fill="{color}"/>')
    parts.append(_x_labels(cats, x0, y0 + ph, pw))
    return "".join(parts)


def _render_treemap_or_funnel(rows: list[dict[str, Any]], enc: dict[str, Any], viz_type: str, width: int, height: int, top: float) -> str:
    keys = _keys_of(rows)
    nk = str(enc.get("name") or enc.get("x") or keys[0])
    vk = str(enc.get("value") or enc.get("y") or (keys[1] if len(keys) > 1 else keys[0]))
    items = sorted(((str(r.get(nk, "")), max(0.01, _num(r.get(vk), 0.01))) for r in rows[:16]), key=lambda x: -x[1])
    x0, y0, pw, ph = 20.0, top + 8, width - 40.0, height - top - 24
    parts: list[str] = []
    if viz_type == "funnel":
        max_v = max(v for _, v in items) or 1.0
        rh = ph / max(1, len(items))
        for i, (name, val) in enumerate(items):
            w = max(36.0, (val / max_v) * pw * 0.92)
            rx = x0 + (pw - w) / 2
            ry = y0 + i * rh + 2
            parts.append(f'<rect x="{rx:.1f}" y="{ry:.1f}" width="{w:.1f}" height="{max(8.0, rh - 4):.1f}" rx="4" fill="{PALETTE[i % len(PALETTE)]}" fill-opacity="0.9"/>')
            parts.append(f'<text x="{x0 + pw / 2:.1f}" y="{ry + rh / 2 + 2:.1f}" text-anchor="middle" font-family="Liberation Sans, DejaVu Sans, Arial, sans-serif" font-size="9.5" fill="#FFFFFF">{_esc(_trunc(name, 22))}: {_esc(_fmt(val))}</text>')
        return "".join(parts)

    if viz_type == "sunburst":
        cx, cy = width / 2, top + (height - top) / 2
        radius = min(pw, ph) * 0.44
        inner = radius * 0.36
        total = sum(v for _, v in items) or 1.0
        angle = -math.pi / 2
        for i, (name, val) in enumerate(items):
            sweep = (val / total) * 2 * math.pi
            a1, a2 = angle, angle + sweep
            large = 1 if sweep > math.pi else 0
            x1o, y1o = cx + radius * math.cos(a1), cy + radius * math.sin(a1)
            x2o, y2o = cx + radius * math.cos(a2), cy + radius * math.sin(a2)
            x2i, y2i = cx + inner * math.cos(a2), cy + inner * math.sin(a2)
            x1i, y1i = cx + inner * math.cos(a1), cy + inner * math.sin(a1)
            d = f"M{x1o:.1f},{y1o:.1f} A{radius:.1f},{radius:.1f} 0 {large} 1 {x2o:.1f},{y2o:.1f} L{x2i:.1f},{y2i:.1f} A{inner:.1f},{inner:.1f} 0 {large} 0 {x1i:.1f},{y1i:.1f} Z"
            parts.append(f'<path d="{d}" fill="{PALETTE[i % len(PALETTE)]}" stroke="{SURFACE}" stroke-width="1.5"/>')
            if sweep > 0.32:
                mid = (a1 + a2) / 2
                lx, ly = cx + (radius + 14) * math.cos(mid), cy + (radius + 14) * math.sin(mid)
                anchor = "start" if math.cos(mid) >= 0 else "end"
                parts.append(f'<text x="{lx:.1f}" y="{ly + 3:.1f}" text-anchor="{anchor}" font-family="Liberation Sans, DejaVu Sans, Arial, sans-serif" font-size="8.5" fill="{INK}">{_esc(_trunc(name, 14))}</text>')
            angle = a2
        return "".join(parts)

    # Slice-and-dice treemap
    total = sum(v for _, v in items) or 1.0
    cx = x0
    for i, (name, val) in enumerate(items):
        w = max(4.0, (val / total) * pw)
        parts.append(f'<rect x="{cx:.1f}" y="{y0:.1f}" width="{max(2.0, w - 2):.1f}" height="{ph:.1f}" rx="3" fill="{PALETTE[i % len(PALETTE)]}" fill-opacity="0.88"/>')
        if w > 48:
            parts.append(f'<text x="{cx + 6:.1f}" y="{y0 + 18:.1f}" font-family="Liberation Sans, DejaVu Sans, Arial, sans-serif" font-size="9.5" font-weight="600" fill="#FFFFFF">{_esc(_trunc(name, int(w // 6)))}</text>')
            parts.append(f'<text x="{cx + 6:.1f}" y="{y0 + 32:.1f}" font-family="Liberation Sans, DejaVu Sans, Arial, sans-serif" font-size="9" fill="#FFFFFF" fill-opacity="0.9">{_esc(_fmt(val))}</text>')
        cx += w
    return "".join(parts)


def _render_sankey(rows: list[dict[str, Any]], enc: dict[str, Any], width: int, height: int, top: float) -> str:
    sk = str(enc.get("source") or "source")
    tk = str(enc.get("target") or "target")
    vk = str(enc.get("value") or "value")
    links = [(str(r.get(sk, "")), str(r.get(tk, "")), max(0.1, _num(r.get(vk), 1.0))) for r in rows[:24] if r.get(sk) and r.get(tk)]
    if not links:
        return f'<text x="{width / 2}" y="{height / 2}" text-anchor="middle" font-size="11" fill="{MUTED}">No flow links</text>'
    left_nodes = list(dict.fromkeys(s for s, _, _ in links))
    right_nodes = list(dict.fromkeys(t for _, t, _ in links))
    y0, ph = top + 12, height - top - 28
    x_l, x_r = 120.0, width - 134.0
    lh = ph / max(1, len(left_nodes))
    rh = ph / max(1, len(right_nodes))
    ly_map = {n: y0 + i * lh + lh / 2 for i, n in enumerate(left_nodes)}
    ry_map = {n: y0 + i * rh + rh / 2 for i, n in enumerate(right_nodes)}
    max_v = max(v for _, _, v in links) or 1.0
    parts: list[str] = []
    for i, (s, t, v) in enumerate(links):
        sw = max(1.5, (v / max_v) * 14.0)
        y1, y2 = ly_map[s], ry_map[t]
        mx = (x_l + x_r) / 2
        parts.append(f'<path d="M{x_l + 10:.1f},{y1:.1f} C{mx:.1f},{y1:.1f} {mx:.1f},{y2:.1f} {x_r:.1f},{y2:.1f}" fill="none" stroke="{PALETTE[i % len(PALETTE)]}" stroke-opacity="0.45" stroke-width="{sw:.1f}"/>')
    for n, yy in ly_map.items():
        parts.append(f'<rect x="{x_l:.1f}" y="{yy - 8:.1f}" width="10" height="16" rx="2" fill="{PALETTE[0]}"/>')
        parts.append(f'<text x="{x_l - 6:.1f}" y="{yy + 3:.1f}" text-anchor="end" font-family="Liberation Sans, DejaVu Sans, Arial, sans-serif" font-size="9" fill="{INK}">{_esc(_trunc(n, 17))}</text>')
    for n, yy in ry_map.items():
        parts.append(f'<rect x="{x_r:.1f}" y="{yy - 8:.1f}" width="10" height="16" rx="2" fill="{PALETTE[1]}"/>')
        parts.append(f'<text x="{x_r + 16:.1f}" y="{yy + 3:.1f}" font-family="Liberation Sans, DejaVu Sans, Arial, sans-serif" font-size="9" fill="{INK}">{_esc(_trunc(n, 17))}</text>')
    return "".join(parts)


def _render_scatter(rows: list[dict[str, Any]], enc: dict[str, Any], viz_type: str, width: int, height: int, top: float) -> str:
    keys = _keys_of(rows)
    xk = str(enc.get("x") or keys[0])
    yk = str(enc.get("y") or (keys[1] if len(keys) > 1 else keys[0]))
    sk = str(enc.get("size") or "")
    xs = [_num(r.get(xk)) for r in rows]
    ys = [_num(r.get(yk)) for r in rows]
    ss = [_num(r.get(sk), 1.0) for r in rows] if sk else [1.0] * len(rows)
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    if max_x <= min_x:
        max_x = min_x + 1.0
    if max_y <= min_y:
        max_y = min_y + 1.0
    max_s = max(ss) or 1.0
    x0, y0, pw, ph = 54.0, top + 12, width - 74.0, height - top - 42
    parts = [_grid_axes(x0, y0, pw, ph, min_y, max_y)]
    for x, y, s in zip(xs, ys, ss, strict=False):
        px = x0 + ((x - min_x) / (max_x - min_x)) * pw
        py = y0 + ph - ((y - min_y) / (max_y - min_y)) * ph
        rad = 5.0 if viz_type == "scatter" or not sk else 5.0 + (max(0.0, s) / max_s) * 14.0
        parts.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="{rad:.1f}" fill="{PALETTE[0]}" fill-opacity="0.72" stroke="{SURFACE}" stroke-width="1"/>')
    parts.append(f'<text x="{x0 + pw / 2:.1f}" y="{height - 10:.1f}" text-anchor="middle" font-family="Liberation Sans, DejaVu Sans, Arial, sans-serif" font-size="9" fill="{MUTED}">{_esc(xk)} ({_esc(_fmt(min_x))}-{_esc(_fmt(max_x))})</text>')
    return "".join(parts)


def _render_heatmap(rows: list[dict[str, Any]], enc: dict[str, Any], width: int, height: int, top: float) -> str:
    keys = _keys_of(rows)
    xk = str(enc.get("x") or keys[0])
    yk = str(enc.get("y") or (keys[1] if len(keys) > 1 else keys[0]))
    vk = str(enc.get("value") or (keys[2] if len(keys) > 2 else keys[-1]))
    xs = list(dict.fromkeys(str(r.get(xk, "")) for r in rows))[:12]
    ys = list(dict.fromkeys(str(r.get(yk, "")) for r in rows))[:10]
    vals = [_num(r.get(vk)) for r in rows]
    min_v, max_v = min(0.0, *(vals or [0.0])), max(1.0, *(vals or [1.0]))
    lookup = {(str(r.get(xk, "")), str(r.get(yk, ""))): _num(r.get(vk)) for r in rows}
    x0, y0, pw, ph = 98.0, top + 10, width - 118.0, height - top - 40
    cw, ch = pw / max(1, len(xs)), ph / max(1, len(ys))
    parts: list[str] = []
    for yi, yv in enumerate(ys):
        parts.append(f'<text x="{x0 - 6:.1f}" y="{y0 + yi * ch + ch / 2 + 3:.1f}" text-anchor="end" font-family="Liberation Sans, DejaVu Sans, Arial, sans-serif" font-size="8.5" fill="{MUTED}">{_esc(_trunc(yv, 14))}</text>')
        for xi, xv in enumerate(xs):
            v = lookup.get((xv, yv), 0.0)
            ratio = max(0.0, min(1.0, (v - min_v) / ((max_v - min_v) or 1.0)))
            color = "#B45309" if ratio > 0.72 else "#0F766E" if ratio > 0.3 else "#E2E8F0"
            op = 0.35 + ratio * 0.65
            parts.append(f'<rect x="{x0 + xi * cw + 1:.1f}" y="{y0 + yi * ch + 1:.1f}" width="{max(2.0, cw - 2):.1f}" height="{max(2.0, ch - 2):.1f}" rx="2" fill="{color}" fill-opacity="{op:.2f}"/>')
            if cw >= 32 and ch >= 18:
                parts.append(f'<text x="{x0 + xi * cw + cw / 2:.1f}" y="{y0 + yi * ch + ch / 2 + 3:.1f}" text-anchor="middle" font-family="Liberation Sans, DejaVu Sans, Arial, sans-serif" font-size="8" fill="{SURFACE if ratio > 0.5 else INK}">{_esc(_fmt(v))}</text>')
    parts.append(_x_labels(xs, x0, y0 + ph, pw))
    return "".join(parts)


def _render_boxplot(rows: list[dict[str, Any]], enc: dict[str, Any], width: int, height: int, top: float) -> str:
    keys = _keys_of(rows)
    lk = str(enc.get("x") or keys[0])
    boxes: list[tuple[str, list[float]]] = []
    all_v: list[float] = []
    for r in rows[:12]:
        raw = r.get("values")
        if isinstance(raw, list) and len(raw) == 5:
            vals = [_num(x) for x in raw]
        else:
            vals = [_num(r.get(k)) for k in ("min", "q1", "median", "q3", "max")]
        boxes.append((str(r.get(lk, "")), sorted(vals)))
        all_v.extend(vals)
    min_v, max_v = min(all_v or [0.0]), max(all_v or [1.0])
    if max_v <= min_v:
        max_v = min_v + 1.0
    span = max_v - min_v
    x0, y0, pw, ph = 54.0, top + 12, width - 74.0, height - top - 44
    slot = pw / max(1, len(boxes))
    parts = [_grid_axes(x0, y0, pw, ph, min_v, max_v)]
    for i, (_lbl, (lo, q1, med, q3, hi)) in enumerate(boxes):
        cx = x0 + i * slot + slot / 2
        py = lambda v: y0 + ph - ((v - min_v) / span) * ph  # noqa: E731
        bw = min(30.0, slot * 0.45)
        parts.append(f'<line x1="{cx:.1f}" y1="{py(lo):.1f}" x2="{cx:.1f}" y2="{py(hi):.1f}" stroke="{INK}" stroke-width="1.2"/>')
        parts.append(f'<rect x="{cx - bw / 2:.1f}" y="{py(q3):.1f}" width="{bw:.1f}" height="{max(1.5, py(q1) - py(q3)):.1f}" fill="{PALETTE[0]}" fill-opacity="0.25" stroke="{PALETTE[0]}" stroke-width="1.5"/>')
        parts.append(f'<line x1="{cx - bw / 2:.1f}" y1="{py(med):.1f}" x2="{cx + bw / 2:.1f}" y2="{py(med):.1f}" stroke="{PALETTE[1]}" stroke-width="2.2"/>')
    parts.append(_x_labels([b[0] for b in boxes], x0, y0 + ph, pw))
    return "".join(parts)


def _render_histogram(rows: list[dict[str, Any]], enc: dict[str, Any], width: int, height: int, top: float) -> str:
    keys = _keys_of(rows)
    xk = str(enc.get("x") or keys[0])
    vals = [_num(r.get(xk)) for r in rows]
    bins = min(12, max(4, round(math.sqrt(len(vals) or 1))))
    min_v, max_v = min(vals or [0.0]), max(vals or [1.0])
    step = (max_v - min_v) / bins if max_v > min_v else 1.0
    counts = [0] * bins
    for v in vals:
        idx = min(bins - 1, max(0, int((v - min_v) / step)))
        counts[idx] += 1
    binned = [{"bin": f"{_fmt(min_v + i * step)}", "count": c} for i, c in enumerate(counts)]
    return _render_bars(binned, "bin", ["count"], "bar", width, height, top)


def _render_network(spec: RichVizSpec, width: int, height: int, top: float) -> str:
    enc = spec.encoding or {}
    opts = spec.options or {}
    src_k, tgt_k = str(enc.get("source") or "source"), str(enc.get("target") or "target")
    raw_links_val = opts.get("links")
    raw_links: list[Any] = raw_links_val if isinstance(raw_links_val, list) else spec.data
    raw_nodes_val = opts.get("nodes")
    raw_nodes: list[Any] = raw_nodes_val if isinstance(raw_nodes_val, list) else []
    names = list(dict.fromkeys(str(n.get("name") or n.get("label") or "") for n in raw_nodes if isinstance(n, dict)))
    links: list[tuple[str, str]] = []
    for link in raw_links[:36]:
        if not isinstance(link, dict) or not link.get(src_k) or not link.get(tgt_k):
            continue
        s, t = str(link[src_k]), str(link[tgt_k])
        if s not in names:
            names.append(s)
        if t not in names:
            names.append(t)
        links.append((s, t))
    names = [n for n in names if n][:20]
    if not names:
        return f'<text x="{width / 2}" y="{height / 2}" text-anchor="middle" font-size="11" fill="{MUTED}">No graph nodes</text>'
    cx, cy = width / 2, top + (height - top) / 2
    rad = min(width * 0.34, (height - top) * 0.38)
    pos = {
        n: (cx + rad * math.cos(2 * math.pi * i / len(names) - math.pi / 2), cy + rad * math.sin(2 * math.pi * i / len(names) - math.pi / 2))
        for i, n in enumerate(names)
    }
    parts: list[str] = []
    for s, t in links:
        if s in pos and t in pos:
            parts.append(f'<line x1="{pos[s][0]:.1f}" y1="{pos[s][1]:.1f}" x2="{pos[t][0]:.1f}" y2="{pos[t][1]:.1f}" stroke="{GRID}" stroke-width="1.6"/>')
    for i, n in enumerate(names):
        px, py = pos[n]
        anchor = "start" if px >= cx else "end"
        dx = 12 if px >= cx else -12
        parts.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="8" fill="{PALETTE[i % len(PALETTE)]}" stroke="{SURFACE}" stroke-width="1.5"/>')
        parts.append(f'<text x="{px + dx:.1f}" y="{py + 3:.1f}" text-anchor="{anchor}" font-family="Liberation Sans, DejaVu Sans, Arial, sans-serif" font-size="9" fill="{INK}">{_esc(_trunc(n, 16))}</text>')
    return "".join(parts)


@lru_cache(maxsize=1)
def _load_world_geo() -> dict[str, Any]:
    if GEO_ASSET.exists():
        return json.loads(GEO_ASSET.read_text(encoding="utf-8"))
    return {"type": "FeatureCollection", "features": []}


def _render_geo(spec: RichVizSpec, width: int, height: int, top: float) -> str:
    raw_geo = spec.options.get("geojson")
    geo: dict[str, Any] = raw_geo if isinstance(raw_geo, dict) else _load_world_geo()
    x0, y0, pw, ph = 20.0, top + 8, width - 40.0, height - top - 24

    def proj(lon: float, lat: float) -> tuple[float, float]:
        return x0 + ((lon + 180.0) / 360.0) * pw, y0 + ((90.0 - lat) / 180.0) * ph

    enc = spec.encoding or {}
    rk = str(enc.get("region") or enc.get("name") or enc.get("x") or "name")
    vk = str(enc.get("value") or enc.get("y") or "value")
    val_map = {str(r.get(rk, "")).lower(): _num(r.get(vk)) for r in spec.data}
    max_v = max(1.0, *(val_map.values() or [1.0]))
    parts = [f'<rect x="{x0:.1f}" y="{y0:.1f}" width="{pw:.1f}" height="{ph:.1f}" rx="4" fill="{SUBTLE}" stroke="{GRID}"/>']
    for feat in geo.get("features") or []:
        if not isinstance(feat, dict):
            continue
        geom = feat.get("geometry") or {}
        name = str((feat.get("properties") or {}).get("name") or "").lower()
        val = val_map.get(name)
        fill = "#ECEAE4"
        if spec.viz_type == "geo_choropleth" and val is not None:
            fill = PALETTE[0] if (val / max_v) > 0.5 else "#69B3A2"
        polys = geom.get("coordinates") or []
        if geom.get("type") == "Polygon":
            polys = [polys]
        for poly in polys:
            for ring in poly[:1]:
                if not isinstance(ring, list) or len(ring) < 3:
                    continue
                pts = " ".join(f"{proj(_num(pt[0]), _num(pt[1]))[0]:.1f},{proj(_num(pt[0]), _num(pt[1]))[1]:.1f}" for pt in ring if isinstance(pt, list) and len(pt) >= 2)
                if pts:
                    parts.append(f'<polygon points="{pts}" fill="{fill}" stroke="{SURFACE}" stroke-width="0.6"/>')
    if spec.viz_type == "geo_point_map":
        lat_k, lon_k = str(enc.get("lat") or "lat"), str(enc.get("lon") or "lon")
        for r in spec.data[:40]:
            px, py = proj(_num(r.get(lon_k)), _num(r.get(lat_k)))
            rad = min(12.0, max(3.5, math.sqrt(max(1.0, _num(r.get(vk), 9.0))) * 1.4))
            parts.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="{rad:.1f}" fill="{PALETTE[1]}" fill-opacity="0.78" stroke="{SURFACE}" stroke-width="1"/>')
    return "".join(parts)


def _render_gantt(rows: list[dict[str, Any]], enc: dict[str, Any], width: int, height: int, top: float) -> str:
    from datetime import datetime as _dt

    keys = _keys_of(rows)
    tk = str(enc.get("task") or enc.get("x") or keys[0])
    sk = str(enc.get("start") or "start")
    ek = str(enc.get("end") or "end")

    def parse_ts(v: Any) -> float:
        try:
            return _dt.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
        except Exception:
            return 0.0

    parsed = [(str(r.get(tk, "")), parse_ts(r.get(sk)), parse_ts(r.get(ek))) for r in rows[:14]]
    min_t = min((s for _, s, _ in parsed if s > 0), default=0.0)
    max_t = max((e for _, _, e in parsed if e > 0), default=min_t + 86_400.0)
    span = (max_t - min_t) or 86_400.0
    x0, y0, pw, ph = 112.0, top + 12, width - 134.0, height - top - 32
    slot = ph / max(1, len(parsed))
    parts: list[str] = []
    for i, (task, s, e) in enumerate(parsed):
        yy = y0 + i * slot + slot * 0.25
        bh = max(5.0, slot * 0.5)
        sx = x0 + ((max(min_t, s) - min_t) / span) * pw
        ex = x0 + ((max(max(min_t, s), e) - min_t) / span) * pw
        parts.append(f'<text x="{x0 - 6:.1f}" y="{yy + bh / 2 + 3:.1f}" text-anchor="end" font-family="Liberation Sans, DejaVu Sans, Arial, sans-serif" font-size="8.5" fill="{MUTED}">{_esc(_trunc(task, 17))}</text>')
        parts.append(f'<rect x="{sx:.1f}" y="{yy:.1f}" width="{max(6.0, ex - sx):.1f}" height="{bh:.1f}" rx="3" fill="{PALETTE[i % len(PALETTE)]}"/>')
    return "".join(parts)


def _render_kpi_grid(rows: list[dict[str, Any]], width: int, height: int, top: float) -> str:
    items = rows[:6]
    cols = min(3, max(1, len(items)))
    nrows = math.ceil(len(items) / cols)
    x0, y0, pw, ph = 16.0, top + 8, width - 32.0, height - top - 20
    cw, ch = (pw - (cols - 1) * 10) / cols, (ph - (nrows - 1) * 10) / max(1, nrows)
    parts: list[str] = []
    for i, r in enumerate(items):
        ci, ri = i % cols, i // cols
        bx, by = x0 + ci * (cw + 10), y0 + ri * (ch + 10)
        parts.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{cw:.1f}" height="{ch:.1f}" rx="6" fill="{SUBTLE}" stroke="{GRID}"/>')
        parts.append(f'<text x="{bx + 12:.1f}" y="{by + 20:.1f}" font-family="Liberation Sans, DejaVu Sans, Arial, sans-serif" font-size="9.5" fill="{MUTED}">{_esc(_trunc(r.get("label"), 24))}</text>')
        parts.append(f'<text x="{bx + 12:.1f}" y="{by + 44:.1f}" font-family="Liberation Sans, DejaVu Sans, Arial, sans-serif" font-size="18" font-weight="700" fill="{INK}">{_esc(_trunc(r.get("value"), 18))}</text>')
        if r.get("delta_label"):
            parts.append(f'<text x="{bx + 12:.1f}" y="{by + 60:.1f}" font-family="Liberation Sans, DejaVu Sans, Arial, sans-serif" font-size="9" fill="{PALETTE[0]}">{_esc(_trunc(r.get("delta_label"), 28))}</text>')
    return "".join(parts)


def _render_matrix_svg(rows: list[dict[str, Any]], width: int, height: int, top: float) -> str:
    cols = _keys_of(rows)[:6]
    shown = rows[:8]
    x0, y0, pw, ph = 16.0, top + 8, width - 32.0, height - top - 20
    cw, rh = pw / max(1, len(cols)), min(26.0, ph / max(1, len(shown) + 1))
    parts = [f'<rect x="{x0:.1f}" y="{y0:.1f}" width="{pw:.1f}" height="{rh:.1f}" fill="{SUBTLE}" stroke="{GRID}"/>']
    for ci, col in enumerate(cols):
        parts.append(f'<text x="{x0 + ci * cw + 6:.1f}" y="{y0 + rh * 0.65:.1f}" font-family="Liberation Sans, DejaVu Sans, Arial, sans-serif" font-size="9" font-weight="700" fill="{MUTED}">{_esc(_trunc(col, 14))}</text>')
    for ri, r in enumerate(shown):
        ry = y0 + (ri + 1) * rh
        parts.append(f'<line x1="{x0:.1f}" y1="{ry + rh:.1f}" x2="{x0 + pw:.1f}" y2="{ry + rh:.1f}" stroke="{GRID}"/>')
        for ci, col in enumerate(cols):
            parts.append(f'<text x="{x0 + ci * cw + 6:.1f}" y="{ry + rh * 0.65:.1f}" font-family="Liberation Sans, DejaVu Sans, Arial, sans-serif" font-size="9" fill="{INK}">{_esc(_trunc(r.get(col), 16))}</text>')
    return "".join(parts)


def render_rich_viz_svg(
    spec: RichVizSpec,
    *,
    width: int = 760,
    height: int = 300,
    max_rows: int = 100,
) -> str:
    """Render any of the 27 `VizType` specs to self-contained, XSS-safe vector SVG."""
    top = 52.0 if spec.subtitle else 38.0
    rows = list(spec.data[:max_rows])
    if not rows and spec.viz_type not in ("network_graph", "geo_choropleth", "geo_point_map"):
        return _svg_wrap(
            width,
            min(height, 140),
            spec.title,
            spec.subtitle,
            f'<text x="{width / 2}" y="88" text-anchor="middle" font-family="Liberation Sans, DejaVu Sans, Arial, sans-serif" font-size="11" fill="{MUTED}">No data rows attached to this visualization.</text>',
        )

    enc = spec.encoding or {}
    keys = _keys_of(rows) if rows else ["category", "value"]
    x_key = str(enc.get("x") or keys[0])
    y_keys = _y_fields(enc, rows, x_key)
    vt = spec.viz_type

    if vt in ("line", "multi_line", "area", "stacked_area", "step_line"):
        body = _render_lines(rows, x_key, y_keys, vt, width, height, top)
    elif vt in ("bar", "grouped_bar", "stacked_bar", "horizontal_bar", "lollipop"):
        body = _render_bars(rows, x_key, y_keys, vt, width, height, top)
    elif vt == "bullet":
        body = _render_bullet(rows, enc, y_keys, x_key, width, height, top)
    elif vt == "waterfall":
        body = _render_waterfall(rows, x_key, y_keys[0], width, height, top)
    elif vt in ("treemap", "sunburst", "funnel"):
        body = _render_treemap_or_funnel(rows, enc, vt, width, height, top)
    elif vt == "sankey":
        body = _render_sankey(rows, enc, width, height, top)
    elif vt in ("scatter", "bubble"):
        body = _render_scatter(rows, enc, vt, width, height, top)
    elif vt == "heatmap":
        body = _render_heatmap(rows, enc, width, height, top)
    elif vt == "boxplot":
        body = _render_boxplot(rows, enc, width, height, top)
    elif vt == "histogram":
        body = _render_histogram(rows, enc, width, height, top)
    elif vt == "network_graph":
        body = _render_network(spec, width, height, top)
    elif vt in ("geo_choropleth", "geo_point_map"):
        body = _render_geo(spec, width, height, top)
    elif vt == "timeline_gantt":
        body = _render_gantt(rows, enc, width, height, top)
    elif vt == "kpi_sparkline_grid":
        body = _render_kpi_grid(rows, width, min(height, 220), top)
        height = min(height, 220)
    elif vt == "comparison_matrix":
        body = _render_matrix_svg(rows, width, min(height, 260), top)
        height = min(height, 260)
    else:
        body = _render_bars(rows, x_key, y_keys, "bar", width, height, top)

    return _svg_wrap(width, height, spec.title, spec.subtitle, body)


def render_legacy_chart_svg(title: str, payload: dict[str, Any], *, width: int = 760, height: int = 280) -> str:
    """Render a legacy pre-Phase-3 `BlockKind.CHART` payload to vector SVG."""
    cats = list((payload.get("xAxis") or {}).get("data") or payload.get("categories") or [])
    raw_series = [s for s in (payload.get("series") or []) if isinstance(s, dict)]
    if not cats or not raw_series:
        return ""
    rows: list[dict[str, Any]] = []
    names: list[str] = []
    for s in raw_series:
        names.append(str(s.get("name") or "value"))
    for i, c in enumerate(cats[:100]):
        row: dict[str, Any] = {"category": c}
        for s in raw_series:
            vals = s.get("data") or s.get("values") or []
            row[str(s.get("name") or "value")] = vals[i] if i < len(vals) else None
        rows.append(row)
    first_type = str(raw_series[0].get("type") or payload.get("chart_type") or "bar")
    vt = "line" if first_type == "line" else "scatter" if first_type == "scatter" else "grouped_bar" if len(names) > 1 else "bar"
    spec = RichVizSpec(
        viz_id="legacy_chart",
        viz_type=vt,  # type: ignore[arg-type]
        title=title,
        data=rows,
        encoding={"x": "category", "y": names},
    )
    return render_rich_viz_svg(spec, width=width, height=height)


def svg_to_png_bytes(svg: str, *, scale: int = 2) -> bytes:
    """Rasterize self-contained SVG markup to crisp PNG bytes via CairoSVG (no external fetches)."""
    import cairosvg

    rendered = cairosvg.svg2png(bytestring=svg.encode("utf-8"), scale=scale)
    if not isinstance(rendered, bytes):
        raise RuntimeError("CairoSVG did not return PNG bytes")
    return rendered

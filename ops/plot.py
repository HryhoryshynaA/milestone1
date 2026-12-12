#!/usr/bin/env python3
import csv
import sys


def series(rows, name):
    return [float(r[name]) if r[name] not in ("", "None") else None for r in rows]


def polyline(values, x0, w, y0, h, top, color):
    pts = [(x0 + w * i / max(len(values) - 1, 1), y0 + h - h * v / top) for i, v in enumerate(values) if v is not None]
    if len(pts) < 2:
        return ""
    return f'<polyline fill="none" stroke="{color}" stroke-width="2" points="{" ".join(f"{x:.1f},{y:.1f}" for x, y in pts)}"/>'


def chart(title, lines, rows, y0, top, x0=60, w=800, h=150, guides=()):
    out = [f'<text x="{x0}" y="{y0 - 8}" font-size="14" font-weight="bold">{title}</text>',
           f'<rect x="{x0}" y="{y0}" width="{w}" height="{h}" fill="none" stroke="#999"/>']
    for g, label in guides:
        y = y0 + h - h * min(g, top) / top
        out.append(f'<line x1="{x0}" x2="{x0 + w}" y1="{y:.1f}" y2="{y:.1f}" stroke="#c33" stroke-dasharray="4"/>')
        out.append(f'<text x="{x0 + w + 4}" y="{y + 4:.1f}" font-size="11" fill="#c33">{label}</text>')
    out.append(f'<text x="{x0 - 6}" y="{y0 + 10}" font-size="11" text-anchor="end">{top:g}</text>')
    out.append(f'<text x="{x0 - 6}" y="{y0 + h}" font-size="11" text-anchor="end">0</text>')
    for k, (name, color) in enumerate(lines):
        out.append(polyline(series(rows, name), x0, w, y0, h, top, color))
        out.append(f'<text x="{x0 + 8 + 110 * k}" y="{y0 + 16}" font-size="11" fill="{color}">{name}</text>')
    return out


def main():
    path, target = sys.argv[1], sys.argv[2]
    up = float(sys.argv[3]) if len(sys.argv) > 3 else 150.0
    down = float(sys.argv[4]) if len(sys.argv) > 4 else 40.0
    rows = list(csv.DictReader(open(path)))
    p99 = [v for v in series(rows, "p99_ms") if v is not None] or [1]
    rps = [v for v in series(rows, "rps") if v is not None] or [1]
    nodes = [v for v in series(rows, "replicas_up") if v is not None] or [1]
    parts = chart("p99 latency (ms)", [("p99_ms", "#c0392b"), ("p95_ms", "#e67e22"), ("p50_ms", "#2980b9")], rows, 40,
                  max(max(p99), up * 1.2), guides=[(up, "scale-up"), (down, "scale-down")])
    parts += chart("throughput (requests/s)", [("rps", "#27ae60")], rows, 240, max(rps) * 1.1)
    parts += chart("shards in ring and replicas up", [("shards", "#8e44ad"), ("replicas_up", "#16a085")], rows, 440,
                   max(max(nodes), 1) * 1.1)
    marks = [(i, r["action"]) for i, r in enumerate(rows) if r["action"] in ("scale_up", "scale_down")]
    for i, action in marks:
        x = 60 + 800 * i / max(len(rows) - 1, 1)
        parts.append(f'<line x1="{x:.1f}" x2="{x:.1f}" y1="40" y2="590" stroke="{"#c0392b" if action == "scale_up" else "#2980b9"}" stroke-dasharray="2"/>')
    parts.append(f'<text x="60" y="620" font-size="11">{len(rows)} ticks from {rows[0]["time"]} to {rows[-1]["time"]}; dashed vertical lines = scale actions</text>')
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" width="940" height="640" font-family="sans-serif"><rect width="100%" height="100%" fill="white"/>{"".join(parts)}</svg>'
    open(target, "w").write(svg)


if __name__ == "__main__":
    main()

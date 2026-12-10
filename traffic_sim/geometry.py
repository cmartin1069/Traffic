"""Polyline helpers: arc-length lookup, lateral offset, trimming, bezier curves."""
import bisect
import math


class Polyline:
    def __init__(self, pts):
        self.pts = [(float(x), float(y)) for x, y in pts]
        self.cum = [0.0]
        for (x0, y0), (x1, y1) in zip(self.pts, self.pts[1:]):
            self.cum.append(self.cum[-1] + math.hypot(x1 - x0, y1 - y0))
        self.length = self.cum[-1]

    def at(self, s):
        """(x, y, heading) at arc length s."""
        s = min(max(s, 0.0), self.length)
        i = min(bisect.bisect_right(self.cum, s) - 1, len(self.pts) - 2)
        seg = self.cum[i + 1] - self.cum[i]
        t = (s - self.cum[i]) / seg if seg else 0.0
        (x0, y0), (x1, y1) = self.pts[i], self.pts[i + 1]
        return x0 + (x1 - x0) * t, y0 + (y1 - y0) * t, math.atan2(y1 - y0, x1 - x0)


def offset(pts, d):
    """Shift a polyline d metres to the right of its direction of travel."""
    out = []
    for i, (x, y) in enumerate(pts):
        a, b = pts[max(i - 1, 0)], pts[min(i + 1, len(pts) - 1)]
        dx, dy = b[0] - a[0], b[1] - a[1]
        n = math.hypot(dx, dy) or 1.0
        out.append((x + dy / n * d, y - dx / n * d))
    return out


def trim(pts, start, end):
    """Cut `start` metres off the front and `end` metres off the back."""
    p = Polyline(pts)
    if start + end > p.length - 1:
        k = max(p.length - 1, 0) / (start + end or 1)
        start, end = start * k, end * k
    a, b = start, p.length - end
    mid = [pt for pt, c in zip(p.pts, p.cum) if a < c < b]
    return [p.at(a)[:2]] + mid + [p.at(b)[:2]]


def widened(pts, d, start, end, taper, extra):
    """Like offset(pts, d), but `extra` metres further out for the first `start` and last `end` metres."""
    p = Polyline(pts)
    n = p.length

    def out(s):
        near = [(start + taper - s) / taper if start else 0, (s - (n - end - taper)) / taper if end else 0]
        return d + extra * max(0.0, min(1.0, max(near)))

    stops = {0.0, n} | ({start, start + taper} if start else set()) | ({n - end, n - end - taper} if end else set())
    res = []
    for s in sorted(min(max(s, 0.0), n) for s in stops):
        x, y, h = p.at(s)
        res.append((x + math.sin(h) * out(s), y - math.cos(h) * out(s)))
    return list(dict.fromkeys(res))


def bezier(p0, h0, p1, h1, n=12):
    """Cubic curve leaving p0 at heading h0 and arriving at p1 at heading h1."""
    k = math.hypot(p1[0] - p0[0], p1[1] - p0[1]) / 3
    c0 = (p0[0] + math.cos(h0) * k, p0[1] + math.sin(h0) * k)
    c1 = (p1[0] - math.cos(h1) * k, p1[1] - math.sin(h1) * k)
    out = []
    for i in range(n + 1):
        t = i / n
        u = 1 - t
        out.append(tuple(u**3 * a + 3 * u * u * t * b + 3 * u * t * t * c + t**3 * d
                         for a, b, c, d in zip(p0, c0, c1, p1)))
    return out

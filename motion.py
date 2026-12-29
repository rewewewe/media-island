"""Time-based physics and hover behavior, independent of the window system."""
from dataclasses import dataclass
from math import cos, exp, sin, sqrt


@dataclass
class Spring:
    value: float = 0.0
    target: float = 0.0
    velocity: float = 0.0

    @property
    def moving(self):
        return self.value != self.target or self.velocity != 0

    def snap(self, target):
        self.target = self.value = target
        self.velocity = 0

    def step(self, dt, speed=19, damping=0.78):
        """Exact damped spring, preserving velocity on a mid-flight reversal."""
        if not self.moving or dt <= 0:
            return
        decay = damping * speed
        omega = speed * sqrt(1 - damping * damping)
        d = self.value - self.target
        k = (self.velocity + decay * d) / omega
        c, s, env = cos(omega * dt), sin(omega * dt), exp(-decay * dt)
        off = env * (d * c + k * s)
        self.velocity = env * omega * (k * c - d * s) - decay * off
        self.value = self.target + off
        if abs(off) < 0.0007 and abs(self.velocity) < 0.015:
            self.snap(self.target)


class Hover:
    def __init__(self):
        self.inside = False
        self.since = 0
        self.blocked = False
        self.pinned = False
        self.expanded = False

    def sample(self, inside, held, now):
        if self.inside != inside or held:
            self.since = now
            self.inside = inside
        if not inside:
            self.blocked = False
        if held:
            return
        if self.pinned:
            self.expanded = True
        elif inside and not self.blocked and now - self.since >= 0.105:
            self.expanded = True
        elif not inside and now - self.since >= 0.22:
            self.expanded = False

    def fold(self):
        self.expanded = self.pinned = False
        self.blocked = True


def marquee_offset(width, elapsed):
    """Travel from edge to edge, resting briefly at each end."""
    if width <= 0:
        return 0
    travel = width / 30
    pause = 1.65
    t = elapsed % (2 * (travel + pause))
    if t >= travel + pause:
        t = 2 * (travel + pause) - t
        return min(width, max(0, t * 30))
    return max(0, min(width, (t - pause) * 30))

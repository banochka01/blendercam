# SPDX-License-Identifier: GPL-3.0-or-later
"""Maps phone poses to camera poses. Pure Python, no bpy, so it can be unit-tested.

Quaternions are (w, x, y, z). ARKit's world is Y-up, Blender's is Z-up; the local camera
axes already agree (looking down -Z, +Y up).
"""
import math

_S = math.sqrt(0.5)
Y_UP_TO_Z_UP = (_S, _S, 0.0, 0.0)  # +90 degrees around X


def qmul(a, b):
    aw, ax, ay, az = a
    bw, bx, by, bz = b
    return (aw * bw - ax * bx - ay * by - az * bz,
            aw * bx + ax * bw + ay * bz - az * by,
            aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw)


def qnorm(q):
    n = math.sqrt(sum(c * c for c in q)) or 1.0
    return tuple(c / n for c in q)


def slerp(a, b, f):
    d = sum(x * y for x, y in zip(a, b))
    if d < 0.0:
        b, d = tuple(-c for c in b), -d
    if d > 0.9995:
        return qnorm(tuple(x + (y - x) * f for x, y in zip(a, b)))
    th = math.acos(d)
    s = math.sin(th)
    u, v = math.sin((1 - f) * th) / s, math.sin(f * th) / s
    return tuple(x * u + y * v for x, y in zip(a, b))


def lerp(a, b, f):
    return tuple(x + (y - x) * f for x, y in zip(a, b))


def compose(pan, tilt, roll):
    """Rz(pan) * Rx(tilt) * Rz(roll). tilt 0 looks straight down, pi/2 at the horizon."""
    c, s = math.cos, math.sin
    return qmul(qmul((c(pan / 2), 0, 0, s(pan / 2)), (c(tilt / 2), s(tilt / 2), 0, 0)),
                (c(roll / 2), 0, 0, s(roll / 2)))


def decompose(q):
    w, x, y, z = qnorm(q)
    r02, r12 = 2 * (x * z + w * y), 2 * (y * z - w * x)
    r20, r21, r22 = 2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)
    st = math.hypot(r20, r21)
    tilt = math.atan2(st, r22)
    if st < 1e-4:  # straight up or down: pan and roll are the same axis
        return math.atan2(2 * (x * y + w * z), 1 - 2 * (y * y + z * z)), tilt, 0.0
    return math.atan2(r02, -r12), tilt, math.atan2(r20, r21)


def phone_to_blender(pos, quat):
    x, y, z = pos
    return (x, -z, y), qmul(Y_UP_TO_Z_UP, qnorm(quat))


class Rig:
    """Turns a stream of phone poses into camera poses.

    Movement is accumulated step by step, so changing the scale or a lock mid-move never
    makes the camera jump.
    """

    def __init__(self):
        self.scale = 1.0
        self.smooth = 0.3
        self.lock_pos = [False, False, False]
        self.lock_pan = self.lock_tilt = self.level = False
        self.velocity = (0.0, 0.0, 0.0)  # flying: right, forward, up, in scene units a second
        self._flying = (0.0, 0.0, 0.0)
        self.anchor((0.0, 0.0, 0.0), (1.0, 0.0, 0.0, 0.0))

    def anchor(self, loc, quat):
        """Continue from this camera pose, wherever the phone is now.

        Only the heading is taken over: pitch and roll stay true to gravity.
        """
        self.loc = tuple(loc)
        self._base_pan = decompose(quat)[0]
        self._yaw = None
        self._p = self._q = self._t = None
        self._held_pan = self._held_tilt = None
        self._pan = self._base_pan

    def feed(self, t, pos, quat):
        pos, quat = phone_to_blender(pos, quat)
        if self._p is None or not 0.0 <= t - self._t < 0.5:
            dt = 0.0
            step = (0.0, 0.0, 0.0)  # first pose, or a gap: do not integrate the jump
            self._p, self._q = pos, quat
        else:
            dt = t - self._t
            tau = 0.4 * self.smooth ** 2
            f = 1.0 if tau < 1e-4 else 1.0 - math.exp(-dt / tau)
            p = lerp(self._p, pos, f)
            step = tuple(b - a for a, b in zip(self._p, p))
            self._p, self._q = p, slerp(self._q, quat, f)
        self._t = t

        pan, tilt, roll = decompose(self._q)
        if self._yaw is None:
            self._yaw = self._base_pan - pan

        c, s = math.cos(self._yaw), math.sin(self._yaw)
        world = (step[0] * c - step[1] * s, step[0] * s + step[1] * c, step[2])
        # Ease the stick in and out; it steers relative to where the camera looks.
        self._flying = lerp(self._flying, self.velocity, 1.0 - math.exp(-dt / 0.12))
        right, forward, up = (v * dt for v in self._flying)
        c, s = math.cos(self._pan), math.sin(self._pan)
        fly = (right * c - forward * s, right * s + forward * c, up)
        self.loc = tuple(v if lock else v + d * self.scale + e
                         for v, d, e, lock in zip(self.loc, world, fly, self.lock_pos))

        if self._held_pan is not None and not self.lock_pan:
            self._yaw = self._held_pan - pan  # released: carry on from the held heading
            self._held_pan = None
        if not self.lock_tilt:
            self._held_tilt = None

        if not (self.lock_pan or self.lock_tilt or self.level):
            self._pan = pan + self._yaw
            h = self._yaw / 2
            return self.loc, qnorm(qmul((math.cos(h), 0, 0, math.sin(h)), self._q))
        pan += self._yaw
        if self.lock_pan:
            if self._held_pan is None:
                self._held_pan = pan
            pan = self._held_pan
        self._pan = pan
        if self.lock_tilt:
            if self._held_tilt is None:
                self._held_tilt = tilt
            tilt = self._held_tilt
        return self.loc, qnorm(compose(pan, tilt, 0.0 if self.level else roll))

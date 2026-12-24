# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline processing of a recorded take. numpy only, no bpy.

A take is an array with one row per phone pose:
seconds, x, y, z, qw, qx, qy, qz, lens, focus.
"""
import numpy as np

COLUMNS = 10


def frame_times(samples, fps):
    return np.arange(int(samples[-1, 0] * fps + 1e-6) + 1) / fps


def _aligned(quats):
    """Flips signs so that neighbours lie on the same half of the sphere."""
    dots = np.sum(quats[1:] * quats[:-1], axis=1)
    signs = np.concatenate([[1.0], np.cumprod(np.where(dots < 0, -1.0, 1.0))])
    return quats * signs[:, None]


def _unit(quats):
    return quats / np.linalg.norm(quats, axis=1, keepdims=True)


def resample(samples, times):
    """Pose at each of the times. Poses are 1/60 s apart, so plain interpolation is exact enough."""
    source = samples.copy()
    source[:, 4:8] = _aligned(source[:, 4:8])
    out = np.stack([np.interp(times, source[:, 0], source[:, i]) for i in range(1, COLUMNS)], axis=1)
    out[:, 3:7] = _unit(out[:, 3:7])
    return out  # x, y, z, qw, qx, qy, qz, lens, focus


def smooth(rows, fps, strength):
    """Zero-lag Gaussian over position and rotation. strength 0..1 is up to one second wide."""
    sigma = strength ** 2 * fps
    if sigma < 0.3 or len(rows) < 3:
        return rows
    radius = int(np.ceil(3 * sigma))
    kernel = np.exp(-0.5 * (np.arange(-radius, radius + 1) / sigma) ** 2)
    kernel /= kernel.sum()
    out = rows.copy()
    padded = np.pad(rows[:, :7], ((radius, radius), (0, 0)), mode="edge")
    for i in range(7):
        out[:, i] = np.convolve(padded[:, i], kernel, mode="valid")
    out[:, 3:7] = _unit(out[:, 3:7])
    return out

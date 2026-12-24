# SPDX-License-Identifier: GPL-3.0-or-later
"""A phone flashlight on the scene camera.

The lamp is a child of the camera, a little beside the lens like the LED on a phone. The camera
is smoothed, the beam is not: it follows the hand itself, which keeps it alive.
"""
import math

import bpy
from mathutils import Quaternion

KEY = "blendercam_torch"
OFFSET = (0.022, 0.018, 0.0)  # metres, seen from behind the phone
MAX_SWAY = math.radians(8)


def of(camera):
    return next((o for o in camera.children if o.get(KEY) and o.type == 'LIGHT'), None)


def ensure(scene, camera):
    lamp = of(camera)
    if lamp:
        return lamp
    light = bpy.data.lights.new(f"{camera.name} Фонарик", 'SPOT')
    light.energy = 0.0
    light.color = (1.0, 0.965, 0.91)
    light.spot_size = math.radians(95)
    light.spot_blend = 1.0
    light.shadow_soft_size = 0.004
    lamp = bpy.data.objects.new(light.name, light)
    lamp[KEY] = True
    lamp.parent = camera
    lamp.location = OFFSET
    lamp.rotation_mode = 'QUATERNION'
    lamp.hide_select = True
    for collection in camera.users_collection or (scene.collection,):
        collection.objects.link(lamp)
    return lamp


def sway(smoothed, raw):
    """How far the hand is from the smoothed camera, as a rotation in camera space."""
    turn = Quaternion(smoothed).inverted() @ Quaternion(raw)
    if turn.w < 0:
        turn.negate()
    if turn.angle > MAX_SWAY:
        turn = Quaternion(turn.axis, MAX_SWAY)
    return turn


def keyed(lamp):
    anim = lamp.data.animation_data
    return bool(anim and anim.action)


def power_at(events, t):
    """events: time, power, time, power..."""
    power = 0.0
    for i in range(0, len(events), 2):
        if events[i] > t:
            break
        power = events[i + 1]
    return power

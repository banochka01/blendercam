# SPDX-License-Identifier: GPL-3.0-or-later
"""Recorded takes. Each is an Action that also carries the raw motion it was made from,
so smoothing can be changed at any time without losing anything.
"""
import math

import bpy
import numpy as np
from bpy_extras import anim_utils
from mathutils import Matrix, Quaternion, Vector

from . import motion, torch

KEY = "blendercam_take"
ROTATIONS = {'QUATERNION': ("rotation_quaternion", 4), 'AXIS_ANGLE': ("rotation_axis_angle", 4)}


def info(action):
    return action.get(KEY) if action else None


def of_camera(camera):
    return [a for a in bpy.data.actions if info(a) and info(a)["camera"] == camera.name]


def by_id(take_id):
    return next((a for a in bpy.data.actions if info(a) and info(a)["id"] == take_id), None)


def active(camera):
    action = camera.animation_data.action if camera and camera.animation_data else None
    return action if info(action) else None


def swap_action(id_data, action):
    """Assign an action, keeping the replaced one in the file."""
    anim = id_data.animation_data or id_data.animation_data_create()
    if anim.action == action:
        return
    if anim.action:
        anim.action.use_fake_user = True
    anim.action = action
    if action and action.slots and anim.action_slot is None:
        anim.action_slot = action.slots[0]


def _write_curves(action, id_data, channels):
    """channels: {(path, index): values}. Replaces everything else in the action."""
    slot = action.slots[0] if action.slots else action.slots.new(id_type=id_data.id_type, name=id_data.name)
    bag = anim_utils.action_ensure_channelbag_for_slot(action, slot)
    for curve in list(bag.fcurves):
        if (curve.data_path, curve.array_index) not in channels:
            bag.fcurves.remove(curve)
    start = info(action)["start"] if info(action) else action["start"]
    for (path, index), values in channels.items():
        curve = bag.fcurves.find(path, index=index) or bag.fcurves.new(path, index=index)
        points = curve.keyframe_points
        if len(points) != len(values):
            points.clear()
            points.add(len(values))
        co = np.empty((len(values), 2), np.float32)
        co[:, 0] = np.arange(len(values)) + start
        co[:, 1] = values
        points.foreach_set("co", co.ravel())
        points.foreach_set("interpolation", np.ones(len(values), np.int32))  # linear, one key a frame
        curve.update()


def create(scene, camera, recorded, samples, smooth):
    n = 1
    while bpy.data.actions.get(f"BlenderCam {n:03d}"):
        n += 1
    action = bpy.data.actions.new(f"BlenderCam {n:03d}")
    action.use_fake_user = True
    action[KEY] = {
        "id": recorded.id, "camera": camera.name, "start": recorded.start, "fps": recorded.fps,
        "t0": recorded.t0, "seconds": float(samples[-1, 0]), "samples": samples.ravel().tolist(),
        "lens": recorded.lens is not None, "focus": recorded.focus is not None,
    }
    if recorded.torch:
        action[KEY]["torch"] = [float(v) for v in recorded.torch]
    set_smooth_quietly(action, smooth)
    bake(scene, camera, action)  # before use(): this creates the slot that use() assigns
    use(scene, camera, action)
    return action


_quiet = False


def set_smooth_quietly(action, value):
    global _quiet
    _quiet = True
    try:
        action.blendercam_smooth = value
    finally:
        _quiet = False


def on_smooth_changed(action, context):
    take = info(action)
    if _quiet or not take:
        return
    camera = bpy.data.objects.get(take["camera"])
    if camera and camera.type == 'CAMERA':
        bake(context.scene, camera, action)
        context.scene.frame_set(context.scene.frame_current)


def bake(scene, camera, action):
    """Rebuilds the keys from the raw motion."""
    take = info(action)
    fps, start = take["fps"], take["start"]
    samples = np.array(take["samples"], dtype=float).reshape(-1, motion.COLUMNS)
    times = motion.frame_times(samples, fps)
    fx = None
    if "clip_times" in take:
        # Take the pose at the very moment each video frame was exposed.
        first = take["clip_start"] - start
        clip_times, clip_fx = np.array(take["clip_times"]), np.array(take["clip_fx"])
        index = np.arange(len(times)) - first
        inside = (index >= 0) & (index < len(clip_times))
        times[inside] = clip_times[index[inside]]
        fx = clip_fx[np.clip(index, 0, len(clip_fx) - 1)]
    raw = motion.resample(samples, times)
    rows = motion.smooth(raw, fps, action.blendercam_smooth)

    path, size = ROTATIONS.get(camera.rotation_mode, ("rotation_euler", 3))
    locations, rotations, previous = [], [], None
    current = scene.frame_current
    for i, row in enumerate(rows):
        loc, quat = Vector(row[:3]), Quaternion(row[3:7])
        if camera.parent:  # keys are local, so the parent has to be where it was
            scene.frame_set(start + i)
            space = camera.matrix_world @ camera.matrix_basis.inverted()
            loc, quat, _ = (space.inverted() @ Matrix.LocRotScale(loc, quat, None)).decompose()
        if size == 3:
            value = quat.to_euler(camera.rotation_mode, previous) if previous \
                else quat.to_euler(camera.rotation_mode)
            previous = value
        else:
            if previous and quat.dot(previous) < 0:
                quat.negate()
            previous = value = quat
            if path == "rotation_axis_angle":
                axis, angle = quat.to_axis_angle()
                value = (angle, *axis)
        locations.append(tuple(loc))
        rotations.append(tuple(value))
    if camera.parent:
        scene.frame_set(current)
    locations, rotations = np.array(locations), np.array(rotations)
    channels = {("location", i): locations[:, i] for i in range(3)}
    channels.update({(path, i): rotations[:, i] for i in range(size)})
    _write_curves(action, camera, channels)

    optics = {}
    if fx is not None:
        optics["lens", 0] = fx * camera.data.sensor_width
    elif take["lens"]:
        optics["lens", 0] = rows[:, 7]
    if take["focus"]:
        optics["dof.focus_distance", 0] = rows[:, 8]
    if optics:
        lens_action = take.get("lens_action")
        if not lens_action:
            lens_action = bpy.data.actions.new(action.name + " Lens")
            lens_action.use_fake_user = True
            lens_action["blendercam_lens"] = True
            lens_action["start"] = start
            take["lens_action"] = lens_action
        _write_curves(lens_action, camera.data, optics)
        if active(camera) == action:
            swap_action(camera.data, lens_action)

    if take.get("torch"):
        _bake_torch(scene, camera, action, times, raw, rows)


def _bake_torch(scene, camera, action, times, raw, rows):
    take, lamp = info(action), torch.ensure(scene, camera)
    sway = np.array([torch.sway(row[3:7], hand[3:7]) for row, hand in zip(rows, raw)])
    power = [torch.power_at(take["torch"], t) for t in times]
    for key, name, id_data, channels in (
            ("torch_action", " Torch", lamp, {("rotation_quaternion", i): sway[:, i] for i in range(4)}),
            ("torch_light_action", " Torch Light", lamp.data, {("energy", 0): power})):
        keys = take.get(key)
        if not keys:
            keys = bpy.data.actions.new(action.name + name)
            keys.use_fake_user = True
            keys["blendercam_torch"] = True
            keys["start"] = take["start"]
            take[key] = keys
        _write_curves(keys, id_data, channels)
    if active(camera) == action:
        _use_torch(camera, take)


def _use_torch(camera, take):
    lamp = torch.of(camera)
    if lamp and take.get("torch_action"):
        swap_action(lamp, take["torch_action"])
        swap_action(lamp.data, take["torch_light_action"])
    else:
        release_torch(camera)


def release_torch(camera):
    """Take recorded keys off the flashlight, leaving any made by hand."""
    lamp = torch.of(camera)
    for id_data in (lamp, lamp.data) if lamp else ():
        anim = id_data.animation_data
        if anim and anim.action and anim.action.get("blendercam_torch"):
            swap_action(id_data, None)


def use(scene, camera, action):
    """Put a take on the camera."""
    take = info(action)
    swap_action(camera, action)
    data = camera.data
    lens_action = take.get("lens_action")
    current = data.animation_data.action if data.animation_data else None
    if lens_action:
        swap_action(data, lens_action)
    elif current and current.get("blendercam_lens"):
        swap_action(data, None)
        data.lens, data.dof.focus_distance = take["samples"][8], take["samples"][9]
    _use_torch(camera, take)
    for background in data.background_images:
        if background.clip and background.clip.get("blendercam"):
            background.show_background_image = background.clip == take.get("clip")
    end = take["start"] + int(take["seconds"] * take["fps"])
    if scene.blendercam.extend_range and end > scene.frame_end:
        scene.frame_end = end


def delete(camera, action):
    take = info(action)
    lens_action, clip = take.get("lens_action"), take.get("clip")
    if active(camera) == action:
        camera.animation_data.action = None
        release_torch(camera)
    if clip:
        for background in list(camera.data.background_images):
            if background.clip == clip:
                camera.data.background_images.remove(background)
    for extra in (lens_action, take.get("torch_action"), take.get("torch_light_action")):
        if extra:
            bpy.data.actions.remove(extra)
    bpy.data.actions.remove(action)


def read_clip_meta(meta):
    """Checked copy of what the phone said about its video, or ValueError."""
    times, fx = [float(v) for v in meta["times"]], [float(v) for v in meta["fx"]]
    if not times or len(times) != len(fx) or not all(map(math.isfinite, times + fx)) \
            or min(fx) <= 0 or any(b < a for a, b in zip(times, times[1:])):
        raise ValueError("bad clip description")
    return {"id": str(meta["id"]), "times": times, "fx": fx}


def attach_clip(scene, camera, action, meta, path):
    """Show the phone's own video behind the camera and match the keys to it.

    The video has the scene's frame rate, so one video frame is one scene frame.
    """
    take = info(action)
    first = round((meta["times"][0] - take["t0"]) * take["fps"])
    take["clip_start"] = take["start"] + first
    take["clip_times"] = [t - take["t0"] for t in meta["times"]]
    take["clip_fx"] = meta["fx"]
    clip = bpy.data.movieclips.load(path)
    clip["blendercam"] = True
    clip.frame_start = take["clip_start"]
    take["clip"] = clip
    data = camera.data
    background = data.background_images.new()
    background.source = 'MOVIE_CLIP'
    background.clip = clip
    background.alpha = 1.0
    data.show_background_images = True
    background.show_background_image = active(camera) == action
    bake(scene, camera, action)

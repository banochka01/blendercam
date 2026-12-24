# SPDX-License-Identifier: GPL-3.0-or-later
"""The live session: phone messages in, camera motion, takes and viewfinder frames out."""
import math
import os
import tempfile
import threading
import time
import traceback

import bpy
import gpu
import numpy as np
from mathutils import Matrix, Quaternion, Vector

from . import net
from .rig import Rig, resample

TICK = 1 / 60
FLAGS = {"lockX": 0, "lockY": 1, "lockZ": 2}


class Encoder:
    """Compresses frames off the main thread; keeps only the newest one."""

    def __init__(self, server):
        import OpenImageIO
        self.oiio = OpenImageIO
        self.server = server
        self.cond = threading.Condition()
        self.job = None
        self.busy = False
        self.stopped = False
        fd, self.path = tempfile.mkstemp(suffix=".jpg", prefix="blendercam_")
        os.close(fd)
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def submit(self, pixels, quality):
        with self.cond:
            self.job, self.busy = (pixels, quality), True
            self.cond.notify_all()

    def stop(self):
        with self.cond:
            self.stopped = True
            self.cond.notify_all()
        self.thread.join(2)
        try:
            os.remove(self.path)
        except OSError:
            pass

    def _run(self):
        while True:
            with self.cond:
                self.cond.wait_for(lambda: self.stopped or self.job)
                if self.stopped:
                    return
                (pixels, quality), self.job = self.job, None
            try:
                self.server.send_frame(self._encode(pixels, quality))
            except Exception:
                traceback.print_exc()
            self.busy = False

    def _encode(self, pixels, quality):
        rgb = np.ascontiguousarray(pixels[::-1, :, :3])
        height, width = rgb.shape[:2]
        spec = self.oiio.ImageSpec(width, height, 3, "uint8")
        spec.attribute("Compression", f"jpeg:{quality}")
        out = self.oiio.ImageOutput.create(self.path)
        if not out or not out.open(self.path, spec):
            raise RuntimeError(self.oiio.geterror())
        out.write_image(rgb)
        out.close()
        with open(self.path, "rb") as f:
            return f.read()


def find_view():
    """The 3D viewport to stream: one looking through the camera, else the largest."""
    best, best_rank = None, None
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type != 'VIEW_3D':
                continue
            space = area.spaces.active
            region = next((r for r in area.regions if r.type == 'WINDOW'), None)
            if region is None or space.region_3d is None:
                continue
            rank = (space.region_3d.view_perspective == 'CAMERA', area.width * area.height)
            if best is None or rank > best_rank:
                best, best_rank = (window, area, region, space), rank
    return best


def rotation_path(obj):
    return {'QUATERNION': "rotation_quaternion",
            'AXIS_ANGLE': "rotation_axis_angle"}.get(obj.rotation_mode, "rotation_euler")


def swap_action(id_data, action):
    """Assign an action, keeping the replaced one in the file."""
    anim = id_data.animation_data or id_data.animation_data_create()
    if anim.action:
        anim.action.use_fake_user = True
    anim.action = action


class Take:
    def __init__(self, scene, camera):
        self.scene_name = scene.name
        self.camera_name = camera.name
        self.start = scene.frame_current
        self.fps = scene.render.fps / scene.render.fps_base
        self.t0 = None
        self.samples = []  # (seconds, loc, quat, lens, focus)
        self.lens = self.focus = None  # set once changed from the phone during the take
        anim = camera.animation_data
        self.old_action = anim.action if anim else None
        self.old_slot = getattr(anim, "action_slot", None) if anim else None

    @property
    def seconds(self):
        return self.samples[-1][0] if self.samples else 0.0


class Engine:
    def __init__(self, port, code):
        self.server = net.Server(port, code)
        self.addresses = net.lan_addresses()
        self.encoder = Encoder(self.server)
        self.rig = Rig()
        self.phone = None
        self.tracking = 0
        self.hold = False
        self.take = None
        self.camera_name = None
        self.home = None
        self.offscreen = None
        self.next_frame = 0.0
        self.sent_state = None
        self.next_state = 0.0
        self.error = ""

    def stop(self):
        try:
            if self.take:
                self.finish_take()
        finally:
            self.server.stop()
            self.encoder.stop()
            self._free_offscreen()

    def _free_offscreen(self):
        if self.offscreen:
            self.offscreen.free()
            self.offscreen = None

    # Main loop

    def tick(self):
        # Datablocks must not change under a running render.
        if bpy.app.is_job_running('RENDER'):
            return
        scene = bpy.context.scene
        settings = scene.blendercam
        camera = settings.camera or scene.camera
        if camera and camera.type != 'CAMERA':
            camera = None

        if self.take and (not camera or camera.name != self.take.camera_name
                          or scene.name != self.take.scene_name):
            self.finish_take()
        name = camera.name if camera else None
        if name != self.camera_name:
            self.camera_name = name
            self.home = camera.matrix_world.copy() if camera else None
            if camera:
                self.anchor(camera)
        self._load_settings(settings)

        pose = None
        inbox = self.server.inbox
        for _ in range(len(inbox)):
            kind, data = inbox.popleft()
            if kind == "pose":
                pose = self._on_pose(data, camera) or pose
            elif kind == "json":
                if pose and camera:  # commands act on the current camera, so apply it first
                    self._apply(camera, pose)
                    pose = None
                try:
                    self._on_message(data, scene, settings, camera)
                except (TypeError, ValueError, KeyError, OverflowError):
                    pass  # malformed value from the network
                self._load_settings(settings)
            elif kind == "connected":
                self.phone = data
                self.sent_state = None
                if camera:
                    self.anchor(camera)
            elif kind == "disconnected":
                self.phone = None
                self.tracking = 0
                if self.take:
                    self.finish_take()

        if self.playing() and not self.take and not self.hold:
            self.hold = True  # let the animation be watched instead of fighting it
        if self.take:
            frame = self.take.start + int(self.take.seconds * self.take.fps)
            if frame != scene.frame_current:
                scene.frame_set(frame)
                if pose is None and self.take.samples:
                    pose = self.take.samples[-1][1:3]
            if self.take.lens is not None:
                camera.data.lens = self.take.lens
            if self.take.focus is not None:
                camera.data.dof.focus_distance = self.take.focus
        if pose and camera and not self.hold:
            self._apply(camera, pose)

        now = time.monotonic()
        if camera and settings.stream and now >= self.next_frame \
                and self.server.wants_frame() and not self.encoder.busy:
            began = time.perf_counter()
            self._capture(scene, settings, camera)
            cost = time.perf_counter() - began
            # Heavy scenes: never spend more than about half the time on the viewfinder.
            self.next_frame = now + max(1 / settings.stream_fps - TICK / 2, 2 * cost)
        if now >= self.next_state and self.server.connected:
            self.next_state = now + 0.1
            state = self._state(scene, settings, camera)
            if state != self.sent_state:
                self.sent_state = state
                self.server.send_json(state)

    def playing(self):
        return any(w.screen.is_animation_playing for w in bpy.context.window_manager.windows)

    def _load_settings(self, settings):
        rig = self.rig
        rig.scale, rig.smooth = settings.scale, settings.smooth
        rig.lock_pos = list(settings.lock_pos)
        rig.lock_pan, rig.lock_tilt = settings.lock_pan, settings.lock_tilt
        rig.level = settings.level

    # Camera

    def anchor(self, camera, matrix=None):
        loc, quat, _ = (matrix or camera.matrix_world).decompose()
        self.rig.anchor(loc, quat)

    def go_home(self, camera):
        if self.home:
            self._apply(camera, self.home.decompose()[:2])
            self.anchor(camera, self.home)

    def _apply(self, camera, pose):
        loc, quat = pose
        camera.matrix_world = Matrix.LocRotScale(
            Vector(loc), Quaternion(quat), camera.matrix_world.to_scale())

    def _on_pose(self, data, camera):
        t, pos, quat, self.tracking = data
        if self.tracking == 0 or not camera:
            return None
        if self.hold:
            if self.take and self.take.samples and self.take.t0 is not None:
                self._sample(t, *self.take.samples[-1][1:3], camera)
            return None
        pose = self.rig.feed(t, pos, quat)
        if self.take:
            self._sample(t, *pose, camera)
        return pose

    def _sample(self, t, loc, quat, camera):
        take = self.take
        if take.t0 is None:
            take.t0 = t
        t -= take.t0
        if take.samples and t <= take.samples[-1][0]:
            return
        take.samples.append((t, tuple(loc), tuple(quat), camera.data.lens,
                             camera.data.dof.focus_distance))

    def set_hold(self, hold, camera):
        if self.hold and not hold and camera:
            bpy.context.view_layer.update()
            self.anchor(camera)
        self.hold = hold

    # Commands from the phone

    def _on_message(self, m, scene, settings, camera):
        kind = m.get("t")
        if kind == "set":
            self._on_set(m, settings, camera)
        elif not camera:
            self.toast("В сцене нет камеры")
        elif kind == "rec":
            if m.get("on") and not self.take:
                self.start_take(scene, camera)
            elif not m.get("on") and self.take:
                self.finish_take()
        elif kind == "hold":
            if self.playing() and not m.get("on"):
                self.toggle_play()
            self.set_hold(bool(m.get("on")), camera)
        elif kind == "home" and not self.take:
            self.hold = False
            self.go_home(camera)
        elif kind == "reanchor":
            if not self.hold:
                bpy.context.view_layer.update()
                self.anchor(camera)
        elif kind == "play" and not self.take:
            if not self.playing():
                self.hold = True
            self.toggle_play()
        elif kind == "tapFocus":
            self.tap_focus(scene, camera, float(m["x"]), float(m["y"]))

    def _on_set(self, m, settings, camera):
        for key, i in FLAGS.items():
            if key in m:
                settings.lock_pos[i] = bool(m[key])
        for key, attr in (("lockPan", "lock_pan"), ("lockTilt", "lock_tilt"), ("level", "level")):
            if key in m:
                setattr(settings, attr, bool(m[key]))
        for key in ("scale", "smooth"):
            if key in m and math.isfinite(float(m[key])):
                setattr(settings, key, float(m[key]))
        if not camera:
            return
        if "lens" in m and math.isfinite(float(m["lens"])):
            camera.data.lens = float(m["lens"])
            if self.take:
                self.take.lens = camera.data.lens
        if "dof" in m:
            camera.data.dof.use_dof = bool(m["dof"])
        if "focus" in m and math.isfinite(float(m["focus"])):
            self.set_focus(camera, float(m["focus"]))

    def set_focus(self, camera, distance):
        camera.data.dof.focus_distance = distance
        if self.take:
            self.take.focus = camera.data.dof.focus_distance

    def tap_focus(self, scene, camera, x, y):
        """x, y: 0..1 from the top left of the picture."""
        if camera.data.dof.focus_object:
            self.toast("Фокус привязан к объекту в Blender")
            return
        depsgraph = bpy.context.evaluated_depsgraph_get()
        world = camera.matrix_world.normalized()
        width, height = self._size(scene, 960)
        inverse = camera.calc_matrix_camera(depsgraph, x=width, y=height).inverted()
        ndc = (2 * x - 1, 1 - 2 * y)
        near = world @ _unproject(inverse, ndc, -1)
        far = world @ _unproject(inverse, ndc, 1)
        hit, location, *_ = scene.ray_cast(depsgraph, near, (far - near).normalized())
        if not hit:
            self.toast("Здесь не на что навестись")
            return
        camera.data.dof.use_dof = True
        self.set_focus(camera, -(world.inverted() @ location).z)

    def toggle_play(self):
        window = bpy.context.window_manager.windows[0]
        with bpy.context.temp_override(window=window, screen=window.screen):
            bpy.ops.screen.animation_play()

    def toast(self, text):
        self.server.send_json({"t": "toast", "text": text})

    # Takes

    def start_take(self, scene, camera):
        if self.playing():
            self.toggle_play()
        if self.tracking == 0:
            self.toast("Телефон ещё не видит окружение")
            return
        self.set_hold(False, camera)
        self.take = Take(scene, camera)
        if camera.animation_data and camera.animation_data.action:
            swap_action(camera, None)  # the old motion must not pull the camera meanwhile

    def finish_take(self):
        take, self.take = self.take, None
        scene = bpy.data.scenes.get(take.scene_name)
        camera = bpy.data.objects.get(take.camera_name)
        if not scene or not camera:
            return
        rows = resample(take.samples, take.fps)
        if len(rows) < 2:
            if take.old_action:
                swap_action(camera, take.old_action)
                if take.old_slot:
                    camera.animation_data.action_slot = take.old_slot
            self.toast("Дубль слишком короткий, не сохранён")
            return
        action = bpy.data.actions.new("BlenderCam 001")
        action.use_fake_user = True
        swap_action(camera, action)
        data_action = None
        if take.lens is not None or take.focus is not None:
            data_action = bpy.data.actions.new(action.name + " Lens")
            data_action.use_fake_user = True
            swap_action(camera.data, data_action)

        path = rotation_path(camera)
        scale = camera.matrix_world.to_scale()
        previous = None
        for i, (loc, quat, lens, focus) in enumerate(rows):
            frame = take.start + i
            if camera.parent:  # keys are local, so the parent has to be where it was
                scene.frame_set(frame)
            camera.matrix_world = Matrix.LocRotScale(Vector(loc), Quaternion(quat), scale)
            if path == "rotation_quaternion":
                q = camera.rotation_quaternion.copy()
                if previous and q.dot(previous) < 0:
                    q.negate()
                    camera.rotation_quaternion = q
                previous = q
            camera.keyframe_insert("location", frame=frame)
            camera.keyframe_insert(path, frame=frame)
            if take.lens is not None:
                camera.data.lens = lens
                camera.data.keyframe_insert("lens", frame=frame)
            if take.focus is not None:
                camera.data.dof.focus_distance = focus
                camera.data.keyframe_insert("dof.focus_distance", frame=frame)

        end = take.start + len(rows) - 1
        if scene.blendercam.extend_range and end > scene.frame_end:
            scene.frame_end = end
        scene.frame_set(take.start)
        self.hold = True  # show the take; the phone resumes when asked
        self.toast(f"Сохранено: {action.name}, {len(rows)} кадров")
        try:
            bpy.ops.ed.undo_push(message="BlenderCam take")
        except RuntimeError:
            pass

    # Viewfinder

    def _size(self, scene, longest):
        r = scene.render
        aspect = (r.resolution_x * r.pixel_aspect_x) / (r.resolution_y * r.pixel_aspect_y)
        w, h = (longest, longest / aspect) if aspect >= 1 else (longest * aspect, longest)
        return max(16, round(w / 2) * 2), max(16, round(h / 2) * 2)

    def _capture(self, scene, settings, camera):
        view = find_view()
        if not view or bpy.app.background:
            return
        window, _area, region, space = view
        size = self._size(scene, int(settings.stream_size))
        if self.offscreen and (self.offscreen.width, self.offscreen.height) != size:
            self._free_offscreen()
        if not self.offscreen:
            self.offscreen = gpu.types.GPUOffScreen(*size)
        layer = window.view_layer
        layer.update()
        projection = camera.calc_matrix_camera(layer.depsgraph, x=size[0], y=size[1])
        overlay = space.overlay
        hide = settings.hide_overlays and overlay.show_overlays
        if hide:
            overlay.show_overlays = False
        try:
            self.offscreen.draw_view3d(
                window.scene, layer, space, region,
                camera.matrix_world.normalized().inverted(), projection,
                do_color_management=True)
        finally:
            if hide:
                overlay.show_overlays = True
        pixels = np.asarray(self.offscreen.texture_color.read(), dtype=np.uint8)
        self.encoder.submit(pixels.reshape(size[1], size[0], 4), settings.stream_quality)

    def _state(self, scene, settings, camera):
        state = {
            "t": "state", "camera": camera.name if camera else None,
            "rec": self.take is not None, "hold": self.hold, "playing": self.playing(),
            "frame": scene.frame_current,
            "fps": round(scene.render.fps / scene.render.fps_base, 3),
            "video": bool(settings.stream and find_view()),
            "scale": settings.scale, "smooth": settings.smooth,
            "lockX": settings.lock_pos[0], "lockY": settings.lock_pos[1],
            "lockZ": settings.lock_pos[2], "lockPan": settings.lock_pan,
            "lockTilt": settings.lock_tilt, "level": settings.level,
        }
        if camera:
            dof = camera.data.dof
            state.update(lens=camera.data.lens, dof=dof.use_dof, focus=dof.focus_distance,
                         focusObject=dof.focus_object.name if dof.focus_object else None)
        return state


def _unproject(inverse, ndc, z):
    v = inverse @ Vector((*ndc, z, 1.0))
    return v.to_3d() / v.w


engine = None


def _timer():
    if engine is None:
        return None
    try:
        engine.tick()
        engine.error = ""
    except Exception as e:
        if engine.error != str(e):  # do not flood the console 60 times a second
            traceback.print_exc()
        engine.error = str(e)
        return 0.5
    return TICK


def start(port, code):
    global engine
    stop()
    engine = Engine(port, code)
    bpy.app.timers.register(_timer, persistent=True)


def stop():
    global engine
    old, engine = engine, None
    if bpy.app.timers.is_registered(_timer):
        bpy.app.timers.unregister(_timer)
    if old:
        old.stop()


def on_load():
    """Another file was opened: nothing remembered about the old one is valid."""
    if engine:
        engine.take = None  # its scene is gone
        engine.camera_name = engine.home = None
        engine.hold = False

# SPDX-License-Identifier: GPL-3.0-or-later
"""The live session: phone messages in, camera motion, takes and viewfinder frames out."""
import math
import os
import statistics
import tempfile
import threading
import time
import traceback
import uuid

import bpy
import gpu
import numpy as np
from mathutils import Matrix, Quaternion, Vector

from . import net, takes, torch, video
from .rig import Rig

TICK = 1 / 60
FLAGS = {"lockX": 0, "lockY": 1, "lockZ": 2}


class Encoder:
    """Compresses frames off the main thread: H.264 where possible, JPEG otherwise."""

    def __init__(self, server):
        import OpenImageIO
        self.oiio = OpenImageIO
        self.server = server
        self.cond = threading.Condition()
        self.job = None
        self.busy = False
        self.h264 = None
        self.need_key = True
        self.stopped = False
        fd, self.path = tempfile.mkstemp(suffix=".jpg", prefix="blendercam_")
        os.close(fd)
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def submit(self, pixels, quality, fps):
        with self.cond:
            self.job, self.busy = (pixels, quality, fps), True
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
                (pixels, quality, fps), self.job = self.job, None
            try:
                if video.available and self.server.h264:
                    self.server.send_frame(net.H264, self._encode_h264(pixels, quality, fps))
                else:
                    self.server.send_frame(net.JPEG, self._encode_jpeg(pixels, quality))
            except Exception:
                traceback.print_exc()
            self.busy = False

    def _encode_h264(self, pixels, quality, fps):
        size = pixels.shape[1], pixels.shape[0]
        if not self.h264 or self.h264.size != size or self.h264.quality != quality:
            self.h264 = video.H264Encoder(*size, fps, quality)
        if self.need_key:
            self.need_key, self.h264.key = False, True
        return self.h264.encode(np.ascontiguousarray(pixels[::-1]))

    def _encode_jpeg(self, pixels, quality):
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


def has_sound(scene):
    editor = scene.sequence_editor
    strips = getattr(editor, "strips_all", None) or getattr(editor, "sequences_all", ()) if editor else ()
    return any(s.type == 'SOUND' and not s.mute for s in strips) \
        or any(o.type == 'SPEAKER' for o in scene.objects)


class Recording:
    def __init__(self, scene, camera, take_id, with_clip):
        self.id = take_id
        self.with_clip = with_clip
        self.scene_name = scene.name
        self.camera_name = camera.name
        self.start = scene.frame_current
        self.fps = scene.render.fps / scene.render.fps_base
        self.t0 = None
        self.samples = []  # rows for motion.py
        self.lens = self.focus = None  # set once changed from the phone during the take
        anim = camera.animation_data
        self.old_action = anim.action if anim else None
        self.restore = None  # scene settings to put back after recording with sound
        self.lags = []
        self.torch = []  # time, power, time, power: one pair for every change

    @property
    def seconds(self):
        return self.samples[-1][0] if self.samples else 0.0


class Engine:
    def __init__(self, port, code):
        self.server = net.Server(port, code)
        self.addresses = net.lan_addresses()
        self.encoder = Encoder(self.server)
        self.rig = Rig()
        self.raw = Rig()  # the same motion without smoothing: this is what gets recorded
        self.phone = None
        self.tracking = 0
        self.hold = False
        self.take = None
        self.pull = None  # focus pull: (start time, from, to, seconds)
        self.clock = 0.0  # time of the last pose, by the phone's clock
        self.velocity = (0.0, 0.0, 0.0)
        self.sway = Quaternion()  # the hand relative to the smoothed camera
        self.camera_name = None
        self.home = None
        self.offscreen = None
        self.next_frame = 0.0
        self.cost = 0.0  # seconds the last picture took
        self.waiting = None  # a pose not on the camera yet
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
        self.server.clip_dir = clip_folder()

        pose = smooth = None
        inbox = self.server.inbox
        for _ in range(len(inbox)):
            kind, data = inbox.popleft()
            if kind == "pose":
                pose = self._on_pose(data, camera) or pose
            elif kind == "json":
                if data.get("t") == "takeSmooth":
                    smooth = data  # a slider being dragged: only the last value matters
                    continue
                pose = pose or self.waiting
                if pose and camera and not self.hold:  # commands act on the current camera, so apply it first
                    self._apply(camera, pose)
                pose = self.waiting = None
                try:
                    self._on_message(data, scene, settings, camera)
                except (TypeError, ValueError, KeyError, OverflowError):
                    pass  # malformed value from the network
                self._load_settings(settings)
            elif kind == "connected":
                self.phone = data
                self.sent_state = None
                self.velocity = (0.0, 0.0, 0.0)
                self.encoder.need_key = True
                if camera:
                    self.anchor(camera)
            elif kind == "disconnected":
                self.phone = None
                self.tracking = 0
                self.pull = None
                if self.take:
                    self.finish_take()
            elif kind == "clip":
                self._on_clip(scene, *data)
        if smooth and camera and not self.take:
            self._smooth_take(camera, smooth)

        if self.take and self.take.restore and not self.playing():
            self.finish_take()  # playback was stopped from Blender
            pose = None
        if self.playing() and not self.take and not self.hold:
            self.hold = True  # let the animation be watched instead of fighting it
        if self.take:
            if self.take.restore:  # playback moves the timeline, to keep it on the sound
                passed = scene.frame_current - self.take.start
                if passed > 2 and self.take.samples:
                    self.take.lags.append(self.take.seconds - (passed + 0.5) / self.take.fps)
            else:
                frame = self.take.start + int(self.take.seconds * self.take.fps)
                if frame != scene.frame_current:
                    scene.frame_set(frame)
            if self.take.lens is not None:
                camera.data.lens = self.take.lens
            if self.take.focus is not None:
                camera.data.dof.focus_distance = self.take.focus
        now = time.monotonic()
        due = (camera and settings.stream and now >= self.next_frame
               and self.server.wants_frame() and not self.encoder.busy)
        self.waiting = pose or self.waiting
        # Every move redraws Blender's own window. In a heavy scene move once per picture instead.
        if due or self.cost < 0.04 or now > self.next_frame + 0.1:
            if self.waiting and camera and not self.hold:
                self._apply(camera, self.waiting)
            self.waiting = None
            if camera:
                self._shine(scene, settings, camera)

        if due:
            began = time.perf_counter()
            self._capture(scene, settings, camera)
            self.cost = time.perf_counter() - began
            # Heavy scenes: leave Blender some time of its own.
            self.next_frame = now + max(1 / settings.stream_fps - TICK / 2, min(1.3 * self.cost, 0.5))
        if now >= self.next_state and self.server.connected:
            self.next_state = now + 0.1
            state = self._state(scene, settings, camera)
            if state != self.sent_state:
                self.sent_state = state
                self.server.send_json(state)

    def playing(self):
        return any(w.screen.is_animation_playing for w in bpy.context.window_manager.windows)

    def _load_settings(self, settings):
        self.rig.smooth, self.raw.smooth = settings.smooth, 0.0
        for rig in (self.rig, self.raw):
            rig.scale = settings.scale
            rig.lock_pos = list(settings.lock_pos)
            rig.lock_pan, rig.lock_tilt = settings.lock_pan, settings.lock_tilt
            rig.level = settings.level
            rig.velocity = tuple(v * settings.fly_speed for v in self.velocity)

    # Camera

    def anchor(self, camera, matrix=None):
        loc, quat, _ = (matrix or camera.matrix_world).decompose()
        self.rig.anchor(loc, quat)
        self.raw.anchor(loc, quat)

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
        self.clock = t
        if camera and self.pull:
            self._advance_pull(camera, t)
        if self.tracking == 0 or not camera:
            return None
        if self.hold:
            if self.take and self.take.samples and self.take.t0 is not None:
                self._sample(t, self.take.samples[-1][1:4], self.take.samples[-1][4:8], camera)
            return None
        pose = self.rig.feed(t, pos, quat)
        raw = self.raw.feed(t, pos, quat)
        self.sway = torch.sway(pose[1], raw[1])
        if self.take:
            self._sample(t, *raw, camera)
        return pose

    def _sample(self, t, loc, quat, camera):
        take = self.take
        if take.t0 is None:
            take.t0 = t
        t -= take.t0
        if take.samples and t <= take.samples[-1][0]:
            return
        take.samples.append((t, *loc, *quat, camera.data.lens, camera.data.dof.focus_distance))
        settings = bpy.data.scenes[take.scene_name].blendercam
        power = settings.torch_power if settings.torch else 0.0
        if power != (take.torch[-1] if take.torch else 0.0):
            take.torch += (t, power)

    def _shine(self, scene, settings, camera):
        lamp = torch.ensure(scene, camera) if settings.torch else torch.of(camera)
        if not lamp or (self.hold and torch.keyed(lamp)):
            return  # a take is on show, with its own flashlight
        power = settings.torch_power if settings.torch else 0.0
        if lamp.data.energy != power:
            lamp.data.energy = power
        if power and lamp.rotation_quaternion != self.sway:
            lamp.rotation_quaternion = self.sway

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
        elif kind == "key":
            self.encoder.need_key = True
        elif not camera:
            self.toast("В сцене нет камеры")
            if kind == "rec":
                self.server.send_json({"t": "recDenied"})
        elif kind == "rec":
            if m.get("on") and not self.take:
                self.start_take(scene, camera, str(m.get("id") or uuid.uuid4())[:64], bool(m.get("clip")))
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
        elif kind == "fly":
            self.velocity = tuple(max(-1.0, min(1.0, float(m[k]))) for k in ("x", "y", "z"))
        elif kind == "pull":
            self.start_pull(camera, float(m["to"]), float(m["seconds"]))
        elif kind in ("takeUse", "takeDelete") and not self.take:
            action = takes.by_id(str(m["id"]))
            if not action:
                return
            if self.playing():
                self.toggle_play()
            self.hold = True
            if kind == "takeDelete":
                takes.delete(camera, action)
            else:
                takes.use(scene, camera, action)
                scene.frame_set(takes.info(action)["start"])
            push_undo("BlenderCam take")
        elif kind == "tapFocus":
            self.tap_focus(scene, camera, float(m["x"]), float(m["y"]))

    def _on_set(self, m, settings, camera):
        for key, i in FLAGS.items():
            if key in m:
                settings.lock_pos[i] = bool(m[key])
        for key, attr in (("lockPan", "lock_pan"), ("lockTilt", "lock_tilt"), ("level", "level"),
                          ("torch", "torch")):
            if key in m:
                setattr(settings, attr, bool(m[key]))
        for key, attr in (("scale", "scale"), ("smooth", "smooth"), ("flySpeed", "fly_speed"),
                          ("torchPower", "torch_power")):
            if key in m and math.isfinite(float(m[key])):
                setattr(settings, attr, float(m[key]))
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

    def start_pull(self, camera, target, seconds):
        dof = camera.data.dof
        if dof.focus_object:
            self.toast("Фокус привязан к объекту в Blender")
        elif math.isfinite(target) and target > 0:
            dof.use_dof = True
            self.pull = (self.clock, max(dof.focus_distance, 0.01), target, min(max(seconds, 0.0), 60.0))

    def _advance_pull(self, camera, t):
        began, a, b, seconds = self.pull
        f = 1.0 if seconds <= 0 else min(max((t - began) / seconds, 0.0), 1.0)
        pull = self.pull if f < 1.0 else None
        f = f * f * (3 - 2 * f)
        self.set_focus(camera, math.exp(math.log(a) + (math.log(b) - math.log(a)) * f))
        self.pull = pull

    def set_focus(self, camera, distance):
        self.pull = None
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

    def start_take(self, scene, camera, take_id, with_clip):
        if self.playing():
            self.toggle_play()
        if self.tracking == 0:
            self.toast("Телефон ещё не видит окружение")
            self.server.send_json({"t": "recDenied"})
            return
        self.set_hold(False, camera)
        self.take = take = Recording(scene, camera, take_id, with_clip)
        if camera.animation_data and camera.animation_data.action:
            takes.swap_action(camera, None)  # the old motion must not pull the camera meanwhile
        takes.release_torch(camera)
        if scene.blendercam.record_sound and has_sound(scene):
            take.restore = (scene.frame_end, scene.sync_mode, scene.use_preview_range)
            scene.frame_end = 1048574  # or playback would jump back to the start
            scene.sync_mode = 'AUDIO_SYNC'
            scene.use_preview_range = False
            self.toggle_play()

    def finish_take(self):
        take, self.take = self.take, None
        scene = bpy.data.scenes.get(take.scene_name)
        camera = bpy.data.objects.get(take.camera_name)
        if scene and take.restore:
            if self.playing():
                self.toggle_play()
            scene.frame_end, scene.sync_mode, scene.use_preview_range = take.restore
        if not scene or not camera:
            return
        samples = np.array(take.samples, dtype=float)
        if take.lags:  # frame N is the pose held while frame N was on screen and in the speakers
            lag = statistics.median(take.lags)
            samples[:, 0] -= lag
            take.torch[::2] = [t - lag for t in take.torch[::2]]
            take.t0 += lag
        if len(samples) < 2 or samples[-1, 0] * take.fps < 1:
            if take.old_action:
                takes.swap_action(camera, take.old_action)
            scene.frame_set(take.start)
            self.toast("Дубль слишком короткий, не сохранён")
            return
        smooth = 0.0 if take.with_clip else scene.blendercam.smooth
        action = takes.create(scene, camera, take, samples, smooth)
        scene.frame_set(take.start)
        self.hold = True  # show the take; the phone resumes when asked
        self.toast(f"Сохранено: {action.name}")
        push_undo("BlenderCam take")

    def _smooth_take(self, camera, m):
        action = takes.by_id(str(m.get("id")))
        value = m.get("value")
        if action and isinstance(value, (int, float)) and math.isfinite(value):
            self.hold = True
            action.blendercam_smooth = value

    def _on_clip(self, scene, meta, path):
        try:
            meta = takes.read_clip_meta(meta)
        except (KeyError, TypeError, ValueError):
            os.remove(path)
            return
        action = takes.by_id(meta["id"])
        camera = bpy.data.objects.get(takes.info(action)["camera"]) if action else None
        name = bpy.path.clean_name(action.name if action else "BlenderCam")
        target, n = f"{os.path.splitext(path)[0]}.mp4", 1
        while n < 10000:
            wanted = os.path.join(os.path.dirname(path), f"{name}_{n:02d}.mp4")
            if not os.path.exists(wanted):
                target = wanted
                break
            n += 1
        os.rename(path, target)
        self.server.send_json({"t": "clipDone", "id": meta["id"]})
        if not camera or camera.type != 'CAMERA':
            self.toast("Видео сохранено, но дубля для него уже нет")
            return
        takes.attach_clip(scene, camera, action, meta, target)
        scene.frame_set(scene.frame_current)
        self.toast("Видео с телефона добавлено к дублю")
        push_undo("BlenderCam video")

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
        # EEVEE would draw every viewport sample for each picture.
        eevee, samples = scene.eevee, scene.eevee.taa_samples
        if samples != settings.stream_samples:
            eevee.taa_samples = settings.stream_samples
        layer = window.view_layer
        layer.update()
        projection = camera.calc_matrix_camera(layer.depsgraph, x=size[0], y=size[1])
        overlay = space.overlay
        hide = settings.hide_overlays and overlay.show_overlays
        shading, look = space.shading, space.shading.type
        change = settings.stream_shading not in ('VIEW', look)
        if change:
            shading.type = settings.stream_shading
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
            if change:
                shading.type = look
            if eevee.taa_samples != samples:
                eevee.taa_samples = samples
        pixels = np.asarray(self.offscreen.texture_color.read(), dtype=np.uint8)
        self.encoder.submit(pixels.reshape(size[1], size[0], 4), settings.stream_quality,
                            settings.stream_fps)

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
            "flySpeed": settings.fly_speed, "torch": settings.torch,
            "torchPower": settings.torch_power, "takes": [],
        }
        if camera:
            dof = camera.data.dof
            used = takes.active(camera)
            state["takes"] = [
                {"id": takes.info(a)["id"], "name": a.name, "seconds": round(takes.info(a)["seconds"], 1),
                 "clip": "clip" in takes.info(a), "active": a == used,
                 "smooth": a.blendercam_smooth} for a in takes.of_camera(camera)]
            state.update(ortho=camera.data.type == 'ORTHO', lens=camera.data.lens, dof=dof.use_dof, focus=dof.focus_distance,
                         focusObject=dof.focus_object.name if dof.focus_object else None)
        return state


def push_undo(message):
    try:
        bpy.ops.ed.undo_push(message=message)
    except RuntimeError:
        pass


def clip_folder():
    """Next to the .blend file, or in the add-on's own folder while it is unsaved."""
    if bpy.data.filepath:
        return os.path.join(os.path.dirname(bpy.data.filepath), "blendercam")
    return os.path.join(bpy.utils.extension_path_user(__package__, create=True), "video")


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
        engine.pull = None
        engine.camera_name = engine.home = None
        engine.hold = False

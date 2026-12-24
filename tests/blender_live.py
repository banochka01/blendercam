"""End-to-end check inside a real Blender window, with a scripted phone.

blender --factory-startup --python tests/blender_live.py -- OUTPUT_DIR PART
PART is basics, takes, edges or torch; they are independent and can run at the same time.
Expects the extension to be installed in the active profile.
"""
import json
import math
import os
import socket
import struct
import sys
import threading
import time
import traceback
import wave

import bpy
import numpy as np
from mathutils import Matrix, Vector

OUT, PART = sys.argv[sys.argv.index("--") + 1:]
PORT = 18765 + ["basics", "takes", "edges", "torch"].index(PART)
PKG = "bl_ext.user_default.blendercam"


class Phone:
    def __init__(self, port, code, h264=True):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=10)
        self.lock = threading.Lock()
        self.state, self.toasts, self.frames, self.jpeg = {}, [], 0, b""
        self.pos, self.yaw, self.speed, self.open = [0, 0, 0], 0.0, 0.0, True
        self.log, self.shake, self.kinds, self.denied = [], 0.0, set(), 0
        import av
        self.av, self.decoder, self.picture = av, av.CodecContext.create("h264", "r"), None
        self.send({"t": "hello", "v": 2, "code": code, "name": "Fake", "video": ["h264"] if h264 else []})
        threading.Thread(target=self.read, daemon=True).start()
        threading.Thread(target=self.poses, daemon=True).start()

    def raw(self, kind, data):
        with self.lock:
            self.s.sendall(struct.pack(">IB", len(data) + 1, kind) + data)

    def send(self, m):
        self.raw(1, json.dumps(m).encode())

    def poses(self):
        try:
            while self.open:
                self.pos[0] += self.speed / 60
                h = self.yaw / 2
                now = time.perf_counter()
                self.log.append((now, *self.pos))
                pos = (self.pos[0], self.pos[1] + self.shake * math.sin(now * 50), self.pos[2])
                self.raw(2, struct.pack("<d7fB", now, *pos,
                                        0, math.sin(h), 0, math.cos(h), 2))
                time.sleep(1 / 60)
        except OSError:
            pass

    def read(self):
        def exact(n):
            b = b""
            while len(b) < n:
                part = self.s.recv(n - len(b))
                if not part:
                    raise OSError
                b += part
            return b
        try:
            while True:
                n, kind = struct.unpack(">IB", exact(5))
                data = exact(n - 1)
                if kind in (3, 4):
                    self.kinds.add(kind)
                    self.frames, self.jpeg = self.frames + 1, data
                    if kind == 4:
                        for f in self.decoder.decode(self.av.Packet(data)):
                            self.picture = f
                    self.send({"t": "ack"})
                    continue
                m = json.loads(data)
                if m["t"] == "state":
                    self.state = m
                elif m["t"] == "toast":
                    self.toasts.append(m["text"])
                elif m["t"] == "recDenied":
                    self.denied += 1
        except OSError:
            pass

    def close(self):
        self.open = False
        self.s.close()


def near(a, b, eps=0.02):
    assert all(abs(x - y) < eps for x, y in zip(a, b, strict=True)), f"{tuple(a)} != {tuple(b)}"


def fcurves(id_data):
    from bpy_extras import anim_utils
    anim = id_data.animation_data
    bag = anim_utils.action_get_channelbag_for_slot(anim.action, anim.action_slot)
    return {(c.data_path, c.array_index): c for c in bag.fcurves}


def start():
    if PKG not in bpy.context.preferences.addons:
        bpy.ops.preferences.addon_enable(module=PKG)
    prefs = bpy.context.preferences.addons[PKG].preferences
    prefs.port, prefs.code = PORT, "424242"
    mod = sys.modules[PKG + ".engine"]
    scene = bpy.context.scene
    cam = scene.camera
    settings = scene.blendercam
    settings.smooth = 0
    home = cam.matrix_world.copy()
    assert bpy.ops.blendercam.toggle() == {'FINISHED'}
    return scene, cam, settings, home, mod


def basics():
    scene, cam, settings, home, mod = start()
    phone = Phone(PORT, "424242")
    yield 1.5
    print("addresses", mod.engine.addresses)
    assert mod.engine.phone == "Fake" and phone.state["camera"] == "Camera", phone.state
    near(cam.location, home.translation)
    count, began = phone.frames, time.perf_counter()
    yield 3
    print("viewfinder fps %.1f, %d bytes" % ((phone.frames - count) / (time.perf_counter() - began), len(phone.jpeg)))
    assert phone.frames - count > 15 and phone.kinds == {4}, phone.kinds
    # Show the panel with the QR code to the outside checker
    area = next(a for a in bpy.context.screen.areas if a.type == 'VIEW_3D')
    phone.close()
    yield .4
    area.spaces.active.show_region_ui = True
    yield .3
    next(r for r in area.regions if r.type == 'UI').active_panel_category = "BlenderCam"
    yield .8
    bpy.ops.screen.screenshot(filepath=os.path.join(OUT, "panel.png"))
    phone = Phone(PORT, "424242", h264=False)  # a phone without H.264 gets JPEG
    yield 1
    assert phone.kinds == {3}, phone.kinds
    with open(os.path.join(OUT, "frame_jpeg.jpg"), "wb") as f:
        f.write(phone.jpeg)
    phone.close()
    yield .4
    phone = Phone(PORT, "424242")
    yield 1
    assert phone.kinds == {4} and phone.picture
    phone.send({"t": "home"})
    yield .3

    # Flying
    before, q0 = cam.location.copy(), cam.matrix_world.to_quaternion()
    phone.send({"t": "fly", "x": 0, "y": 1, "z": 0})
    yield 1
    phone.send({"t": "fly", "x": 0, "y": 0, "z": 0})
    yield .8
    flown = cam.location - before
    print("flown", flown.length)
    assert 1.6 < flown.length < 2.6
    ahead = q0 @ Vector((0, 0, -1))
    assert flown.normalized().dot(ahead) > .99
    now = cam.location.copy()
    yield .3
    near(cam.location, now, .001)
    phone.send({"t": "home"})
    yield .3

    before = cam.location.copy()
    phone.send({"t": "set", "scale": 2.0, "lens": 35.0})
    yield .3
    phone.speed = 1.0
    yield 1
    phone.speed = 0
    yield .3
    moved = (cam.location - before).length
    print("moved", moved, "phone", phone.pos[0])
    near([moved], [2 * phone.pos[0]], .1)
    near([cam.data.lens, phone.state["lens"]], [35, 35])

    assert phone.state["ortho"] is False
    cam.data.type = 'ORTHO'
    yield .4
    assert phone.state["ortho"] is True
    cam.data.type = 'PERSP'

    # Walking forward goes where the camera looks
    before = cam.location.copy()
    ahead = cam.matrix_world.to_quaternion() @ Vector((0, 0, -1))
    origin = phone.pos[2]
    for _ in range(20):
        phone.pos[2] -= .02
        yield .02
    yield .3
    step = cam.location - before
    print("forward", step.length, "phone", origin - phone.pos[2])
    near([step.dot(ahead)], [2 * .4], .02)
    near([step.length], [2 * .4], .02)

    phone.send({"t": "home"})
    yield .3
    near(cam.location, home.translation)
    phone.send({"t": "tapFocus", "x": .5, "y": .5})  # nothing or the cube, both must answer
    yield .3
    # aim at the cube exactly, then tap on it
    phone.send({"t": "hold", "on": True})
    yield .3
    cam.matrix_world = home
    bpy.data.objects["Cube"].scale = 1, 1, 1.6
    yield .6
    np.save(os.path.join(OUT, "frame_h264.npy"), phone.picture.reformat(
        format="rgb24", src_colorspace="ITU709").to_ndarray())  # taller cube, seen from above
    phone.send({"t": "tapFocus", "x": .5, "y": .5})
    yield .3
    print("focus", cam.data.dof.focus_distance, phone.toasts)
    assert cam.data.dof.use_dof and 8 < cam.data.dof.focus_distance < 12
    phone.pos[0] += 1
    yield .2
    near(cam.location, home.translation)  # held
    phone.send({"t": "hold", "on": False})
    yield .3
    near(cam.location, home.translation)  # and resumed in place

    # Take 1: Euler camera, lens change on the way
    phone.send({"t": "set", "scale": 1.0})
    phone.send({"t": "rec", "on": True})
    phone.speed = 1.0
    yield 1
    assert phone.state["rec"]
    phone.send({"t": "set", "lens": 80.0})
    yield 1
    phone.speed = 0
    phone.send({"t": "rec", "on": False})
    yield .5
    assert not phone.state["rec"] and phone.state["hold"], phone.state
    assert [t["active"] for t in phone.state["takes"]] == [True], phone.state["takes"]
    curves = fcurves(cam)
    n = len(curves["location", 0].keyframe_points)
    print("take", cam.animation_data.action.name, n, phone.toasts)
    assert 42 <= n <= 54
    assert len(curves) == 6
    xs = [Matrix.Translation([curves["location", i].evaluate(f) for i in range(3)]).translation
          for f in range(1, n + 1)]
    steps = [(b - a).length * 24 for a, b in zip(xs[2:-4], xs[3:-3])]
    print("speed min %.2f max %.2f" % (min(steps), max(steps)))
    lens = fcurves(cam.data)["lens", 0]
    near([lens.evaluate(1), lens.evaluate(n)], [35, 80])
    assert scene.frame_current == 1

    # Focus pull
    cam.data.dof.focus_distance = 1
    phone.send({"t": "pull", "to": 9, "seconds": .6})
    yield .3
    assert 1.5 < cam.data.dof.focus_distance < 6, cam.data.dof.focus_distance
    yield .6
    near([cam.data.dof.focus_distance], [9], .001)

    # Playback must win over the phone
    phone.send({"t": "play"})
    yield .8
    assert phone.state["playing"] and scene.frame_current > 3
    f = scene.frame_current
    near(cam.location, [curves["location", i].evaluate(f) for i in range(3)], .1)
    phone.send({"t": "play"})
    yield .4
    assert not phone.state["playing"]
    scene.frame_set(1)


def takes():
    scene, cam, settings, home, mod = start()
    phone = Phone(PORT, "424242")
    yield 1
    phone.send({"t": "set", "lens": 35.0})
    phone.send({"t": "rec", "on": True})
    phone.speed = 1.0
    yield .5
    phone.send({"t": "set", "lens": 80.0})
    yield .5
    phone.speed = 0
    phone.send({"t": "rec", "on": False})
    yield .5

    # Take with shake: smoothing afterwards, and back
    phone.send({"t": "hold", "on": False})
    phone.shake = .05
    phone.send({"t": "rec", "on": True, "id": "shaky"})
    yield 2
    phone.send({"t": "rec", "on": False})
    phone.shake = 0
    yield .5
    shaky = cam.animation_data.action

    def height():
        c = fcurves(cam)["location", 2]
        return np.ptp([c.evaluate(f) for f in range(12, len(c.keyframe_points) - 10)])
    rough = height()
    phone.send({"t": "takeSmooth", "id": "shaky", "value": .6})
    yield .4
    print("shake %.4f -> %.4f" % (rough, height()))
    assert rough > .05 and height() < rough / 5
    phone.send({"t": "takeSmooth", "id": "shaky", "value": 0})
    yield .4
    near([height()], [rough], 1e-5)
    other = next(t for t in phone.state["takes"] if t["id"] != "shaky")
    phone.send({"t": "takeUse", "id": other["id"]})
    yield .4
    assert cam.animation_data.action.name == other["name"]
    assert cam.data.animation_data.action.name == other["name"] + " Lens"
    near([cam.data.lens], [35])
    phone.send({"t": "takeDelete", "id": "shaky"})
    yield .4
    assert len(phone.state["takes"]) == 1 and cam.animation_data.action.name == other["name"]

    # A take with the phone's own video
    phone.send({"t": "hold", "on": False})
    yield .2
    base = cam.location.copy()
    phone.pos = [0, 0, 0]
    phone.send({"t": "reanchor"})
    yield .2
    phone.send({"t": "rec", "on": True, "id": "film", "clip": True})
    phone.speed = 1.0
    mark = time.perf_counter()
    yield 1.5
    phone.speed = 0
    phone.send({"t": "rec", "on": False})
    yield .5
    stamps = [p for p in phone.log if mark <= p[0] <= mark + 1.4]
    chosen = [min(stamps, key=lambda p: abs(p[0] - (mark + n / 24)))[0] for n in range(33)]
    path = os.path.join(OUT, "clip.mp4")
    with phone.av.open(path, "w") as out:
        stream = out.add_stream("libx264", rate=24)
        stream.width, stream.height, stream.pix_fmt = 320, 180, "yuv420p"
        for n in range(33):
            image = np.full((180, 320, 3), n * 7, np.uint8)
            out.mux(stream.encode(phone.av.VideoFrame.from_ndarray(image, format="rgb24")))
        out.mux(stream.encode(None))
    body = open(path, "rb").read()
    phone.send({"t": "clip", "id": "film", "size": len(body), "times": chosen, "fx": [.8] * 33})
    for i in range(0, len(body), 60000):
        phone.raw(5, body[i:i + 60000])
    yield .8
    clip = cam.data.background_images[0].clip
    print("clip", clip.filepath, clip.frame_start, clip.frame_duration, phone.toasts[-1])
    assert clip.frame_duration == 33 and phone.toasts[-1].startswith("Видео")
    near([cam.data.lens], [.8 * cam.data.sensor_width])
    c = fcurves(cam)
    origin = None
    for n in range(4, 32):  # every video frame has the exact pose of its moment
        f = clip.frame_start + n
        x = next(p[1] for p in phone.log if p[0] == chosen[n])
        got = np.array([c["location", i].evaluate(f) for i in range(3)])
        if origin is None:
            origin, x0 = got, x
        near([np.linalg.norm(got - origin)], [abs(x - x0)], 1e-3)
    phone.send({"t": "takeDelete", "id": "film"})
    yield .4
    assert not cam.data.background_images
    phone.send({"t": "takeUse", "id": other["id"]})
    yield .3

    # Recording along with sound (a silent file)
    sound = os.path.join(OUT, "silence.wav")
    with wave.open(sound, "wb") as w:
        w.setparams((1, 2, 48000, 0, "NONE", ""))
        w.writeframes(b"\0\0" * 48000 * 5)
    editor = scene.sequence_editor_create()
    strip = editor.strips.new_sound("s", sound, 1, 1)
    end = scene.frame_end
    phone.send({"t": "hold", "on": False})
    phone.send({"t": "rec", "on": True, "id": "sound"})
    yield 1
    assert phone.state["playing"] and phone.state["rec"]
    yield 1
    lags = list(mod.engine.take.lags)
    phone.send({"t": "rec", "on": False})
    yield .5
    n = len(fcurves(cam)["location", 0].keyframe_points)
    print("sound take", n, "keys, lag %.3f, spread %.3f s" % (np.median(lags), np.ptp(lags)))
    assert 38 <= n <= 52 and not mod.engine.playing() and scene.frame_end == end
    assert scene.sync_mode != 'AUDIO_SYNC' and scene.frame_current == 1
    editor.strips.remove(strip)

    # Baking speed, a minute long
    a = cam.animation_data.action
    big = np.zeros((3600, 10)); big[:, 0] = np.arange(3600) / 60; big[:, 4] = 1; big[:, 8] = 50
    a["blendercam_take"]["samples"] = big.ravel().tolist()
    began = time.perf_counter()
    a.blendercam_smooth = .5
    print("rebake of 60 s: %.0f ms" % ((time.perf_counter() - began) * 1e3))
    phone.send({"t": "takeUse", "id": other["id"]})
    yield .3


def edges():
    scene, cam, settings, home, mod = start()
    phone = Phone(PORT, "424242")
    yield 1
    phone.send({"t": "set", "lens": 35.0})
    phone.send({"t": "rec", "on": True})
    phone.speed = 1.0
    yield .5
    phone.send({"t": "set", "lens": 80.0})
    yield .5
    phone.speed = 0
    phone.send({"t": "rec", "on": False})
    yield .5

    # Take 2: quaternion camera with a moving parent
    rig = bpy.data.objects.new("Dolly", None)
    scene.collection.objects.link(rig)
    rig.keyframe_insert("location", frame=1)
    rig.location.x = 5
    rig.keyframe_insert("location", frame=30)
    cam.parent = rig
    cam.rotation_mode = 'QUATERNION'
    phone.send({"t": "hold", "on": False})
    yield .3
    world = cam.matrix_world.translation.copy()
    first = cam.animation_data.action
    phone.send({"t": "rec", "on": True})
    for _ in range(20):
        phone.yaw += .3
        yield .05
    phone.send({"t": "rec", "on": False})
    yield .5
    assert cam.animation_data.action != first and first.use_fake_user
    for f in (1, 10, 20):  # the world position stays put although the parent moves
        scene.frame_set(f)
        near(cam.matrix_world.translation, world, .03)
    q = [fcurves(cam)["rotation_quaternion", i] for i in range(4)]
    for f in range(1, 20):
        assert sum(c.evaluate(f) * c.evaluate(f + 1) for c in q) > 0

    # Losing the phone during a take saves it
    phone.send({"t": "hold", "on": False})
    phone.send({"t": "rec", "on": True})
    yield .7
    actions = len(bpy.data.actions)
    phone.close()
    yield .6
    assert mod.engine.phone is None and mod.engine.take is None
    assert len(bpy.data.actions) == actions + 1

    # Survives opening another file and a camera-less scene
    phone = Phone(PORT, "424242")
    yield .5
    bpy.ops.wm.read_homefile(use_factory_startup=True, use_empty=True)
    yield .5
    assert phone.state["camera"] is None, phone.state
    phone.send({"t": "rec", "on": True})
    yield .3
    assert phone.toasts and phone.denied == 1 and not mod.engine.error, mod.engine.error
    path = mod.engine.encoder.path
    bpy.ops.preferences.addon_disable(module=PKG)
    assert mod.engine is None and not os.path.exists(path)
    phone.close()


def torch():
    """The flashlight: on the camera, follows the hand, is part of a take."""
    scene, cam, settings, home, mod = start()
    phone = Phone(PORT, "424242")
    yield 1
    lamp = lambda: next((o for o in cam.children if o.type == 'LIGHT'), None)
    assert lamp() is None and phone.state["torch"] is False
    phone.send({"t": "set", "torch": True, "torchPower": 100})
    yield .4
    light = lamp()
    near([light.data.energy, phone.state["torchPower"]], [100, 100])
    assert phone.state["torch"] is True
    beam = lambda: light.matrix_world.to_quaternion() @ Vector((0, 0, -1))
    look = lambda: cam.matrix_world.to_quaternion() @ Vector((0, 0, -1))
    bpy.context.view_layer.update()
    near(beam(), look(), .001)
    assert (light.matrix_world.translation - cam.matrix_world.translation).length < .05

    # The camera is smoothed, the beam stays with the hand
    settings.smooth = 1
    ahead = 0
    for i in range(20):
        phone.yaw += .02
        yield .02
        bpy.context.view_layer.update()
        ahead = max(ahead, math.degrees(beam().angle(look())))
    print("beam leads by %.1f degrees" % ahead)
    assert 1 < ahead < 9
    yield 3
    bpy.context.view_layer.update()
    assert math.degrees(beam().angle(look())) < .3
    settings.smooth = .5

    # The phone can show the lit scene while the window stays in solid mode
    space = next(a for a in bpy.context.window_manager.windows[0].screen.areas if a.type == 'VIEW_3D').spaces.active
    look, samples, seen = space.shading.type, scene.eevee.taa_samples, phone.frames
    settings.stream_shading = 'RENDERED'
    yield 5  # shaders compile
    seen = phone.frames
    yield 2
    print("rendered frames", phone.frames - seen)
    assert phone.frames - seen > 5 and not mod.engine.error, mod.engine.error
    assert (space.shading.type, scene.eevee.taa_samples) == (look, samples)
    settings.stream_shading = 'VIEW'

    # Switched on in the middle of a take
    phone.send({"t": "set", "torch": False})
    yield .3
    assert light.data.energy == 0
    phone.send({"t": "rec", "on": True, "id": "lit"})
    yield 1
    phone.send({"t": "set", "torch": True, "torchPower": 50})
    yield .5
    phone.yaw += .3
    yield .5
    phone.send({"t": "rec", "on": False})
    yield .5
    energy = fcurves(light.data)["energy", 0]
    n = len(energy.keyframe_points)
    print("torch keys", n)
    near([energy.evaluate(f) for f in (1, 15, 36, n)], [0, 0, 50, 50])
    scene.frame_set(3)
    yield .3
    assert light.data.energy == 0 and phone.state["hold"]
    scene.frame_set(n)
    yield .3
    near([light.data.energy], [50])
    turn = lambda: max(abs(fcurves(light)["rotation_quaternion", 2].evaluate(f)) for f in range(1, n + 1))
    swayed = turn()
    cam.animation_data.action.blendercam_smooth = 0
    print("sway %.4f, without smoothing %.4f" % (swayed, turn()))
    assert swayed > .01 and turn() < 1e-4

    # Live again: the switch works although the take is still on the camera
    phone.send({"t": "hold", "on": False})
    phone.send({"t": "set", "torch": False})
    yield .4
    assert light.data.energy == 0
    phone.send({"t": "set", "torch": True})
    yield .4
    near([light.data.energy], [50])

    # A dark take has no flashlight keys; deleting takes leaves nothing behind
    phone.send({"t": "set", "torch": False})
    phone.send({"t": "rec", "on": True, "id": "dark"})
    yield .8
    phone.send({"t": "rec", "on": False})
    yield .5
    assert not (light.data.animation_data and light.data.animation_data.action) and light.data.energy == 0
    phone.send({"t": "takeUse", "id": "lit"})
    yield .4
    assert light.data.animation_data.action
    for take in ("lit", "dark"):
        phone.send({"t": "takeDelete", "id": take})
        yield .3
    assert not bpy.data.actions, list(bpy.data.actions)
    phone.close()


steps = globals()[PART]()


def advance():
    try:
        return next(steps)
    except StopIteration:
        print("LIVE TEST OK", PART)
    except BaseException:
        traceback.print_exc()
        print("LIVE TEST FAILED", PART)
    sys.stdout.flush()
    bpy.ops.wm.quit_blender()


bpy.app.timers.register(advance, first_interval=1, persistent=True)

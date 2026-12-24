"""End-to-end check inside a real Blender window, with a scripted phone.

blender --factory-startup --python tests/blender_live.py -- OUTPUT_DIR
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

import bpy
from mathutils import Matrix

OUT = sys.argv[sys.argv.index("--") + 1]
PKG = "bl_ext.user_default.blendercam"


class Phone:
    def __init__(self, port, code):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=10)
        self.lock = threading.Lock()
        self.state, self.toasts, self.frames, self.jpeg = {}, [], 0, b""
        self.pos, self.yaw, self.speed, self.open = [0, 0, 0], 0.0, 0.0, True
        self.send({"t": "hello", "v": 1, "code": code, "name": "Fake"})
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
                self.raw(2, struct.pack("<d7fB", time.perf_counter(), *self.pos,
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
                if kind == 3:
                    self.frames, self.jpeg = self.frames + 1, data
                    self.send({"t": "ack"})
                    continue
                m = json.loads(data)
                if m["t"] == "state":
                    self.state = m
                elif m["t"] == "toast":
                    self.toasts.append(m["text"])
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


def scenario():
    if PKG not in bpy.context.preferences.addons:
        bpy.ops.preferences.addon_enable(module=PKG)
    prefs = bpy.context.preferences.addons[PKG].preferences
    prefs.port, prefs.code = 18765, "424242"
    mod = sys.modules[PKG + ".engine"]
    scene = bpy.context.scene
    cam = scene.camera
    settings = scene.blendercam
    settings.smooth = 0
    home = cam.matrix_world.copy()
    assert bpy.ops.blendercam.toggle() == {'FINISHED'}
    phone = Phone(18765, "424242")
    yield 1.5
    print("addresses", mod.engine.addresses)
    assert mod.engine.phone == "Fake" and phone.state["camera"] == "Camera", phone.state
    near(cam.location, home.translation)
    count, began = phone.frames, time.perf_counter()
    yield 3
    print("viewfinder fps %.1f, %d bytes" % ((phone.frames - count) / (time.perf_counter() - began), len(phone.jpeg)))
    assert phone.frames - count > 15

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
    with open(os.path.join(OUT, "frame.jpg"), "wb") as f:  # taller cube, seen from above
        f.write(phone.jpeg)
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
    phone = Phone(18765, "424242")
    yield .5
    bpy.ops.wm.read_homefile(use_factory_startup=True, use_empty=True)
    yield .5
    assert phone.state["camera"] is None, phone.state
    phone.send({"t": "rec", "on": True})
    yield .3
    assert phone.toasts and not mod.engine.error, mod.engine.error
    path = mod.engine.encoder.path
    bpy.ops.preferences.addon_disable(module=PKG)
    assert mod.engine is None and not os.path.exists(path)
    phone.close()


steps = scenario()


def advance():
    try:
        return next(steps)
    except StopIteration:
        print("LIVE TEST OK")
    except BaseException:
        traceback.print_exc()
        print("LIVE TEST FAILED")
    sys.stdout.flush()
    bpy.ops.wm.quit_blender()


bpy.app.timers.register(advance, first_interval=1, persistent=True)

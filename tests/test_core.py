import importlib.util
import json
import math
import os
import pathlib
import socket
import sys
import tempfile
import time
import unittest

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parent.parent


def load(name):  # the package itself imports bpy
    spec = importlib.util.spec_from_file_location(name, ROOT / "addon/blendercam" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


rig, net, motion = load("rig"), load("net"), load("motion")
IDENT = (1.0, 0.0, 0.0, 0.0)


def about(axis, deg):
    h = math.radians(deg) / 2
    return (math.cos(h), *(math.sin(h) * a for a in axis))


def rotate(q, v):
    w, x, y, z = q
    return rig.qmul(rig.qmul(q, (0, *v)), (w, -x, -y, -z))[1:]


class RigTest(unittest.TestCase):
    def near(self, a, b, places=5):
        for x, y in zip(a, b, strict=True):
            self.assertAlmostEqual(x, y, places)

    def make(self, base=None):
        r = rig.Rig()
        r.smooth = 0
        r.anchor((0, 0, 0), base or rig.compose(0, math.pi / 2, 0))
        return r

    def test_axes(self):
        r = self.make()  # camera at the horizon looking along +Y
        _, q = r.feed(0, (5, 5, 5), IDENT)
        self.near(rotate(q, (0, 0, -1)), (0, 1, 0))
        self.near(rotate(q, (0, 1, 0)), (0, 0, 1))
        self.near(r.feed(.1, (5, 5, 4), IDENT)[0], (0, 1, 0))  # forward
        self.near(r.feed(.2, (6, 5, 4), IDENT)[0], (1, 1, 0))  # right
        self.near(r.feed(.3, (6, 6, 4), IDENT)[0], (1, 1, 1))  # up

    def test_heading_is_taken_from_the_camera(self):
        r = self.make(rig.compose(math.radians(90), math.pi / 2, 0))  # looking along -X
        phone = about((0, 1, 0), 37)
        _, q = r.feed(0, (0, 0, 0), phone)
        self.near(rotate(q, (0, 0, -1)), (-1, 0, 0))
        self.near(r.feed(.1, rotate(phone, (0, 0, -2)), phone)[0], (-2, 0, 0))

    def test_forward_follows_the_view(self):
        for turn in (0, 50, 170, -100):
            for tilt in (-40, 0, 30):
                for heading in (0, 90, -135):
                    phone = rig.qmul(about((0, 1, 0), turn), about((1, 0, 0), tilt))
                    r = self.make(rig.compose(math.radians(heading), math.pi / 2, 0))
                    r.scale = 4
                    r.feed(0, (0, 0, 0), phone)
                    loc, q = r.feed(.1, rotate(phone, (0, 0, -.5)), phone)
                    self.near(loc, rotate(q, (0, 0, -2)))

    def test_phone_turns(self):
        r = self.make()
        r.feed(0, (0, 0, 0), IDENT)
        _, q = r.feed(.1, (0, 0, 0), about((0, 1, 0), 90))  # to the left
        self.near(rotate(q, (0, 0, -1)), (-1, 0, 0))
        _, q = r.feed(.2, (0, 0, 0), about((1, 0, 0), 30))  # up
        self.near(rotate(q, (0, 0, -1)), (0, math.cos(math.pi / 6), .5))

    def test_decompose_roundtrip(self):
        for pan in (-170, -20, 0, 95):
            for tilt in (0, 1, 60, 90, 179, 180):
                for roll in (-100, 0, 45):
                    q = rig.compose(*map(math.radians, (pan, tilt, roll)))
                    back = rig.compose(*rig.decompose(q))
                    self.assertAlmostEqual(abs(sum(a * b for a, b in zip(q, back))), 1, 6)

    def test_scale_change_does_not_jump(self):
        r = self.make()
        r.feed(0, (0, 0, 0), IDENT)
        self.near(r.feed(.1, (1, 0, 0), IDENT)[0], (1, 0, 0))
        r.scale = 10
        self.near(r.feed(.2, (1, 0, 0), IDENT)[0], (1, 0, 0))
        self.near(r.feed(.3, (2, 0, 0), IDENT)[0], (11, 0, 0))

    def test_locks(self):
        r = self.make()
        r.lock_pos = [True, False, False]
        r.feed(0, (0, 0, 0), IDENT)
        self.near(r.feed(.1, (1, 1, 0), IDENT)[0], (0, 0, 1))
        r.level = True
        _, q = r.feed(.2, (1, 1, 0), about((0, 0, 1), 25))
        self.near(rotate(q, (0, 1, 0)), (0, 0, 1))
        r.lock_pan = r.lock_tilt = True
        r.feed(.3, (1, 1, 0), IDENT)
        _, q = r.feed(.4, (1, 1, 0), rig.qmul(about((0, 1, 0), 50), about((1, 0, 0), 20)))
        self.near(rotate(q, (0, 0, -1)), (0, 1, 0))
        r.lock_pan = r.lock_tilt = False  # heading carries on from the held one
        _, q = r.feed(.5, (1, 1, 0), about((0, 1, 0), 50))
        _, q = r.feed(.6, (1, 1, 0), about((0, 1, 0), 50))
        self.near(rotate(q, (0, 0, -1)), (0, 1, 0))

    def test_gap_does_not_jump(self):
        r = self.make()
        r.feed(0, (0, 0, 0), IDENT)
        self.near(r.feed(5, (3, 3, 3), IDENT)[0], (0, 0, 0))

    def test_smoothing_converges(self):
        r = self.make()
        r.smooth = .5
        r.feed(0, (0, 0, 0), IDENT)
        first = r.feed(1 / 60, (1, 0, 0), IDENT)[0][0]
        self.assertTrue(0 < first < .5)
        for i in range(2, 120):
            loc, _ = r.feed(i / 60, (1, 0, 0), IDENT)
        self.near(loc, (1, 0, 0), 4)

    def test_flying_follows_the_look(self):
        r = self.make(rig.compose(math.radians(90), math.pi / 2, 0))  # looking along -X
        r.feed(0, (0, 0, 0), IDENT)
        r.velocity = (0, 2, 0)
        for i in range(1, 181):
            loc, _ = r.feed(i / 60, (0, 0, 0), IDENT)
        self.near(loc, (-2 * (3 - .12), 0, 0), 1)  # eased in
        r.velocity = (0, 0, 0)
        for i in range(181, 300):
            loc, _ = r.feed(i / 60, (0, 0, 0), IDENT)
        still = r.feed(5.05, (0, 0, 0), IDENT)[0]
        self.near(loc, still, 3)


class MotionTest(unittest.TestCase):
    def take(self, noise=0.0):
        rng = np.random.default_rng(1)
        rows = []
        for i in range(301):
            t = i / 60
            q = np.array(about((0, 0, 1), 60 * t)) * (-1 if i % 7 == 0 else 1)  # sign flips
            p = np.array([math.sin(t), t, 0]) + rng.normal(0, noise, 3)
            rows.append([t, *p, *q, 50.0, 3.0])
        return np.array(rows)

    def test_resample(self):
        times = motion.frame_times(self.take(), 24)
        self.assertEqual(len(times), 121)
        rows = motion.resample(self.take(), times)
        np.testing.assert_allclose(rows[:, 1], times, atol=1e-9)
        for t, row in zip(times, rows):
            want = about((0, 0, 1), 60 * t)
            self.assertAlmostEqual(abs(float(np.dot(row[3:7], want))), 1, 6)

    def test_smooth_removes_shake_without_lag(self):
        times = motion.frame_times(self.take(), 24)
        clean = motion.resample(self.take(), times)
        shaky = motion.resample(self.take(.02), times)
        smooth = motion.smooth(shaky, 24, .35)
        middle = slice(15, -15)
        before = np.abs(shaky[middle, :3] - clean[middle, :3]).mean()
        after = np.abs(smooth[middle, :3] - clean[middle, :3]).mean()
        self.assertLess(after, before / 2)
        np.testing.assert_allclose(np.linalg.norm(smooth[:, 3:7], axis=1), 1)
        np.testing.assert_array_equal(motion.smooth(shaky, 24, 0), shaky)
        self.assertEqual(motion.smooth(shaky, 24, 1).shape, shaky.shape)  # kernel longer than the take


class NetTest(unittest.TestCase):
    def setUp(self):
        self.server = net.Server(0, "123456", "127.0.0.1")
        self.addCleanup(self.server.stop)

    def connect(self, code="123456", version=net.VERSION):
        s = socket.create_connection(("127.0.0.1", self.server.port), timeout=5)
        self.addCleanup(s.close)
        hello = {"t": "hello", "v": version, "code": code, "name": "Test"}
        s.sendall(net.pack(net.JSON, json.dumps(hello).encode()))
        return s, json.loads(net.read_message(s)[1])

    def event(self):
        end = time.monotonic() + 5
        while time.monotonic() < end:
            if self.server.inbox:
                return self.server.inbox.popleft()
            time.sleep(.005)
        self.fail("no event")

    def test_wrong_code_and_version(self):
        self.assertEqual(self.connect("000000")[1], {"t": "denied", "reason": "code"})
        self.assertEqual(self.connect(version=99)[1], {"t": "denied", "reason": "version"})
        self.assertFalse(self.server.connected)
        self.assertFalse(self.server.inbox)

    def test_session(self):
        s, reply = self.connect()
        self.assertEqual(reply["t"], "welcome")
        self.assertEqual(self.event(), ("connected", "Test"))
        pose = net.POSE_FMT.pack(1.5, 1, 2, 3, 0, 0, 0, 1, 2)
        s.sendall(net.pack(net.POSE, pose))
        self.assertEqual(self.event(), ("pose", (1.5, (1, 2, 3), (1, 0, 0, 0), 2)))
        bad = net.POSE_FMT.pack(1.5, math.nan, 2, 3, 0, 0, 0, 1, 2)
        s.sendall(net.pack(net.POSE, bad) + net.pack(net.JSON, b'{"t":"rec"}'))
        self.assertEqual(self.event(), ("json", {"t": "rec"}))
        s.close()
        self.assertEqual(self.event()[0], "disconnected")

    def test_backpressure(self):
        s, _ = self.connect()
        self.event()
        for i in range(net.MAX_IN_FLIGHT):
            self.assertTrue(self.server.wants_frame())
            self.server.send_frame(net.JPEG, b"jpeg%d" % i)
            self.assertEqual(net.read_message(s), (net.JPEG, b"jpeg%d" % i))
        self.assertFalse(self.server.wants_frame())
        s.sendall(net.pack(net.JSON, b'{"t":"ack"}'))
        time.sleep(.2)
        self.assertTrue(self.server.wants_frame())

    def test_newer_phone_replaces_older(self):
        first, _ = self.connect()
        self.connect()
        with self.assertRaises(ConnectionError):
            net.read_message(first)
        self.assertTrue(self.server.connected)

    def test_clip(self):
        with tempfile.TemporaryDirectory() as folder:
            self.server.clip_dir = os.path.join(folder, "clips")
            s, _ = self.connect()
            self.event()
            body = os.urandom(300_000)
            s.sendall(net.pack(net.JSON, json.dumps({"t": "clip", "id": "a", "size": len(body)}).encode()))
            for i in range(0, len(body), 65536):
                s.sendall(net.pack(net.CLIP, body[i:i + 65536]))
            kind, (meta, path) = self.event()
            self.assertEqual((kind, meta["id"]), ("clip", "a"))
            self.assertEqual(pathlib.Path(path).read_bytes(), body)
            os.remove(path)
            # A transfer cut short leaves nothing behind.
            s.sendall(net.pack(net.JSON, b'{"t": "clip", "id": "b", "size": 100}') + net.pack(net.CLIP, b"x"))
            time.sleep(.2)
            self.assertEqual(len(os.listdir(self.server.clip_dir)), 1)
            s.close()
            self.assertEqual(self.event()[0], "disconnected")
            self.assertEqual(os.listdir(self.server.clip_dir), [])

    def test_garbage(self):
        s = socket.create_connection(("127.0.0.1", self.server.port), timeout=5)
        self.addCleanup(s.close)
        s.sendall(b"GET / HTTP/1.1\r\n\r\n")
        try:
            self.assertEqual(s.recv(10), b"")
        except ConnectionError:
            pass
        self.assertEqual(self.connect()[1]["t"], "welcome")


if __name__ == "__main__":
    unittest.main()

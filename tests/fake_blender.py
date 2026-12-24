"""Plays Blender for the app in the iOS simulator: real server, canned picture.

python tests/fake_blender.py SECONDS    exits 0 if the app behaved
"""
import pathlib
import sys
import time

from test_core import net

frame = (pathlib.Path(__file__).parent / "frame.jpg").read_bytes()
server = net.Server(8765, "123456", "127.0.0.1")
state = {"t": "state", "camera": "Camera", "rec": True, "hold": False, "playing": False, "frame": 1,
         "fps": 24, "video": True, "scale": 1.0, "smooth": 0.3, "lockX": False, "lockY": False,
         "lockZ": True, "lockPan": False, "lockTilt": False, "level": True, "lens": 35.0,
         "dof": True, "focus": 4.2, "focusObject": None}
poses, frames, last = 0, 0, None
end = time.monotonic() + float(sys.argv[1])
while time.monotonic() < end:
    while server.inbox:
        kind, data = server.inbox.popleft()
        if kind == "pose":
            if last is not None:
                assert data[0] > last[0], "time runs backwards"
            assert abs(sum(c * c for c in data[2]) - 1) < 1e-3, "quaternion is not unit"
            assert abs(sum(c * c for c in data[1]) - 0.09) < 1e-3, "position is not on the circle"
            assert data[3] == 2
            poses, last = poses + 1, data
        else:
            print(kind, data, flush=True)
    if server.wants_frame():
        server.send_frame(frame)
        frames += 1
        state["frame"] += 1
        server.send_json(state)
    time.sleep(1 / 30)
print("poses", poses, "frames", frames)
sys.exit(0 if poses > 300 and frames > 100 else 1)

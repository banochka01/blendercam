"""Plays Blender for the app in the iOS simulator: real server and encoder, canned picture.

python tests/fake_blender.py STOP_FILE    runs until the file appears, exits 0 if the app behaved
"""
import os
import pathlib
import sys
import tempfile
import time

import av
import cv2
import numpy as np

from test_core import load, net

video = load("video")
picture = cv2.cvtColor(cv2.imread(str(pathlib.Path(__file__).parent / "frame.jpg")), cv2.COLOR_BGR2RGBA)
server = net.Server(8765, "123456", "127.0.0.1")
server.clip_dir = tempfile.mkdtemp()
encoder = None
state = {"t": "state", "camera": "Camera", "rec": False, "hold": False, "playing": False, "frame": 1,
         "fps": 24, "video": True, "scale": 1.0, "smooth": 0.3, "lockX": False, "lockY": False,
         "lockZ": True, "lockPan": False, "lockTilt": False, "level": True, "lens": 35.0,
         "ortho": False, "dof": True, "focus": 4.2, "focusObject": None, "flySpeed": 2.0, "torch": True, "torchPower": 200.0,
         "takes": [{"id": "a", "name": "BlenderCam 001", "seconds": 12.4, "clip": False, "active": False, "smooth": .3},
                   {"id": "b", "name": "BlenderCam 002", "seconds": 7.1, "clip": True, "active": True, "smooth": .45}]}


def check_clip(meta, path):
    times = meta["times"]
    with av.open(path) as f:
        luma = [frame.to_ndarray(format="gray").mean() for frame in f.decode(video=0)]
        rate = f.streams.video[0].average_rate
    assert len(luma) == len(times) == len(meta["fx"]), (len(luma), len(times))
    assert abs(rate - 24) < .1 and 60 < len(times) < 160, (rate, len(times))
    assert abs(np.diff(times).mean() - 1 / 24) < 1e-3 and meta["fx"][0] == .8
    # The app paints each frame with its own capture time: the note must match the picture.
    phase = np.array(times) % 2
    keep = (phase > .1) & (phase < 1.9)
    slope, offset = np.polyfit(phase[keep], np.array(luma)[keep], 1)
    error = np.abs(np.array(luma)[keep] - (slope * phase[keep] + offset)).max() / slope
    assert error < 1 / 50, f"frames are off by {error:.3f} s"
    print("clip ok:", len(times), "frames, worst time error %.4f s" % error, flush=True)
    os.remove(path)


poses, frames, clips, takes, visits, last = 0, 0, 0, 0, 0, None
end = time.monotonic() + 600
while time.monotonic() < end and not os.path.exists(sys.argv[1]):
    while server.inbox:
        kind, data = server.inbox.popleft()
        if kind == "pose":
            if last is not None:
                assert data[0] > last[0], "time runs backwards"
            assert abs(sum(c * c for c in data[2]) - 1) < 1e-3, "quaternion is not unit"
            assert abs(sum(c * c for c in data[1]) - 0.09) < 1e-3, "position is not on the circle"
            assert data[3] == 2
            poses, last = poses + 1, data
        elif kind == "clip":
            check_clip(*data)
            server.send_json({"t": "clipDone", "id": data[0]["id"]})
            clips += 1
        elif kind == "connected":
            print(kind, data, flush=True)
            visits += 1
            encoder = video.H264Encoder(960, 540, 30, 75)
        elif kind == "json":
            print(data, flush=True)
            if data["t"] == "rec":
                state["rec"] = data["on"]
                takes += data["on"]
            elif data["t"] == "key":
                encoder.key = True
        else:
            print(kind, flush=True)
    if server.wants_frame():
        assert server.h264
        server.send_frame(net.H264, encoder.encode(picture))
        frames += 1
        state["frame"] += 1
        server.send_json(state)
    time.sleep(1 / 30)
print("poses", poses, "frames", frames, "takes", takes, "clips", clips, "visits", visits)
sys.exit(0 if poses > 300 and frames > 100 and takes == clips == 1 and visits == 4 else 1)

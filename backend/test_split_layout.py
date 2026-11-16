"""Split layout: the whole screen on top, the speaker's face-cam below.

A synthetic screen recording (no faces, no network): a still blue "slide" with a red bar,
and a corner box of green noise standing in for the face-cam (it changes every frame, like
a camera). Checks that the moving corner box is found, that a face-cam is told apart from a
normal camera shot, that the bottom picture stays inside the face-cam box at the right
shape, that an export with the layout really stacks the screen over the face-cam (one cut
and two cuts), that captions placed in the middle move to the seam, and that a clip without
the layout renders exactly as before. Real ffmpeg renders; skipped when ffmpeg is missing.
"""
from __future__ import annotations
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.TemporaryDirectory()
os.environ["CVIDEO_DATA_DIR"] = _TMP.name            # must precede the settings import
sys.path.insert(0, str(Path(__file__).parent))

import cv2                                            # noqa: E402
from app.pipeline import captions, reframe, render    # noqa: E402

failed = []
def check(name, ok):
    print(("  ok   " if ok else "  FAIL ") + name)
    if not ok: failed.append(name)


W, H = 960, 540
CAM = (740, 12, 208, 176)                             # the face-cam box: x, y, w, h (pixels)


def make_screen_recording(folder: Path) -> Path:
    """A still slide with a live noise box in its top-right corner, 4 s, with sound."""
    src = folder / "screen.mp4"
    x, y, w, h = CAM
    subprocess.run(["ffmpeg", "-y", "-v", "error",
                    "-f", "lavfi", "-i", f"color=c=0x2040c0:s={W}x{H}:d=4:r=24",
                    "-f", "lavfi", "-i", f"color=c=0x30b040:s={w}x{h}:d=4:r=24",
                    "-f", "lavfi", "-i", "sine=frequency=330:duration=4",
                    "-filter_complex",
                    f"[0]drawbox=x=60:y=300:w=500:h=60:color=red:t=fill[slide];"
                    f"[1]noise=alls=70:allf=t[cam];[slide][cam]overlay={x}:{y}[v]",
                    "-map", "[v]", "-map", "2:a", "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(src)], check=True)
    return src


def frame_at(video: Path, t: float):
    cap = cv2.VideoCapture(str(video))
    cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
    ok, frame = cap.read()
    cap.release()
    return frame if ok else None


def test_geometry():
    check("1920x1080 screen takes 608 of 1920 rows, the face the other 1312",
          reframe.split_rows(1920, 1080, 1920) == (608, 1312))
    check("a 1440p export keeps the same share (810 of 2560)", reframe.split_rows(1920, 1080, 2560) == (810, 1750))
    check("a square source never takes more than half", reframe.split_top_share(1080, 1080) == 0.5)
    check("the bottom picture is 1080:1312", abs(reframe.split_cam_aspect(1920, 1080) - 1080 / 1312) < 1e-9)
    check("only a well-formed split layout counts",
          reframe.split_cam({"id": "split", "cam": [0.8, 0.0, 0.15, 0.3]}) == [0.8, 0.0, 0.15, 0.3]
          and reframe.split_cam({"id": "fill", "cam": [0.8, 0.0, 0.15, 0.3]}) is None
          and reframe.split_cam({"id": "split", "cam": "junk"}) is None
          and reframe.split_cam(None) is None)
    f = reframe.split_filter(1920, 1080, [0.8354, 0.0167, 0.1363, 0.2944], 1080, 1920)
    check("the graph stacks the scaled screen over the enlarged face-cam crop",
          f == "split=2[lt][lb];[lt]scale=1080:608:flags=lanczos[lt2];"
               "[lb]crop=260:316:1604:18,scale=1080:1312:flags=lanczos[lb2];[lt2][lb2]vstack")


def test_face_cam_found(src: Path):
    pairs = reframe._split_pairs(src, 0.0, 4.0)
    x, y, w, h = CAM
    face_at = ((x + w / 2) / W, (y + h / 2) / H)
    box = reframe._live_box(pairs, face_at)
    want = (x / W, y / H, w / W, h / H)
    check(f"the moving corner box is found (got {box and tuple(round(v, 3) for v in box)})",
          box is not None and all(abs(a - b) < 0.03 for a, b in zip(box, want)))
    face = ((x + 70) / W, (y + 40) / H, 60 / W, 70 / H)          # a small face inside it
    check("a small face in a small corner box is a face-cam", reframe._is_face_cam(face, box))
    check("a big face is a camera shot, not a face-cam",
          not reframe._is_face_cam((0.3, 0.2, 0.3, 0.5), (0.1, 0.0, 0.8, 1.0)))
    check("a small moving box in the middle is not a face-cam",
          not reframe._is_face_cam((0.47, 0.45, 0.06, 0.1), (0.4, 0.4, 0.2, 0.2)))
    cam = reframe._cam_region(face, box, W, H)
    bx, by, bw, bh = box
    inside = cam[0] >= bx - 1e-3 and cam[1] >= by - 1e-3 and cam[0] + cam[2] <= bx + bw + 1e-3 \
        and cam[1] + cam[3] <= by + bh + 1e-3
    shape = (cam[2] * W) / (cam[3] * H)
    check(f"the bottom picture stays inside the face-cam box (got {cam})", inside)
    check(f"...at the bottom picture's shape (got {shape:.3f})", abs(shape - reframe.split_cam_aspect(W, H)) < 0.02)

    real_boxes = reframe._face_boxes
    try:
        reframe._face_boxes = lambda frames: [face] * len(frames)
        layout = reframe.detect_split(src, 0.0, 4.0)
        reframe._face_boxes = lambda frames: [(0.3, 0.2, 0.3, 0.5)] * len(frames)
        big = reframe.detect_split(src, 0.0, 4.0)
        forced = reframe.detect_split(src, 0.0, 4.0, force=True)
    finally:
        reframe._face_boxes = real_boxes
    check("a screen recording with a face-cam gets the split layout on its own",
          bool(layout) and layout["id"] == "split" and reframe.split_cam(layout) is not None)
    check("a normal camera shot doesn't, unless asked for", big is None and forced and forced["id"] == "split")
    check("no face at all: no split layout, and no error", reframe.detect_split(src, 0.0, 4.0, force=True) is None)
    check("an unreadable file: no split layout, and no error",
          reframe.detect_split(src.with_name("missing.mp4"), 0.0, 4.0) is None)


def test_export(folder: Path, src: Path):
    x, y, w, h = CAM
    layout = {"id": "split", "cam": [x / W, y / H, w / W, h / H]}     # the whole face-cam box
    out_w, out_h = 540, 960
    top, bottom = reframe.split_rows(W, H, out_h)
    ass = folder / "c.ass"
    words = [{"start": 0.5, "end": 1.0, "word": "hello"}, {"start": 1.0, "end": 1.5, "word": "world"}]
    captions.write_ass(words, 0.0, 4.0, "clean", ass)                   # bottom-placed: off the picture checks
    out = folder / "split.mp4"
    render.render_clip(src, out, 0.0, 4.0, "9:16", ass, 0.5, out_w=out_w, out_h=out_h, layout=layout,
                       zoom=[{"t": 1.0, "duration": 1.0, "scale": 1.3}])
    frame = frame_at(out, 2.0)
    check("the export is the 9:16 size", frame is not None and frame.shape[:2] == (out_h, out_w))
    if frame is None:
        return
    slide = frame[20:top - 20].reshape(-1, 3).mean(axis=0)            # BGR
    face = frame[top + 20:out_h - 20].reshape(-1, 3).mean(axis=0)
    check(f"the screen is on top (blue slide, got {slide.round()})", slide[0] > 120 and slide[0] > slide[1] + 40)
    check(f"the face-cam fills the bottom (green, got {face.round()})", face[1] > face[0] + 40 and face[1] > face[2] + 40)
    bar = frame[int(300 / H * top) + 2:int(360 / H * top) - 2, int(60 / W * out_w) + 4:int(560 / W * out_w) - 4]
    check("the whole slide is there, scaled to the width (its red bar where it belongs)",
          bar.size and bar.reshape(-1, 3).mean(axis=0)[2] > 150)
    dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                str(out)], capture_output=True, text=True).stdout.strip() or 0)
    check(f"the export is as long as the clip ({dur:.2f}s)", abs(dur - 4.0) < 0.15)
    check("the punch-in zoom is left out, so nothing magnifies the seam",
          render._picture(src, "9:16", 0.5, out_w, out_h, None, [(0.0, 4.0)], layout,
                          [{"t": 1.0, "duration": 1.0, "scale": 1.3}])[1] == "")

    cut = folder / "split_cuts.mp4"
    segs = render.kept_segments(0.0, 4.0, [[1.0, 2.0]])
    render.render_clip_segments(src, cut, segs, "9:16", ass, 0.5, out_w=out_w, out_h=out_h, layout=layout)
    f2 = frame_at(cut, 2.0)
    check("an export with a cut stacks the same way",
          f2 is not None and f2.shape[:2] == (out_h, out_w)
          and f2[top + 20:out_h - 20].reshape(-1, 3).mean(axis=0)[1] > 120)


def test_captions_on_the_seam():
    words = [{"start": 0.5, "end": 1.0, "word": "hello"}, {"start": 1.0, "end": 1.5, "word": "world"}]
    seam = reframe.split_top_share(1920, 1080)
    mid = captions.build_ass(words, 0.0, 2.0, "cinematic", mid_y=seam)
    check("a middle caption is centred on the seam", "\\pos(540,608)" in mid)
    check("without the layout the captions are byte-identical",
          captions.build_ass(words, 0.0, 2.0, "cinematic") == captions.build_ass(words, 0.0, 2.0, "cinematic", mid_y=None))
    check("a bottom caption stays where it was",
          captions.build_ass(words, 0.0, 2.0, "clean", mid_y=seam) == captions.build_ass(words, 0.0, 2.0, "clean"))


def test_no_layout_is_a_no_op(src: Path):
    zoom = [{"t": 1.0, "duration": 1.0, "scale": 1.3}]
    track = {"start": 0.0, "end": 4.0, "shots": [{"start": 0.0, "center": 0.2}, {"start": 2.0, "center": 0.8}]}
    expect = (reframe.crop_filter(W, H, "9:16", 0.4, 1080, 1920,
                                  render._track_expr(track, W, H, "9:16", [(0.0, 4.0)])),
              render._zoom_filter(zoom, 1080, 1920, reframe.probe_fps(src)))
    for layout in (None, {"id": "fill"}, {"id": "fill", "cam": [0.7, 0.0, 0.2, 0.3]}):
        got = render._picture(src, "9:16", 0.4, 1080, 1920, track, [(0.0, 4.0)], layout, zoom)
        check(f"layout {layout}: exactly the crop and zoom the clip always had", got == expect)


def main():
    if not shutil.which("ffmpeg"):
        print("SKIPPED (ffmpeg not on PATH)")
        return
    folder = Path(_TMP.name)
    src = make_screen_recording(folder)
    test_geometry()
    test_face_cam_found(src)
    test_export(folder, src)
    test_captions_on_the_seam()
    test_no_layout_is_a_no_op(src)
    print("\nALL PASSED" if not failed else f"\nFAILED: {failed}")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()

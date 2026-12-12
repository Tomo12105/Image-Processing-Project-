#!/usr/bin/env python3
"""Live demo for the Image Processing project (UVT, Faculty of Informatics).

Drives a running Cimaise engine through its public HTTP surface with a wall photo.
No engine source code is imported or shown.

    export CIMAISE_URL=http://127.0.0.1:8000
    export CIMAISE_ORIGIN=https://gallery.example.test   # an origin on the gallery's allowlist
    export CIMAISE_KEY="$(cat /tmp/cimaise_demo_key)"     # local test key, never printed
    python cimaise_live_demo.py wall_upright.jpg --width-m 1.08 \
        --zone 936,890,3005,978,2959,3518,936,3564

The photo must be a JPEG (the engine refuses HEIC), upright (orientation normal) and must still
carry its camera data (35 mm-equivalent focal length). The zone is given in the pixels of the
file you send; the script rescales it to the copy the engine keeps. Omit --zone to click the
four corners in an OpenCV window.

Steps: session -> photo -> reading -> confirmed width -> marked zone -> works -> composite
saved next to the photo -> session deleted (purges the photo).

Needs: pip install requests pillow opencv-python   (opencv only for clicking the four points)
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path

import requests

BASE = os.environ.get("CIMAISE_URL", "http://127.0.0.1:8000").rstrip("/")
KEY = os.environ.get("CIMAISE_KEY", "")
KEY_HEADER = os.environ.get("CIMAISE_KEY_HEADER", "X-Cimaise-Key")
ORIGIN = os.environ.get("CIMAISE_ORIGIN", "")  # must be on the gallery's origin allowlist

# Field names of the request bodies. If the engine's OpenAPI names differ, change them here only.
F_PHOTO = "photo"                 # multipart field of POST /room
F_WIDTH = "estimated_wall_width_m"  # PATCH /room: the visitor-confirmed width, metres
F_POINTS = "points"               # POST /zone: four [x, y] pixel pairs, clockwise from top-left


def hdr():
    h = {KEY_HEADER: KEY} if KEY else {}
    if ORIGIN:
        h["Origin"] = ORIGIN
    return h


def step(n, title):
    print(f"\n[{n}] {title}")


def call(method, path, **kw):
    t0 = time.perf_counter()
    r = requests.request(method, BASE + path, headers=hdr(), timeout=60, **kw)
    ms = (time.perf_counter() - t0) * 1000
    return r, ms


def need_ok(r, what):
    if r.status_code >= 400:
        msg = r.text[:300].replace(KEY, "***") if KEY else r.text[:300]
        sys.exit(f"{what} failed: HTTP {r.status_code} {msg}")
    return r


def click_four_points(photo):
    """Let the presenter click the four corners of the hanging area (OpenCV window)."""
    import cv2
    img = cv2.imread(str(photo))
    if img is None:
        sys.exit("OpenCV cannot open this format; convert to JPEG for clicking, or pass --zone.")
    h, w = img.shape[:2]
    s = min(1.0, 1100 / max(h, w))
    view = cv2.resize(img, None, fx=s, fy=s)
    pts = []

    def on_mouse(ev, x, y, *_):
        if ev == cv2.EVENT_LBUTTONDOWN and len(pts) < 4:
            pts.append((x, y))
            cv2.circle(view, (x, y), 6, (0, 200, 255), -1)

    cv2.namedWindow("Click 4 corners: top-left, top-right, bottom-right, bottom-left")
    cv2.setMouseCallback("Click 4 corners: top-left, top-right, bottom-right, bottom-left", on_mouse)
    while len(pts) < 4:
        cv2.imshow("Click 4 corners: top-left, top-right, bottom-right, bottom-left", view)
        if cv2.waitKey(30) == 27:
            sys.exit("cancelled")
    cv2.destroyAllWindows()
    return [[round(x / s), round(y / s)] for x, y in pts]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("photo", type=Path, help="the wall photo, original file (camera data is needed)")
    ap.add_argument("--width-m", type=float, required=True, help="confirmed width of the wall, metres")
    ap.add_argument("--zone", help="8 numbers x1,y1,...,x4,y4 in photo pixels; omit to click")
    ap.add_argument("--out", type=Path, help="composite output path (default: next to the photo)")
    a = ap.parse_args()
    if not a.photo.exists():
        sys.exit(f"{a.photo} not found")
    timings = {}

    step(1, "Engine reachable")
    r, ms = call("GET", "/healthz")
    need_ok(r, "healthz")
    v = call("GET", "/version")[0]
    print(f"    healthz ok in {ms:.0f} ms; version {v.text.strip()[:60] if v.ok else 'n/a'}")

    step(2, "Open a session")
    r, ms = call("POST", "/v1/sessions")
    body = need_ok(r, "create session").json()
    sid = body.get("session_id") or body.get("id")
    if not sid:
        sys.exit(f"no session id in the answer; keys: {list(body)}")
    print(f"    session {sid[:8]}… in {ms:.0f} ms")

    try:
        step(3, "Upload the wall photo (the one slow call: one model reading)")
        with a.photo.open("rb") as fh:
            ctype = {".heic": "image/heic", ".heif": "image/heif", ".jpg": "image/jpeg",
                     ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}.get(
                a.photo.suffix.lower(), "application/octet-stream")
            print(f"    sending {a.photo.name} as {ctype}")
            r, ms = call("POST", f"/v1/sessions/{sid}/room", files={F_PHOTO: (a.photo.name, fh, ctype)})
        if r.status_code == 422 or r.status_code == 400:
            print("    The engine refused the photo (no usable camera data?). Retake with the original file.")
        need_ok(r, "room reading")
        room = r.json()
        timings["reading_ms"] = ms
        print(f"    reading in {ms/1000:.1f} s")
        for k in ("room_type", "style", "wall_luma", "wall_warmth", "light_direction",
                  "estimated_wall_width_m", "wall_span_px", "reading_warnings"):
            if k in room:
                print(f"    {k}: {room[k]}")

        step(4, f"Visitor confirms the wall width: {a.width_m:.2f} m")
        r, ms = call("PATCH", f"/v1/sessions/{sid}/room", json={F_WIDTH: a.width_m})
        need_ok(r, "confirm width")
        print(f"    accepted in {ms:.0f} ms")

        step(5, "Four points marking where the work should hang")
        if a.zone:
            n = [float(x) for x in a.zone.split(",")]
            if len(n) != 8:
                sys.exit("--zone needs 8 numbers")
            pts = [[round(n[i]), round(n[i + 1])] for i in range(0, 8, 2)]
        else:
            pts = click_four_points(a.photo)
        # The engine may keep a downscaled copy of the photo; its reading says how wide.
        stored_w = room.get("image_width_px")
        try:
            from PIL import Image
            with Image.open(a.photo) as im:
                full_w = im.size[0]
        except Exception:
            full_w = None
        if stored_w and full_w and abs(stored_w - full_w) > 1:
            k = stored_w / full_w
            print(f"    engine stored the photo at {stored_w}px wide (sent {full_w}px): scaling the zone by {k:.4f}")
            pts = [[round(x * k), round(y * k)] for x, y in pts]
        else:
            print(f"    stored width: {stored_w}, sent width: {full_w}; zone left as is")
        print(f"    zone: {pts}")
        r, ms = call("POST", f"/v1/sessions/{sid}/zone", json={F_POINTS: [{"x": x, "y": y} for x, y in pts]})
        zone = need_ok(r, "zone").json()
        print(f"    accepted in {ms:.0f} ms")
        for k in ("scale_source", "evidence", "zone_width_cm", "zone_height_cm", "scale_mm_per_px"):
            if k in zone:
                print(f"    {k}: {zone[k]}")

        step(6, "Three works with the closest print sizes")
        r, ms = call("GET", f"/v1/sessions/{sid}/recommendations")
        if r.status_code >= 400:
            print(f"    recommendations unavailable (HTTP {r.status_code}); drawing the first available work")
        else:
            recs = r.json()
            timings["match_ms"] = ms
            items = recs.get("recommendations", recs.get("items", recs)) if isinstance(recs, dict) else recs
            print(f"    shortlist and reasons in {ms:.0f} ms")
            for i, it in enumerate((items or [])[:3], 1):
                print(f"    {i}. {it.get('artwork', it.get('artwork_id'))}  "
                      f"format {it.get('format', it.get('format_ref'))}  score {it.get('score')}")
                if it.get("reason"):
                    print(f"       reason: {it['reason']}")

        step(7, "Composite on the visitor's own wall")
        r, ms = call("POST", f"/v1/sessions/{sid}/composite", json={})
        need_ok(r, "composite")
        timings["composite_ms"] = ms
        out = a.out or a.photo.with_name(a.photo.stem + "_composite.png")
        out.write_bytes(r.content)
        print(f"    composite in {ms:.0f} ms (engine draw {r.headers.get('X-Cimaise-Ms', '?')} ms) -> {out}")
        for h in ("Verdict", "Zone-Cm", "Work-Cm", "Mm-Per-Px", "Focal-Source",
                  "Wall-Width-Assumed", "Wall-Span-Assumed", "Degraded"):
            v = r.headers.get("X-Cimaise-" + h)
            if v is not None:
                print(f"    {h}: {v}")

    finally:
        step(8, "End the session (purges the photo)")
        r, _ = call("DELETE", f"/v1/sessions/{sid}")
        print(f"    HTTP {r.status_code}")

    print("\nTimings:", json.dumps({k: round(v) for k, v in timings.items()}))
    print("Check: scale source named, composite scale plausible against the real wall.")


if __name__ == "__main__":
    main()

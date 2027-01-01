"""PSP 480x272-targeted JPEG rate controller with 16x16 MCU delta rects, static Q88 refinement, and >=30Hz floor."""
import io
import math

import cv2
import numpy as np

import protocol as P

try:
    import simplejpeg
except ImportError:             # slower, same kind of baseline 4:2:0 JPEG
    simplejpeg = None

WIDTH, HEIGHT = 480, 272
QMIN, QMAX = 25, 88
BUDGET_MIN, BUDGET_MAX = 6 * 1024, 25 * 1024


def encode(frame, quality):
    """BGRA (W x H, multiples of 16) -> baseline 4:2:0 JPEG compatible with PSP sceJpeg & libturbojpeg."""
    if simplejpeg is None:
        from PIL import Image
        out = io.BytesIO()
        Image.fromarray(np.ascontiguousarray(frame[:, :, 2::-1])).save(out, "JPEG", quality=int(quality), subsampling=2)
        return out.getvalue()
    return simplejpeg.encode_jpeg(np.ascontiguousarray(frame), quality=int(quality), colorspace="BGRA",
                                  colorsubsampling="420", fastdct=True)


class ByteBudgetController:
    """Chooses the quality that puts a frame close to, but not much above, the byte budget."""
    TOLERANCE = 1.15
    MAX_TRIES = 5

    def __init__(self, budget=12 * 1024):
        self.quality = 62.0
        self.set_budget(budget)

    def set_budget(self, budget):
        self.budget = int(min(BUDGET_MAX, max(BUDGET_MIN, budget)))

    def encode(self, frame, encode_fn=encode, budget_scale=1.0):
        target = max(2048, int(self.budget * budget_scale))
        for _ in range(self.MAX_TRIES):
            q = int(round(self.quality))
            data = encode_fn(frame, q)
            ratio = len(data) / target
            if ratio <= self.TOLERANCE or q <= QMIN:
                break
            self.quality = max(QMIN, min(q - 2, q - 28 * math.log(ratio)))
        if ratio > 1.0:
            self.quality = max(QMIN, self.quality - 1)
        elif ratio < 0.92:
            self.quality = min(QMAX, self.quality + min(3.0, 8 * math.log(1 / max(ratio, 0.05))))
        return data, q

    def min_interval(self, size, fps):
        """Seconds until the next frame may go out; preserves >=30 Hz floor when fps >= 30."""
        raw = max(1.0, size / (self.budget * self.TOLERANCE)) / fps
        if fps >= 30:
            return min(raw, 1.0 / max(30, min(fps, 33)))
        return raw


class FrameStreamEncoder:
    """Stateful 480x272 encoder:
    - Congestion-aware byte budget scaling to guarantee >=30 Hz over 802.11b Wi-Fi.
    - 16x16 MCU-aligned dirty-rectangle delta coding (VIDEO_RECT) when <55% of screen changes.
    - High-quality Q86-Q88 stationary refinement frame when motion settles, then zero-byte skip.
    """
    KEYFRAME_INTERVAL = 45
    DIFF_THRESHOLD = 3
    RECT_AREA_LIMIT = 0.55

    def __init__(self, controller, encode_fn=encode):
        self.controller = controller
        self.encode_fn = encode_fn
        self.reset()

    def reset(self):
        self.prev_bgr = None
        self.refined = False
        self.rect_streak = 0
        self.delta_count = 0
        self.refine_count = 0
        self.skipped_count = 0

    def encode_next(self, frame_bgra, allow_rect=False, congested=False):
        """Returns (msg_kind, payload_bytes, quality, tag) or None if frame is identical & already refined."""
        bgr = frame_bgra[:, :, :3]
        scale = 0.76 if congested else 1.0

        if self.prev_bgr is None or frame_bgra.shape[:2] != (HEIGHT, WIDTH):
            data, q = self.controller.encode(frame_bgra, self.encode_fn, budget_scale=scale)
            self.prev_bgr = bgr.copy()
            self.refined = q >= 84
            self.rect_streak = 0
            return P.VIDEO_JPEG, data, q, "key"

        diff = cv2.absdiff(bgr, self.prev_bgr)
        mask = diff.max(axis=2) > self.DIFF_THRESHOLD

        if not mask.any():
            if not self.refined and not congested:
                q_ref = min(QMAX, max(int(round(self.controller.quality)) + 16, 84))
                cap = max(int(self.controller.budget * 1.85), 20 * 1024)
                data = self.encode_fn(frame_bgra, q_ref)
                while len(data) > cap and q_ref > 68:
                    q_ref -= 5
                    data = self.encode_fn(frame_bgra, q_ref)
                self.refined = True
                self.rect_streak = 0
                self.refine_count += 1
                return P.VIDEO_JPEG, data, q_ref, "refine"
            self.skipped_count += 1
            return None

        self.refined = False
        ys, xs = np.nonzero(mask)
        x0 = (int(xs.min()) // 16) * 16
        y0 = (int(ys.min()) // 16) * 16
        x1 = min(WIDTH, ((int(xs.max()) + 16) // 16) * 16)
        y1 = min(HEIGHT, ((int(ys.max()) + 16) // 16) * 16)
        rw, rh = max(16, x1 - x0), max(16, y1 - y0)
        if x0 + rw > WIDTH:
            x0 = WIDTH - rw
        if y0 + rh > HEIGHT:
            y0 = HEIGHT - rh
        area_ratio = (rw * rh) / (WIDTH * HEIGHT)

        if allow_rect and area_ratio <= self.RECT_AREA_LIMIT and self.rect_streak < self.KEYFRAME_INTERVAL:
            sub = np.ascontiguousarray(frame_bgra[y0:y0 + rh, x0:x0 + rw])
            sub_budget = max(1800, int(self.controller.budget * scale * min(0.85, max(0.22, area_ratio * 1.55))))
            q = min(QMAX - 2, max(QMIN, int(round(self.controller.quality)) + 8))
            for _ in range(4):
                jpg = self.encode_fn(sub, q)
                if len(jpg) <= sub_budget * 1.15 or q <= QMIN:
                    break
                q = max(QMIN, int(q - 24 * math.log(len(jpg) / sub_budget)))
            self.prev_bgr[y0:y0 + rh, x0:x0 + rw] = bgr[y0:y0 + rh, x0:x0 + rw]
            self.rect_streak += 1
            self.delta_count += 1
            return P.VIDEO_RECT, P.RECT.pack(x0, y0, rw, rh) + jpg, q, "rect"

        data, q = self.controller.encode(frame_bgra, self.encode_fn, budget_scale=scale)
        self.prev_bgr = bgr.copy()
        self.rect_streak = 0
        return P.VIDEO_JPEG, data, q, "full"

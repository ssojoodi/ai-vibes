#!/usr/bin/env python3
"""Photo stacking: turn a handheld video of a bright subject (e.g. the moon)
into one cleaner, sharper image.

Pipeline
  1. read frames straight from the video (no JPEG round-trip)
  2. score every frame's sharpness on the subject, keep the best fraction
  3. align each kept frame to the sharpest one (phase correlation -> ECC refine)
  4. sigma-clipped mean in float32 (rejects hot pixels / cable / birds)
  5. optional unsharp mask + tone stretch, saved as 16-bit PNG and JPG
"""

import argparse
import sys
from pathlib import Path

import cv2
import numpy as np
from tqdm import tqdm


# ----------------------------------------------------------------- loading
def read_frames(video_path, max_frames=0):
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise SystemExit(f"Cannot open video: {video_path}")
    frames = []
    while True:
        ok, f = cap.read()
        if not ok:
            break
        frames.append(f)
        if max_frames and len(frames) >= max_frames:
            break
    cap.release()
    if not frames:
        raise SystemExit("No frames could be read")
    return frames


# ------------------------------------------------- subject signal / quality
def subject_signal(bgr, scale):
    """Float32 grayscale in [0,1] with the sky background flattened out, so only
    the bright subject drives alignment and scoring. Downscaled by `scale`."""
    g = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY).astype(np.float32) / 255.0
    if scale != 1:
        g = cv2.resize(g, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    bg = cv2.GaussianBlur(g, (0, 0), 25 * scale)
    s = np.clip(g - bg, 0, None)
    m = max(4, int(0.03 * min(s.shape)))  # video edges often carry bright artifacts
    s[:m], s[-m:], s[:, :m], s[:, -m:] = 0, 0, 0, 0
    return cv2.GaussianBlur(s, (0, 0), 1.0)


def find_subject_roi(sig, pad_frac=0.6):
    """Bounding box (x0,y0,x1,y1) of the strongest blob that does not touch the
    frame edge (edge blobs are usually halos around cables/trees), padded."""
    H, W = sig.shape
    mask = (sig > max(np.percentile(sig, 99.5) * 0.35, 1e-3)).astype(np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    n, lab, stats, _ = cv2.connectedComponentsWithStats(mask)
    edge = max(4, int(0.03 * min(H, W))) + 3
    best, best_mass = None, -1.0
    for k in range(1, n):
        x, y, w, h = stats[k, :4]
        if x <= edge or y <= edge or x + w >= W - edge or y + h >= H - edge:
            continue
        mass = float(sig[lab == k].sum())
        if mass > best_mass:
            best, best_mass = (x, y, w, h), mass
    if best is None:
        return 0, 0, W, H
    x, y, w, h = best
    pw, ph = int(w * pad_frac) + 16, int(h * pad_frac) + 16
    return max(0, x - pw), max(0, y - ph), min(W, x + w + pw), min(H, y + h + ph)


def sharpness(sig_roi):
    return float(cv2.Laplacian(sig_roi, cv2.CV_32F).var())


# --------------------------------------------------------------- alignment
def estimate_warp(ref_sig, tgt_sig, mode):
    """2x3 warp mapping tgt -> ref in the (downscaled) signal space.
    Phase correlation seeds ECC; returns (warp, ecc_score or None)."""
    warp = np.eye(2, 3, dtype=np.float32)
    (dx, dy), resp = cv2.phaseCorrelate(
        ref_sig.astype(np.float64), tgt_sig.astype(np.float64)
    )
    # phaseCorrelate returns the shift of tgt relative to ref; warp must undo it
    warp[0, 2], warp[1, 2] = -dx, -dy
    motion = {"translation": cv2.MOTION_TRANSLATION, "euclidean": cv2.MOTION_EUCLIDEAN,
              "affine": cv2.MOTION_AFFINE}[mode]
    crit = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 100, 1e-5)
    try:
        score, warp = cv2.findTransformECC(
            ref_sig, tgt_sig, warp, motion, crit, None, 5
        )
        return warp, float(score)
    except cv2.error:
        return warp, None  # ECC diverged: keep the phase-correlation guess


def scale_warp(warp, scale):
    """Convert a warp estimated at `scale` into full-resolution coordinates."""
    w = warp.copy()
    w[:, 2] /= scale
    return w


# ---------------------------------------------------------------- stacking
def sigma_clip_mean(stack_iter, shape, kappa, passes=2):
    """Two-pass sigma-clipped mean without holding everything twice.
    `stack_iter` is a callable returning a fresh iterator of float32 images."""
    n = 0
    s = np.zeros(shape, np.float32)
    s2 = np.zeros(shape, np.float32)
    for im in stack_iter():
        s += im
        s2 += im * im
        n += 1
    mean = s / n
    if kappa <= 0 or n < 5:
        return mean, n
    std = np.sqrt(np.maximum(s2 / n - mean * mean, 1e-8))
    for _ in range(passes):
        s = np.zeros(shape, np.float32)
        cnt = np.zeros(shape[:2], np.float32)
        for im in stack_iter():
            ok = (np.abs(im - mean) <= kappa * std).all(axis=2).astype(np.float32)
            s += im * ok[..., None]
            cnt += ok
        cnt = np.maximum(cnt, 1)
        new_mean = s / cnt[..., None]
        # fall back to plain mean where everything got clipped
        mean = new_mean
    return mean, n


def unsharp(img, sigma, amount):
    blur = cv2.GaussianBlur(img, (0, 0), sigma)
    return img + amount * (img - blur)


def tone_stretch(img, lo_pct=0.5, hi_pct=99.9, gamma=1.0):
    lo, hi = np.percentile(img, [lo_pct, hi_pct])
    out = np.clip((img - lo) / max(hi - lo, 1e-6), 0, 1)
    return out ** (1.0 / gamma)


# -------------------------------------------------------------------- main
def main():
    p = argparse.ArgumentParser(description="Stack video frames into one image")
    p.add_argument("video")
    p.add_argument("--output-dir", default="data_files/output")
    p.add_argument("--keep", type=float, default=0.6,
                   help="fraction of sharpest frames to stack (default 0.6)")
    p.add_argument("--mode", choices=["translation", "euclidean", "affine"],
                   default="euclidean", help="alignment model (default euclidean)")
    p.add_argument("--kappa", type=float, default=2.5,
                   help="sigma-clip threshold, 0 disables (default 2.5)")
    p.add_argument("--sharpen", type=float, default=0.8,
                   help="unsharp amount, 0 disables (default 0.8)")
    p.add_argument("--no-stretch", action="store_true", help="skip tone stretch")
    p.add_argument("--name", default=None,
                   help="output file name stem (default: the video's file name)")
    p.add_argument("--max-frames", type=int, default=0, help="debug: first N frames")
    p.add_argument("--save-debug", action="store_true",
                   help="also save the reference frame and a single-frame crop")
    a = p.parse_args()

    out = Path(a.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    stem = a.name or Path(a.video).stem

    print("Reading video...")
    frames = read_frames(a.video, a.max_frames)
    h, w = frames[0].shape[:2]
    scale = 0.5 if max(h, w) > 1200 else 1.0
    print(f"{len(frames)} frames, {w}x{h}, aligning at scale {scale}")

    # --- score
    sigs = [subject_signal(f, scale) for f in frames]
    mid = sigs[len(sigs) // 2]
    x0, y0, x1, y1 = find_subject_roi(mid)
    print(f"Subject ROI (scaled coords): x {x0}-{x1}, y {y0}-{y1}")
    # The subject drifts between frames, so score on a ROI padded generously
    # from the median-position estimate.
    scores = np.array([sharpness(s[y0:y1, x0:x1]) for s in sigs])
    order = np.argsort(scores)[::-1]
    n_keep = max(3, int(round(len(frames) * a.keep)))
    keep = order[:n_keep]
    ref_i = int(order[0])
    print(f"Keeping {n_keep}/{len(frames)} frames; reference = frame {ref_i}")

    # --- align (mask = ROI around the subject in the reference so the sky noise
    # and stray objects like cables don't pull the fit)
    ref_sig = sigs[ref_i]
    rx0, ry0, rx1, ry1 = find_subject_roi(ref_sig)
    roi_mask = np.zeros_like(ref_sig)
    roi_mask[ry0:ry1, rx0:rx1] = 1
    ref_roi_sig = ref_sig * roi_mask

    warps, ecc = {ref_i: np.eye(2, 3, dtype=np.float32)}, {}
    for i in tqdm(sorted(int(k) for k in keep if k != ref_i), desc="Aligning"):
        wp, sc = estimate_warp(ref_roi_sig, sigs[i] * roi_mask, a.mode)
        warps[i] = scale_warp(wp, scale)
        ecc[i] = -1.0 if sc is None else sc

    # Reject frames whose ECC failed or whose correlation is an outlier
    med = np.median([v for v in ecc.values() if v > 0] or [0.3])
    thr = max(0.3, med - 0.25)
    good = [ref_i] + [i for i, v in ecc.items() if v >= thr]
    print(f"{len(good)}/{n_keep} frames passed alignment check (ECC median {med:.3f})")
    if len(good) < 3:
        raise SystemExit("Too few frames aligned; try --mode translation or --keep 1")

    # --- stack
    def aligned_iter():
        for i in good:
            im = frames[i].astype(np.float32) / 255.0
            yield cv2.warpAffine(
                im, warps[i], (w, h),
                flags=cv2.INTER_LANCZOS4 + cv2.WARP_INVERSE_MAP,
                borderMode=cv2.BORDER_REFLECT,
            )

    print("Stacking...")
    stacked, n = sigma_clip_mean(aligned_iter, (h, w, 3), a.kappa)

    # --- finish
    result = stacked
    if a.sharpen > 0:
        result = unsharp(result, 2.0, a.sharpen)
    result = np.clip(result, 0, 1)
    if not a.no_stretch:
        result = tone_stretch(result)

    png16 = (result * 65535 + 0.5).astype(np.uint16)
    cv2.imwrite(str(out / f"{stem}.png"), png16)
    cv2.imwrite(str(out / f"{stem}.jpg"), (result * 255 + 0.5).astype(np.uint8),
                [cv2.IMWRITE_JPEG_QUALITY, 95])
    if a.save_debug:
        cv2.imwrite(str(out / f"{stem}_reference.jpg"), frames[ref_i])
        cv2.imwrite(str(out / f"{stem}_mean_no_clip.jpg"),
                    np.clip(sum(f for f in aligned_iter()) / len(good) * 255, 0, 255).astype(np.uint8))
    print(f"Done: stacked {n} frames -> {out / (stem + '.png')} (16-bit) and {stem}.jpg")


if __name__ == "__main__":
    sys.exit(main())

# CLAUDE.md

Photo stacking: turns a handheld video of a bright subject (the sample is a crescent moon, `input/IMG_1289.MOV`) into one cleaner image.

## Run
```bash
source venv/bin/activate
pip install -r requirements.txt
python main.py input/IMG_1289.MOV      # -> data_files/output/IMG_1289.png (16-bit) + IMG_1289.jpg (named after the input; override with --name)
python main.py input/IMG_1289.MOV --keep 0.8 --mode affine --kappa 3 --sharpen 1.0 --save-debug
```
Flags: `--keep` fraction of sharpest frames, `--mode translation|euclidean|affine`, `--kappa` sigma-clip (0 off), `--sharpen` unsharp amount, `--no-stretch`, `--max-frames N`.

## Pipeline (all in `main.py`, ~250 lines)
1. Read frames from the video in memory.
2. `subject_signal`: background-flattened gray (sky subtracted), 3% border zeroed because the video has a bright edge strip.
3. `find_subject_roi`: strongest blob NOT touching the frame edge (edge blobs were cable halos that fooled an earlier version).
4. Score sharpness (Laplacian variance in the ROI), keep the best `--keep` fraction; sharpest frame = reference.
5. Align at half resolution: phase correlation seeds ECC, restricted to the subject ROI; frames with low ECC score are dropped.
6. Sigma-clipped mean in float32, then unsharp mask + percentile tone stretch.

## History
`snapshot-2026-07-20/` holds the original 2.4k-line version (manual Tk point picker, many redundant alignment methods). It produced a black output; the rewrite replaced it. Not needed to run anything.
`data_files/output/stacked_image*.jpg` are leftover black outputs from that version and can be deleted.

## Ideas not done yet
Drizzle/upsampling for sub-pixel detail, wavelet sharpening, per-region alignment for atmospheric wobble, a unit test with synthetic shifted frames.

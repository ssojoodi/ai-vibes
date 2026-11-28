# Photo Stacking

Turns a handheld video of a bright subject (such as the moon) into a single cleaner, sharper image.

## Setup

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

## Usage

```bash
python main.py path/to/video.MOV
python main.py path/to/video.MOV --keep 0.8 --mode affine --sharpen 1.0
```

Results are saved to `data_files/output/` as `<video name>.png` (16-bit) and `<video name>.jpg`.

## Options

| Flag | Default | Description |
|------|---------|-------------|
| `--keep` | `0.6` | Fraction of the sharpest frames to stack |
| `--mode` | `euclidean` | Alignment model: `translation`, `euclidean` or `affine` |
| `--kappa` | `2.5` | Sigma-clip threshold for rejecting outlier pixels (`0` disables) |
| `--sharpen` | `0.8` | Unsharp mask amount (`0` disables) |
| `--no-stretch` | off | Skip the tone stretch |
| `--output-dir` | `data_files/output` | Where to save results |
| `--name` | video name | Output file name, without extension |
| `--max-frames` | `0` (all) | Only read the first N frames |
| `--save-debug` | off | Also save the reference frame and an unclipped mean |

## How it works

1. Reads the video frames and subtracts the sky background to isolate the subject.
2. Scores each frame's sharpness and keeps the best ones.
3. Aligns them to the sharpest frame (phase correlation, then ECC refinement).
4. Drops poorly aligned frames and combines the rest with a sigma-clipped mean.
5. Sharpens, stretches the tones and saves the image.

## Troubleshooting

- **"Too few frames aligned"**: try `--mode translation` or `--keep 1`.
- **Running out of memory**: all frames are held in RAM, so limit long or high-resolution videos with `--max-frames`.

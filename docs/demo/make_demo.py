"""Generate animated terminal demo GIF for politewatch README.

Reads docs/demo/transcript.txt and renders an animated terminal GIF to docs/demo.gif.
"""

from __future__ import annotations

import os
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[2]
TRANSCRIPT_PATH = ROOT / "docs" / "demo" / "transcript.txt"
OUTPUT_PATH = ROOT / "docs" / "demo.gif"

# Styling & colors (dark terminal look)
BG_COLOR = (30, 30, 30)         # #1e1e1e
TITLE_BG = (37, 37, 38)         # #252526
BORDER_COLOR = (50, 50, 50)     # #323232
TITLE_TEXT_COLOR = (130, 130, 130)

COLOR_DEFAULT = (212, 212, 212) # light text (#d4d4d4)
COLOR_PROMPT = (90, 247, 142)   # soft green prompt (#5af78e)
COLOR_SOFT_RED = (244, 135, 113)# soft red (#f48771)
COLOR_SOFT_GREEN = (137, 209, 133) # soft green (#89d185)
COLOR_YELLOW = (229, 192, 123)  # yellow (#e5c07b)

# Dot colors (macOS / terminal style)
DOT_RED = (255, 95, 86)
DOT_YELLOW = (255, 189, 46)
DOT_GREEN = (39, 201, 63)

FONT_SIZE = 15
LINE_HEIGHT = 22
MAX_VISIBLE_LINES = 14

PADDING_LEFT = 16
PADDING_RIGHT = 16
PADDING_TOP = 40
PADDING_BOTTOM = 16


def get_font(size: int = FONT_SIZE) -> tuple[ImageFont.ImageFont, str]:
    font_paths = [
        (r"C:\Windows\Fonts\CascadiaMono.ttf", "Cascadia Mono (system)"),
        (r"C:\Windows\Fonts\consola.ttf", "Consolas (system)"),
        ("consola.ttf", "Consolas"),
        ("CascadiaMono.ttf", "Cascadia Mono"),
    ]
    for fp, name in font_paths:
        try:
            return ImageFont.truetype(fp, size=size), name
        except Exception:
            continue
    try:
        return ImageFont.load_default(size=size), "Pillow default (sized)"
    except Exception:
        return ImageFont.load_default(), "Pillow default"


def get_line_color(line: str) -> tuple[int, int, int]:
    s = line.strip()
    if s.startswith("robots.txt: disallowed") or s.startswith("not fetching"):
        return COLOR_SOFT_RED
    if s.startswith("robots.txt: allowed") or "baseline saved" in s:
        return COLOR_SOFT_GREEN
    if "waiting (" in s:
        return COLOR_YELLOW
    return COLOR_DEFAULT


def parse_transcript(text: str) -> list[dict]:
    """Parse transcript lines into command/output blocks."""
    lines = text.splitlines()
    blocks: list[dict] = []
    current_cmd: str | None = None
    current_output: list[str] = []

    for line in lines:
        if line.startswith("$ "):
            if current_cmd is not None:
                blocks.append({
                    "command": current_cmd,
                    "output": current_output,
                })
                current_output = []
            current_cmd = line[2:]
        elif current_cmd is not None:
            if line == "" and current_output == [] and current_cmd is not None:
                continue
            current_output.append(line)

    if current_cmd is not None:
        while current_output and current_output[-1] == "":
            current_output.pop()
        blocks.append({
            "command": current_cmd,
            "output": current_output,
        })

    # Set pause times: 1.5s (1500 ms) for each block, 3.0s (3000 ms) for the final block
    for i, b in enumerate(blocks):
        b["pause"] = 3000 if i == len(blocks) - 1 else 1500

    return blocks


def render_terminal_frame(
    history: list[dict],
    width: int,
    height: int,
    font: ImageFont.ImageFont,
    prompt_width: int,
) -> Image.Image:
    img = Image.new("RGB", (width, height), BG_COLOR)
    draw = ImageDraw.Draw(img)

    # Title bar
    draw.rectangle([0, 0, width, 30], fill=TITLE_BG)
    draw.line([0, 30, width, 30], fill=BORDER_COLOR, width=1)

    # Window dots
    draw.ellipse([14, 10, 24, 20], fill=DOT_RED)
    draw.ellipse([32, 10, 42, 20], fill=DOT_YELLOW)
    draw.ellipse([50, 10, 60, 20], fill=DOT_GREEN)

    # Title text
    title = "politewatch demo"
    draw.text((72, 8), title, fill=TITLE_TEXT_COLOR, font=font)

    # Visible lines (scrolls up when exceeding MAX_VISIBLE_LINES)
    visible = history[-MAX_VISIBLE_LINES:] if len(history) > MAX_VISIBLE_LINES else history

    for i, item in enumerate(visible):
        y = PADDING_TOP + i * LINE_HEIGHT
        itype = item["type"]
        if itype == "command":
            draw.text((PADDING_LEFT, y), item["prompt"], fill=COLOR_PROMPT, font=font)
            draw.text((PADDING_LEFT + prompt_width, y), item["text"], fill=COLOR_DEFAULT, font=font)
        elif itype == "output":
            color = get_line_color(item["text"])
            draw.text((PADDING_LEFT, y), item["text"], fill=color, font=font)
        elif itype == "empty":
            pass

    return img


def main() -> None:
    if not TRANSCRIPT_PATH.exists():
        raise FileNotFoundError(f"Transcript not found at {TRANSCRIPT_PATH}")

    transcript_text = TRANSCRIPT_PATH.read_text(encoding="utf-8")
    blocks = parse_transcript(transcript_text)
    font, font_name = get_font(FONT_SIZE)

    # Determine prompt width and canvas width
    dummy_img = Image.new("RGB", (100, 100))
    dummy_draw = ImageDraw.Draw(dummy_img)
    prompt_str = "$ "
    prompt_width = int(dummy_draw.textlength(prompt_str, font=font))

    # Measure maximum line width across all transcript lines
    all_raw_lines = transcript_text.splitlines()
    max_line_px = max(int(dummy_draw.textlength(line, font=font)) for line in all_raw_lines if line)

    # Canvas width: at most 900 px, sized to fit longest line with padding
    canvas_width = min(900, max(840, max_line_px + PADDING_LEFT + PADDING_RIGHT + 10))
    canvas_height = PADDING_TOP + MAX_VISIBLE_LINES * LINE_HEIGHT + PADDING_BOTTOM

    frames: list[Image.Image] = []
    durations: list[int] = []

    history: list[dict] = []

    for block_idx, block in enumerate(blocks):
        if block_idx > 0:
            history.append({"type": "empty", "text": ""})

        cmd = block["command"]

        # Prompt frame
        cmd_item = {"type": "command", "prompt": "$ ", "text": ""}
        history.append(cmd_item)
        frames.append(render_terminal_frame(history, canvas_width, canvas_height, font, prompt_width))
        durations.append(100)  # brief pause showing prompt before typing

        # Type character by character (~25 ms per character)
        for char_idx in range(1, len(cmd) + 1):
            history[-1] = {"type": "command", "prompt": "$ ", "text": cmd[:char_idx]}
            frame = render_terminal_frame(history, canvas_width, canvas_height, font, prompt_width)
            frames.append(frame)
            durations.append(25)

        # Output appears all at once
        for outline in block["output"]:
            history.append({"type": "output", "text": outline})

        frame = render_terminal_frame(history, canvas_width, canvas_height, font, prompt_width)
        frames.append(frame)
        durations.append(block["pause"])

    # Build optimal global palette from key representative frames
    key_indices = [
        0,
        len(frames) // 4,
        len(frames) // 2,
        3 * len(frames) // 4,
        len(frames) - 1,
    ]
    composite_h = canvas_height * len(key_indices)
    composite = Image.new("RGB", (canvas_width, composite_h), BG_COLOR)
    for idx, f_idx in enumerate(key_indices):
        composite.paste(frames[f_idx], (0, idx * canvas_height))

    base_palette = composite.quantize(colors=128, method=Image.Quantize.MEDIANCUT)

    quantized_frames = [
        f.quantize(palette=base_palette, dither=Image.Dither.NONE)
        for f in frames
    ]

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    quantized_frames[0].save(
        OUTPUT_PATH,
        save_all=True,
        append_images=quantized_frames[1:],
        duration=durations,
        loop=0,
        optimize=True,
    )

    file_size = OUTPUT_PATH.stat().st_size
    print(f"Font loaded: {font_name}")
    print(f"Output: {OUTPUT_PATH}")
    print(f"Pixel size: {canvas_width}x{canvas_height}")
    print(f"Frame count: {len(frames)}")
    print(f"File size: {file_size} bytes ({file_size / (1024 * 1024):.2f} MB)")


if __name__ == "__main__":
    main()

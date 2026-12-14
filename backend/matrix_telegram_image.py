"""Render the live matrix scene as a standalone Telegram image."""

from __future__ import annotations

from io import BytesIO
from math import floor

from PIL import Image, ImageDraw, ImageFont


PALETTE = (
    (100, 210, 255), (48, 209, 88), (255, 159, 10), (191, 90, 242),
    (255, 55, 95), (94, 92, 230), (255, 214, 10), (50, 215, 75),
)


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for name in ("arial.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _cells(summary: dict):
    for row_key, ranges in (summary.get("rows") or {}).items():
        try:
            row = int(row_key)
        except (TypeError, ValueError):
            continue
        for span in ranges:
            if isinstance(span, (list, tuple)) and len(span) >= 2:
                for col in range(int(span[0]), int(span[1]) + 1):
                    yield row, col


def _droplet_cells(droplet: dict):
    cells = droplet.get("cells") or []
    if cells and not droplet.get("cells_truncated"):
        return [(int(row), int(col)) for row, col in cells]
    origin = droplet.get("position") or droplet.get("origin")
    shape = droplet.get("shape") or []
    if origin and shape:
        return [(int(origin[0]) + int(row), int(origin[1]) + int(col))
                for row, col in shape]
    bbox = droplet.get("bbox") or {}
    if all(key in bbox for key in ("row_min", "row_max", "col_min", "col_max")):
        return [(row, col)
                for row in range(int(bbox["row_min"]), int(bbox["row_max"]) + 1)
                for col in range(int(bbox["col_min"]), int(bbox["col_max"]) + 1)]
    return []


def _port_cells(hole: dict):
    region = hole.get("electrode_region") or hole.get("region") or hole
    rows = region.get("rows")
    cols = region.get("columns") or region.get("cols")
    if not rows or not cols:
        return []
    return [(row, col) for row in range(int(rows[0]), int(rows[-1]) + 1)
            for col in range(int(cols[0]), int(cols[-1]) + 1)]


def render_matrix_scene(scene: dict) -> bytes:
    """Use the dashboard orientation: row increases left, column increases down."""
    if not isinstance(scene, dict) or not scene.get("available"):
        raise ValueError("No live matrix scene is available")
    summary = (scene.get("frame") or {}).get("summary") or scene.get("matrix") or {}
    shape = summary.get("shape") or []
    if len(shape) != 2:
        raise ValueError("The live matrix scene has no dimensions")
    rows, cols = int(shape[0]), int(shape[1])
    if not 0 < rows <= 512 or not 0 < cols <= 512:
        raise ValueError("Invalid matrix dimensions")

    width = 1080
    margin = 72
    cell = min((width - 2 * margin) / rows, 936 / cols)
    grid_width = round(rows * cell)
    grid_height = round(cols * cell)
    left = (width - grid_width) // 2
    top = 130
    height = top + grid_height + 72
    image = Image.new("RGB", (width, height), "#101419")
    draw = ImageDraw.Draw(image)
    small = _font(17)
    title = _font(24)
    label_font = _font(max(13, min(19, floor(cell * 2.1))))

    frame = scene.get("frame") or {}
    index = frame.get("index")
    count = frame.get("count")
    frame_text = f"Frame {int(index) + 1}/{count}" if index is not None and count else "Current state"
    draw.text((margin, 25), "MATRIX VISUALIZER", font=title, fill="#e8f4f6")
    droplet_count = sum(item.get("active") is not False for item in scene.get("droplets") or [])
    draw.text((margin, 58),
              f"{rows} x {cols} electrodes  |  {frame_text}  |  "
              f"{summary.get('active_count', 0)} active  |  {droplet_count} droplets",
              font=small, fill="#96a7ad")
    draw.rectangle((left, top, left + grid_width, top + grid_height),
                   fill="#090d10", outline="#53636b", width=2)

    def rect(row: int, col: int):
        if not (0 <= row < rows and 0 <= col < cols):
            return None
        x = left + (rows - row - 1) * cell
        y = top + col * cell
        return (round(x), round(y), round(x + cell), round(y + cell))

    tick = max(1, round(max(rows, cols) / 8))
    for row in range(0, rows + 1, tick):
        x = round(left + row * cell)
        draw.line((x, top, x, top + grid_height), fill="#233039", width=1)
    for col in range(0, cols + 1, tick):
        y = round(top + col * cell)
        draw.line((left, y, left + grid_width, y), fill="#233039", width=1)
    for row in range(0, rows, tick):
        x = round(left + (rows - row - 0.5) * cell)
        draw.text((x, top - 25), str(row), font=small, anchor="mm", fill="#77d7ea")
    for col in range(0, cols, tick):
        y = round(top + (col + 0.5) * cell)
        draw.text((left + grid_width + 10, y), str(col), font=small,
                  anchor="lm", fill="#f3c77b")
    draw.text((width // 2, top - 52), "ROW increases left", font=small,
              anchor="mm", fill="#77d7ea")
    draw.text((width // 2, height - 35), "COLUMN increases downward",
              font=small, anchor="mm", fill="#f3c77b")

    for row, col in _cells(summary):
        bounds = rect(row, col)
        if bounds:
            draw.rectangle(bounds, fill="#3d9fc0")

    cartridge = scene.get("cartridge") or {}
    for hole in cartridge.get("input_holes") or []:
        for row, col in _port_cells(hole):
            bounds = rect(row, col)
            if bounds:
                draw.rectangle(bounds, fill="#efad54", outline="#ffdc91", width=1)

    for droplet in scene.get("droplets") or []:
        if droplet.get("active") is False:
            continue
        cells = _droplet_cells(droplet)
        if not cells:
            continue
        droplet_id = int(droplet.get("id") or 0)
        color = PALETTE[abs(droplet_id) % len(PALETTE)]
        valid = [(row, col) for row, col in cells if rect(row, col)]
        if not valid:
            continue
        for row, col in valid:
            draw.rectangle(rect(row, col), fill=color)
        center_row = sum(row for row, _ in valid) / len(valid)
        center_col = sum(col for _, col in valid) / len(valid)
        x = left + (rows - center_row - 0.5) * cell
        y = top + (center_col + 0.5) * cell
        radius = max(11, min(18, cell * 1.5))
        draw.ellipse((x - radius, y - radius, x + radius, y + radius),
                     fill="#101419", outline=color, width=2)
        draw.text((x, y - 1), str(droplet_id), font=label_font,
                  anchor="mm", fill="#ffffff")

    output = BytesIO()
    image.save(output, format="PNG", optimize=True)
    return output.getvalue()

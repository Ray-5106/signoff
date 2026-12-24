"""Eyes: turns a page, a drawing or an image into a picture the model can see.

Rendering happens in the harness container, so it works even when the task
container has no imaging library. `box` zooms: fractions of the page from the
top left corner, such as [0.5, 0, 1, 0.5] for the top right quarter.
"""

from __future__ import annotations

import io
import posixpath

LONG_SIDE = 1900  # pixels; detail beyond this needs a box
MAX_BYTES = 1_500_000


def _clamp(box) -> tuple[float, float, float, float] | None:
  if not box:
    return None
  x0, y0, x1, y1 = (min(1.0, max(0.0, float(v))) for v in box)
  x0, x1, y0, y1 = min(x0, x1), max(x0, x1), min(y0, y1), max(y0, y1)
  if x1 - x0 < 0.005 or y1 - y0 < 0.005:
    raise ValueError("the box is too small: use fractions of the page, 0 to 1")
  return x0, y0, x1, y1


def _encode(image) -> tuple[bytes, str]:
  out = io.BytesIO()
  image.save(out, "PNG")
  if out.tell() <= MAX_BYTES:
    return out.getvalue(), "image/png"
  out = io.BytesIO()
  image.convert("RGB").save(out, "JPEG", quality=88)
  return out.getvalue(), "image/jpeg"


def _pdf(data: bytes, page: int, box) -> tuple[bytes, str, str]:
  import pymupdf  # pylint: disable=g-import-not-at-top
  from PIL import Image  # pylint: disable=g-import-not-at-top

  with pymupdf.open(stream=data, filetype="pdf") as pdf:
    if not 1 <= page <= len(pdf):
      raise ValueError(f"the file has {len(pdf)} pages")
    sheet = pdf[page - 1]
    area = sheet.rect
    if box:
      x0, y0, x1, y1 = box
      area = pymupdf.Rect(
          area.x0 + x0 * area.width, area.y0 + y0 * area.height,
          area.x0 + x1 * area.width, area.y0 + y1 * area.height,
      )
    zoom = min(LONG_SIDE / max(area.width, area.height), 8.0)
    pixels = sheet.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=area, alpha=False)
    image = Image.frombytes("RGB", (pixels.width, pixels.height), pixels.samples)
    return *_encode(image), f"page {page} of {len(pdf)}"


def _image(data: bytes, box) -> tuple[bytes, str, str]:
  from PIL import Image, ImageOps  # pylint: disable=g-import-not-at-top

  Image.MAX_IMAGE_PIXELS = None
  image = Image.open(io.BytesIO(data))
  image = ImageOps.exif_transpose(image)
  size = image.size
  if image.mode in ("RGBA", "LA", "P"):
    image = image.convert("RGBA")
    white = Image.new("RGBA", image.size, "white")
    image = Image.alpha_composite(white, image).convert("RGB")
  else:
    image = image.convert("RGB")
  if box:
    x0, y0, x1, y1 = box
    image = image.crop(
        (int(x0 * size[0]), int(y0 * size[1]), int(x1 * size[0]), int(y1 * size[1]))
    )
  scale = LONG_SIDE / max(image.size)
  if scale < 1 or (box and scale > 1):  # enlarge a crop, never a whole image
    scale = min(scale, 4.0)
    image = image.resize(
        (max(1, round(image.width * scale)), max(1, round(image.height * scale))),
        Image.LANCZOS,
    )
  return *_encode(image), f"{size[0]} x {size[1]} pixels"


def _dxf(data: bytes, box) -> tuple[bytes, str, str]:
  from ezdxf import recover  # pylint: disable=g-import-not-at-top
  from ezdxf.addons.drawing import Frontend, RenderContext  # pylint: disable=g-import-not-at-top
  from ezdxf.addons.drawing import config, layout, pymupdf  # pylint: disable=g-import-not-at-top

  drawing, _ = recover.read(io.BytesIO(data))
  backend = pymupdf.PyMuPdfBackend()
  settings = config.Configuration(
      background_policy=config.BackgroundPolicy.WHITE,
      color_policy=config.ColorPolicy.BLACK,
  )
  Frontend(RenderContext(drawing), backend, settings).draw_layout(drawing.modelspace())
  page = layout.Page(0, 0, layout.Units.mm, max_width=1000, max_height=1000)
  return _pdf(backend.get_pdf_bytes(page), 1, box)[:2] + ("model space",)


def picture(path: str, data: bytes, page: int = 1, box=None) -> tuple[bytes, str, str]:
  """Renders one page or region. Returns the bytes, their type and a caption."""
  box = _clamp(box)
  kind = posixpath.splitext(path)[1].lower()
  if kind == ".pdf" or data[:5] == b"%PDF-":
    return _pdf(data, page, box)
  if kind == ".dxf":
    return _dxf(data, box)
  return _image(data, box)

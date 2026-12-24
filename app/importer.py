"""Convierte un documento subido (PDF, docx, odt, epub, pptx, xlsx, csv...) a markdown.

Todo es local: `anydoc` lee el texto del archivo y nunca usa su OCR remoto. Un PDF
escaneado no trae texto; si OCR_UPLOADS está activo se rasteriza con `pdftoppm` y se pasa
por el tesseract que ya usan las imágenes.
"""

import shutil
import subprocess
import tempfile
from importlib.metadata import version
from pathlib import Path

import anydoc

from app import ocr

MAX_IMPORT_BYTES = 20 * 1024 * 1024
MAX_PAGINAS_OCR = 20  # ~3 s por página en la Pi
RASTER_TIMEOUT_S = 120
VERSION_ANYDOC = version("firecrawl-anydoc")


def convertir(datos: bytes, nombre: str = "") -> tuple[str, str]:
    """(markdown, conversor usado); ValueError con un mensaje legible si no se puede leer."""
    # Un CSV no tiene firma que reconocer: anydoc necesita que se le diga el formato.
    formato = "csv" if nombre.lower().endswith(".csv") else None
    try:
        return anydoc.to_markdown_bytes(datos, format=formato), "anydoc"
    except anydoc.NeedsOcrError:
        return _ocr_pdf(datos), "anydoc+tesseract"
    except anydoc.ConvertError as e:
        raise ValueError(str(e)) from e


def _ocr_pdf(datos: bytes) -> str:
    if not ocr.ocr_enabled():
        raise ValueError("scanned PDF: set OCR_UPLOADS=1 to read it")
    if shutil.which("pdftoppm") is None:
        raise ValueError("scanned PDF: `pdftoppm` (poppler-utils) is not installed")
    with tempfile.TemporaryDirectory() as tmp:
        carpeta = Path(tmp)
        (carpeta / "in.pdf").write_bytes(datos)
        try:
            subprocess.run(
                ["pdftoppm", "-r", "200", "-png", "-l", str(MAX_PAGINAS_OCR), "in.pdf", "p"],
                cwd=carpeta,
                capture_output=True,
                timeout=RASTER_TIMEOUT_S,
                check=True,
            )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
            raise ValueError("scanned PDF: could not render its pages") from e
        paginas = [ocr.extract_text(p) or "" for p in sorted(carpeta.glob("p-*.png"))]
    texto = "\n\n".join(p.strip() for p in paginas if p.strip())
    if not texto:
        raise ValueError("scanned PDF: no text recognised")
    return texto

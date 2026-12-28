"""Convierte un documento subido (PDF, docx, odt, epub, pptx, xlsx, csv...) a markdown.

Todo es local: `anydoc` lee el texto del archivo y nunca usa su OCR remoto. Un PDF
escaneado no trae texto; si OCR_UPLOADS está activo se rasteriza con `pdftoppm` y se pasa
por el tesseract que ya usan las imágenes. De un PDF se quitan además las cabeceras y pies
que se repiten de página en página.
"""

import logging
import re
import shutil
import subprocess
import tempfile
from collections import Counter
from importlib.metadata import version
from pathlib import Path

import anydoc

from app import ocr

logger = logging.getLogger(__name__)

MAX_IMPORT_BYTES = 20 * 1024 * 1024
MAX_PAGINAS_OCR = 20  # ~3 s por página en la Pi
RASTER_TIMEOUT_S = 120
TEXTO_TIMEOUT_S = 60
VERSION_ANYDOC = version("firecrawl-anydoc")

LINEAS_DE_BORDE = 2  # las que se miran arriba y abajo de cada página
MIN_PAGINAS_REPETIDA = 3
MIN_PROPORCION_REPETIDA = 0.5

_URL_DE_ENLACE_RE = re.compile(r"\]\([^()\s]*\)")
_NUMERO_FINAL_RE = re.compile(r"(\d{1,5})(?:\s?(?:/|de|of)\s?\d{1,5})?[^\w]{0,20}$")
_SUBRAYADO_RE = re.compile(r"</?u>")


def convertir(datos: bytes, nombre: str = "") -> tuple[str, str, list[dict]]:
    """(markdown, conversor usado, avisos); ValueError con un mensaje legible si no se lee."""
    # Un CSV no tiene firma que reconocer: anydoc necesita que se le diga el formato.
    formato = "csv" if nombre.lower().endswith(".csv") else None
    es_pdf = datos.startswith(b"%PDF-")
    try:
        markdown = anydoc.to_markdown_bytes(datos, format=formato)
    except anydoc.ConvertError as e:
        # Un PDF hecho solo de imágenes llega como UnsupportedError, no como NeedsOcrError.
        escaneado = isinstance(e, anydoc.NeedsOcrError) or (
            es_pdf and isinstance(e, anydoc.UnsupportedError)
        )
        if not escaneado:
            raise ValueError(str(e)) from e
        return _convertir_escaneado(datos)
    if not es_pdf:
        return markdown, "anydoc", []
    # anydoc marca el subrayado con HTML, que en markdown solo estorba.
    markdown = _SUBRAYADO_RE.sub("", markdown)
    markdown, quitadas = _quitar_repetidas(markdown, _paginas_pdf(datos))
    return markdown, "anydoc", _aviso_repetidas(quitadas)


def _convertir_escaneado(datos: bytes) -> tuple[str, str, list[dict]]:
    paginas = _ocr_pdf(datos)
    markdown, quitadas = _quitar_repetidas("\n\n".join(p for p in paginas if p), paginas)
    avisos = _aviso_repetidas(quitadas)
    total = len(_paginas_pdf(datos))
    if total > MAX_PAGINAS_OCR:
        avisos.append({"code": "ocr_truncated", "detail": f"{MAX_PAGINAS_OCR}/{total}"})
    return markdown, "anydoc+tesseract", avisos


def _aviso_repetidas(quitadas: list[str]) -> list[dict]:
    if not quitadas:
        return []
    # «Manual 1/9», «Manual 2/9»... son el mismo pie: basta con enseñar el primero.
    distintas: dict[str, str] = {}
    for linea in quitadas:
        separada = _separar_numero(linea)
        distintas.setdefault(separada[0] if separada else _solo_texto(linea), linea)
    return [{"code": "repeated_lines_removed", "detail": " · ".join(distintas.values())}]


def _paginas_pdf(datos: bytes) -> list[str]:
    """El texto de cada página; vacío si `pdftotext` falta o falla, y entonces no se limpia."""
    if shutil.which("pdftotext") is None:
        logger.warning("import: `pdftotext` (poppler-utils) is not installed")
        return []
    try:
        proceso = subprocess.run(
            ["pdftotext", "-layout", "-", "-"],
            input=datos,
            capture_output=True,
            timeout=TEXTO_TIMEOUT_S,
            check=True,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        logger.warning("import: pdftotext could not read the pages", exc_info=True)
        return []
    return proceso.stdout.decode("utf-8", "replace").split("\f")[:-1]


def _solo_texto(linea: str) -> str:
    return re.sub(r"[\W_]+", "", linea).lower()


def _separar_numero(linea: str) -> tuple[str, int] | None:
    """(texto, número) de una línea que acaba en número: «Pág. 7», «Manual 3/5»."""
    encontrado = _NUMERO_FINAL_RE.search(linea)
    if encontrado is None:
        return None
    return _solo_texto(linea[: encontrado.start()]), int(encontrado[1])


def _lineas_repetidas(paginas: list[str]) -> tuple[set[str], set[tuple[str, int]]]:
    """Las líneas de borde iguales en casi todas las páginas, y las que solo cambian de número.

    De las segundas se guarda la distancia entre su número y la página: solo cuentan si
    avanza con ella, así «Ejercicio 1» y «Ejercicio 2» no pasan por un pie de página.
    """
    iguales: Counter[str] = Counter()
    numeradas: Counter[tuple[str, int]] = Counter()
    for indice, pagina in enumerate(paginas):
        lineas = [linea for linea in pagina.splitlines() if linea.strip()]
        bordes = lineas[:LINEAS_DE_BORDE] + lineas[-LINEAS_DE_BORDE:]
        iguales.update({_solo_texto(linea) for linea in bordes} - {""})
        separadas = [_separar_numero(linea) for linea in bordes]
        numeradas.update({(s[0], s[1] - indice) for s in separadas if s is not None})
    minimo = max(MIN_PAGINAS_REPETIDA, len(paginas) * MIN_PROPORCION_REPETIDA)
    return (
        {texto for texto, veces in iguales.items() if veces >= minimo},
        {clave for clave, veces in numeradas.items() if veces >= minimo},
    )


def _quitar_repetidas(markdown: str, paginas: list[str]) -> tuple[str, list[str]]:
    """El markdown sin cabeceras ni pies repetidos, y las líneas que se quitaron.

    Ante la duda la línea se queda: nunca se quita un encabezado ni la cabecera de una tabla.
    """
    iguales, numeradas = _lineas_repetidas(paginas)
    if not iguales and not numeradas:
        return markdown, []

    def repetida(linea: str) -> bool:
        linea = _URL_DE_ENLACE_RE.sub("]", linea)
        if _solo_texto(linea) in iguales:
            return True
        separada = _separar_numero(linea)
        if separada is None:
            return False
        texto, numero = separada
        return any(
            texto == otro and 0 <= numero - distancia < len(paginas)
            for otro, distancia in numeradas
        )

    lineas = markdown.split("\n")
    quedan: list[str] = []
    quitadas: list[str] = []
    for linea, siguiente in zip(lineas, [*lineas[1:], ""], strict=True):
        protegida = linea.startswith("#") or siguiente.startswith("|---")
        if not protegida and repetida(linea):
            quitadas.append(re.sub(r"[|\s]+", " ", _URL_DE_ENLACE_RE.sub("]", linea)).strip())
        else:
            quedan.append(linea)
    if not quitadas:
        return markdown, []
    return re.sub(r"\n{3,}", "\n\n", "\n".join(quedan)).strip() + "\n", quitadas


def _ocr_pdf(datos: bytes) -> list[str]:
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
        paginas = [(ocr.extract_text(p) or "").strip() for p in sorted(carpeta.glob("p-*.png"))]
    if not any(paginas):
        raise ValueError("scanned PDF: no text recognised")
    return paginas

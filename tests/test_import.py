"""POST /api/import: documento -> markdown, sin guardar nada.

`anydoc` corre de verdad con un PDF de texto armado a mano; el rasterizado y tesseract
de un PDF escaneado se simulan.
"""

import pytest
from fastapi.testclient import TestClient

from app import importer


def _pdf(texto: str) -> bytes:
    contenido = f"BT /F1 14 Tf 72 720 Td ({texto}) Tj ET".encode()
    objetos = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R"
        b"/Resources<</Font<</F1 5 0 R>>>>>>",
        b"<</Length %d>>\nstream\n" % len(contenido) + contenido + b"\nendstream",
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    ]
    salida = b"%PDF-1.4\n"
    posiciones = []
    for i, objeto in enumerate(objetos, 1):
        posiciones.append(len(salida))
        salida += b"%d 0 obj\n" % i + objeto + b"\nendobj\n"
    xref = len(salida)
    salida += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objetos) + 1)
    for posicion in posiciones:
        salida += b"%010d 00000 n \n" % posicion
    return salida + b"trailer<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % (
        len(objetos) + 1,
        xref,
    )


@pytest.fixture()
def client(main_module):
    with TestClient(main_module.app) as c:
        r = c.post("/api/auth/register", json={"email": "u@test.com", "password": "password123"})
        assert r.status_code == 201
        yield c


def _importar(client, datos: bytes, nombre="manual.pdf"):
    return client.post("/api/import", files={"file": (nombre, datos, "application/pdf")})


def test_pdf_de_texto_devuelve_markdown_y_titulo(client):
    r = _importar(client, _pdf("Hola doction"))
    assert r.status_code == 200
    assert r.json()["title"] == "manual"
    assert "Hola doction" in r.json()["markdown"]


def test_no_guarda_ninguna_pagina(client):
    antes = client.get("/api/pages").json()
    _importar(client, _pdf("Hola doction"))
    assert client.get("/api/pages").json() == antes


def test_archivo_corrupto_da_422(client):
    r = _importar(client, b"%PDF-1.4 basura")
    assert r.status_code == 422
    assert "not a PDF" in r.json()["detail"]


def test_demasiado_grande_da_413(client, monkeypatch):
    monkeypatch.setattr(importer, "MAX_IMPORT_BYTES", 10)
    assert _importar(client, _pdf("Hola doction")).status_code == 413


def test_exige_sesion(main_module):
    with TestClient(main_module.app) as anonimo:
        assert _importar(anonimo, _pdf("x")).status_code == 401


def test_pdf_escaneado_sin_ocr_explica_como_activarlo(client, monkeypatch):
    monkeypatch.delenv("OCR_UPLOADS", raising=False)
    monkeypatch.setattr(importer.anydoc, "to_markdown_bytes", _necesita_ocr)
    r = _importar(client, _pdf("x"))
    assert r.status_code == 422
    assert "OCR_UPLOADS=1" in r.json()["detail"]


def test_pdf_escaneado_con_ocr_junta_el_texto_de_las_paginas(client, monkeypatch):
    monkeypatch.setenv("OCR_UPLOADS", "1")
    monkeypatch.setattr(importer.anydoc, "to_markdown_bytes", _necesita_ocr)
    monkeypatch.setattr(importer.shutil, "which", lambda nombre: "/usr/bin/" + nombre)

    def pdftoppm_falso(cmd, cwd, **kwargs):
        for numero in (1, 2):
            (cwd / f"p-{numero}.png").write_bytes(b"png")

    monkeypatch.setattr(importer.subprocess, "run", pdftoppm_falso)
    monkeypatch.setattr(importer.ocr, "extract_text", lambda ruta: f"texto de {ruta.name}")
    r = _importar(client, _pdf("x"))
    assert r.status_code == 200
    assert r.json()["markdown"] == "texto de p-1.png\n\ntexto de p-2.png"


def _necesita_ocr(*args, **kwargs):
    raise importer.anydoc.NeedsOcrError("needs ocr")

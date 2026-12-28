"""POST /api/import: documento -> markdown, sin crear páginas, y el origen que conserva la página.

`anydoc` corre de verdad con un PDF de texto armado a mano; el rasterizado y tesseract
de un PDF escaneado se simulan.
"""

import hashlib

import pytest
from fastapi.testclient import TestClient

from app import db, importer
from tests.helpers import get_token, mcp_call, tool_data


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


@pytest.mark.parametrize("nombre", ["puertos.csv", "PUERTOS.CSV"])
def test_csv_devuelve_una_tabla(client, nombre):
    r = _importar(client, "año;puerto\n2026;5060\n".encode(), nombre)
    assert r.status_code == 200
    assert "| año | puerto |" in r.json()["markdown"]
    assert "| 2026 | 5060 |" in r.json()["markdown"]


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
    monkeypatch.setattr(importer, "_paginas_pdf", lambda datos: ["", ""])
    r = _importar(client, _pdf("x"))
    assert r.status_code == 200
    assert r.json()["markdown"] == "texto de p-1.png\n\ntexto de p-2.png"


def _necesita_ocr(*args, **kwargs):
    raise importer.anydoc.NeedsOcrError("needs ocr")


def _con_paginas(monkeypatch, markdown: str, paginas: list[str]):
    """anydoc devuelve `markdown` y pdftotext las `paginas`, sin ejecutar ninguno."""
    monkeypatch.setattr(importer.anydoc, "to_markdown_bytes", lambda *a, **k: markdown)
    monkeypatch.setattr(importer, "_paginas_pdf", lambda datos: paginas)
    return importer.convertir(b"%PDF-1.4")


def test_quita_pies_numerados_y_cabeceras_iguales(monkeypatch):
    paginas = [f"ACME S.A.\ntexto {n * 7}\nhttps://acme.test {n}/4\n" for n in range(1, 5)]
    markdown = "\n\n".join(
        f"ACME S.A.\n\ntexto {n * 7}\n\n[https://acme.test](https://acme.test) {n}/4"
        for n in range(1, 5)
    )
    texto, _, avisos = _con_paginas(monkeypatch, markdown, paginas)
    assert texto == "texto 7\n\ntexto 14\n\ntexto 21\n\ntexto 28\n"
    assert [a["code"] for a in avisos] == ["repeated_lines_removed"]
    assert avisos[0]["detail"] == "ACME S.A. · [https://acme.test] 1/4"


def test_conserva_lo_que_solo_parece_un_pie(monkeypatch):
    # El número no avanza con la página; el título y la cabecera de tabla están protegidos.
    paginas = [f"Informe\nEjercicio {n}\nPuerto Uso\n" for n in (1, 1, 2, 5, 9)]
    markdown = "# Informe\n\nEjercicio 1\n\nEjercicio 2\n\n|Puerto|Uso|\n|---|---|\n|5060|SIP|\n"
    assert _con_paginas(monkeypatch, markdown, paginas) == (markdown, "anydoc", [])


def test_un_pdf_de_dos_paginas_no_se_toca(monkeypatch):
    markdown = "Pie 1\n\nPie 2"
    assert _con_paginas(monkeypatch, markdown, ["Pie 1", "Pie 2"])[0] == markdown


def test_sin_pdftotext_se_importa_sin_limpiar(client, monkeypatch):
    monkeypatch.setattr(importer.shutil, "which", lambda nombre: None)
    r = _importar(client, _pdf("Hola doction"))
    assert r.status_code == 200
    assert r.json()["warnings"] == []


def test_un_pdf_solo_de_imagenes_tambien_va_al_ocr(monkeypatch):
    def solo_imagenes(*args, **kwargs):
        raise importer.anydoc.UnsupportedError("PDF has no extractable text")

    monkeypatch.setattr(importer.anydoc, "to_markdown_bytes", solo_imagenes)
    monkeypatch.setattr(importer, "_ocr_pdf", lambda datos: ["uno", "", "dos"])
    monkeypatch.setattr(importer, "_paginas_pdf", lambda datos: [""] * 62)
    texto, conversor, avisos = importer.convertir(b"%PDF-1.4")
    assert (texto, conversor) == ("uno\n\ndos", "anydoc+tesseract")
    assert avisos == [{"code": "ocr_truncated", "detail": "20/62"}]
    with pytest.raises(ValueError):
        importer.convertir(b"otra cosa")


def _procedencia(client, slug):
    token = get_token(client)
    return tool_data(mcp_call(client, token, "get_provenance", {"slug": slug}))


def test_la_pagina_conserva_el_hash_del_documento(client):
    datos = _pdf("Hola doction")
    importado = _importar(client, datos, "carpeta/manual.pdf").json()
    assert importado["existing_pages"] == []
    cuerpo = {
        "title": "Manual",
        "content": importado["markdown"],
        "source_documents": [importado["source_document_id"]],
    }
    slug = client.post("/api/pages", json=cuerpo).json()["slug"]
    client.put(f"/api/pages/{slug}", json={"content": "Editado"})

    origen = _procedencia(client, slug)["origins"][0]
    assert origen["sha256"] == hashlib.sha256(datos).hexdigest()
    assert (origen["filename"], origen["size"]) == ("manual.pdf", len(datos))
    assert (origen["converter"], origen["revision"]) == ("anydoc", 1)
    assert origen["actor_kind"] == "human" and origen["converter_version"]
    vista = client.get(f"/api/pages/{slug}/view").json()
    assert vista["origins"][0]["sha256"] == origen["sha256"]

    repetido = _importar(client, datos, "copia.pdf").json()
    assert repetido["existing_pages"] == [{"slug": slug, "title": "Manual"}]


def test_editar_una_pagina_puede_sumar_otro_documento(client):
    slug = client.post("/api/pages", json={"title": "Notas", "content": "x"}).json()["slug"]
    documento = _importar(client, _pdf("Otro")).json()["source_document_id"]
    cambio = {"content": "x y", "source_documents": [documento, documento]}
    for _ in range(2):
        assert client.put(f"/api/pages/{slug}", json=cambio).status_code == 200
    origenes = _procedencia(client, slug)["origins"]
    assert [(o["id"], o["revision"]) for o in origenes] == [(documento, 2)]


def test_un_documento_de_otro_workspace_no_se_puede_usar(client):
    documento = _importar(client, _pdf("Privado")).json()["source_document_id"]
    otro = client.post("/api/workspaces", json={"name": "Otro"}).json()["slug"]
    cuerpo = {"title": "Robo", "content": "x", "source_documents": [documento]}
    assert client.post(f"/api/pages?ws={otro}", json=cuerpo).status_code == 400
    paginas = client.get(f"/api/pages?ws={otro}").json()
    assert "robo" not in [p["slug"] for p in paginas]


def test_borrar_el_workspace_limpia_el_origen(client):
    otro = client.post("/api/workspaces", json={"name": "Otro"}).json()["slug"]
    archivo = {"file": ("m.pdf", _pdf("x"), "application/pdf")}
    importado = client.post(f"/api/import?ws={otro}", files=archivo).json()
    cuerpo = {"title": "M", "content": "x", "source_documents": [importado["source_document_id"]]}
    assert client.post(f"/api/pages?ws={otro}", json=cuerpo).status_code == 201
    usuario = db.get_user_by_email("u@test.com").id
    assert db.delete_workspace(usuario, otro)
    with db.connect() as conn:
        assert not conn.execute("SELECT 1 FROM source_documents").fetchall()
        assert not conn.execute("SELECT 1 FROM page_origins").fetchall()

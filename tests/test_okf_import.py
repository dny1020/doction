"""Importing an OKF bundle: untouched on the way back, and nothing written when it is wrong."""

import hashlib
import io
import json
import stat
import zipfile

import pytest

from app import db, okf_import
from tests.helpers import get_token, mcp_call, tool_data

PEDIDOS = b"""---
type: BigQuery Table   # comentario
title: Customer Orders
tags: [sales, orders]
x-acme: { nested: { a: 010, b: 1.10 } }
generated: { by: agent/1, at: "2026-05-28T14:30:00Z" }
verified: { by: "human:ana", at: "2026-06-01T00:00:00Z" }
status: rara
---
# Schema\r
\r
Ver [clientes](customers.md) y [[customers]].   \r
"""
ARCHIVOS = {
    "index.md": b'---\nokf_version: "0.3"\ntitle: Acme\n---\n\n# T\n\n* [x](tables.md)\n',
    "log.md": b"# Log\n\n## 2026-05-22\n* **Update**: algo\n",
    "README.md": b"Sin metadatos\n",
    "tables.md": b"---\ntype: Dataset\n---\n",
    "tables/index.md": b"# Tables\n",
    "tables/orders.md": PEDIDOS,
    "tables/customers.md": "---\ntype: Tabla\ntitle: Ñandú\n---\nsin salto final".encode(),
    "references/check.py": b"raise SystemExit('nunca')\n",
    "con espacio/a b.bin": bytes(range(256)),
}


@pytest.fixture()
def jwt(client):
    return get_token(client)


def _zip(archivos, raiz="acme/"):
    salida = io.BytesIO()
    with zipfile.ZipFile(salida, "w") as z:
        for nombre, datos in archivos.items():
            z.writestr(raiz + nombre, datos)
    return salida.getvalue()


def _importar(client, raw, **campos):
    return client.post("/api/okf/import", files={"file": ("b.zip", raw)}, data=campos)


def _exportar(client, slug):
    r = client.get(f"/api/workspaces/{slug}/okf")
    assert r.status_code == 200, r.text
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        return {n.removeprefix(slug + "/"): z.read(n) for n in z.namelist()}


def _sin_informe(archivos):
    return {n: d for n, d in archivos.items() if n != "doction-export.json"}


def _workspaces():
    with db.connect() as conn:
        return conn.execute("SELECT count(*) AS n FROM workspaces").fetchone()["n"]


@pytest.mark.parametrize("raiz", ["", "acme/"])
def test_an_untouched_bundle_comes_back_byte_for_byte(client, jwt, raiz):
    r = _importar(client, _zip(ARCHIVOS, raiz))
    assert r.status_code == 201, r.text
    datos = r.json()
    assert (datos["slug"], datos["pages"], datos["files"]) == ("acme", 3, 6)
    assert [a["path"] for a in datos["warnings"]] == ["README.md"]
    assert _sin_informe(_exportar(client, "acme")) == ARCHIVOS


def test_pages_get_slugs_titles_and_parents(client, jwt):
    _importar(client, _zip(ARCHIVOS), name="Otro nombre")
    paginas = {p["slug"]: p for p in client.get("/api/pages?ws=otro-nombre").json()}
    assert set(paginas) == {"tables", "tables-orders", "tables-customers"}
    assert paginas["tables-customers"]["title"] == "Ñandú"
    with db.connect() as conn:
        filas = conn.execute(
            "SELECT h.slug FROM pages h JOIN pages p ON p.id = h.parent_id WHERE p.slug = 'tables'"
        ).fetchall()
    assert sorted(f["slug"] for f in filas) == ["tables-customers", "tables-orders"]


def test_a_claimed_review_gives_no_trust(client, jwt):
    _importar(client, _zip(ARCHIVOS))
    vista = client.get("/api/pages/tables-orders/view?ws=acme").json()
    assert (vista["trust"]["tier"], vista["trust"]["basis"]) == ("unverified", "declared")


def test_editing_one_page_leaves_the_others_and_its_own_metadata(client, jwt):
    _importar(client, _zip(ARCHIVOS))
    url = "/api/pages/tables-orders?ws=acme"
    contenido = client.get(url).json()["content"]
    assert client.put(url, json={"content": contenido + "Más\n"}).status_code == 200
    salida = _sin_informe(_exportar(client, "acme"))
    assert {n for n in ARCHIVOS if salida[n] != ARCHIVOS[n]} == {"tables/orders.md"}
    editada = salida["tables/orders.md"].decode()
    assert "x-acme: { nested: { a: 010, b: 1.10 } }" in editada
    assert "type: BigQuery Table   # comentario" in editada
    assert "\nverified:" not in editada and "human:ana" in editada.split("x-doction-declared")[1]


def test_a_check_made_here_is_added_to_the_ones_it_brought(client, jwt):
    _importar(client, _zip(ARCHIVOS))
    argumentos = {"workspace": "acme", "slug": "tables-orders", "expected_revision": 1}
    tool_data(mcp_call(client, jwt, "verify_knowledge", argumentos))
    pagina = _exportar(client, "acme")["tables/orders.md"].decode()
    verificada = next(x for x in pagina.splitlines() if x.startswith("verified:"))
    assert "human:ana" in verificada and "process:user-1" in verificada
    assert "generated: { by: agent/1" in pagina


def test_new_pages_find_a_free_path_and_are_reported(client, jwt):
    _importar(client, _zip(ARCHIVOS))
    cuerpo = {"title": "README", "content": "x", "slug": "orders", "parent_slug": "tables"}
    assert client.post("/api/pages?ws=acme", json=cuerpo).status_code == 201
    salida = _exportar(client, "acme")
    assert salida["tables/orders.md"] == PEDIDOS
    assert "tables/orders-page.md" in salida and salida["index.md"] == ARCHIVOS["index.md"]
    informe = json.loads(salida["doction-export.json"])
    assert informe["pages_not_in_index"] == ["tables/orders-page.md"]


def test_a_doction_workspace_survives_the_round_trip(client, jwt):
    imagen = b"\x89PNG\r\n\x1a\n" + b"0" * 20
    url = client.post("/api/uploads", files={"file": ("a.png", imagen, "image/png")}).json()["url"]
    base = {"title": "Index", "content": f"---\ntype: Service\n---\n![]({url})"}
    client.post("/api/pages", json=base).raise_for_status()
    relacion = {"kind": "depends_on", "target": "index", "evidence": "Lo dice el runbook"}
    hija = {"title": "Hija", "content": "[[index]]", "parent_slug": "index"}
    client.post("/api/pages", json={**hija, "relations": [relacion]}).raise_for_status()
    client.post("/api/pages/hija/rename", json={"slug": "nieta"}).raise_for_status()
    (db.data_dir() / url.lstrip("/")).unlink()
    primera = _exportar(client, "personal")
    raw = client.get("/api/workspaces/personal/okf").content
    (db.data_dir() / url.lstrip("/")).unlink(missing_ok=True)

    datos = _importar(client, raw, name="Copia").json()
    assert (datos["relations"], datos["errors"]) == (1, [])
    with db.connect() as conn:
        fila = conn.execute(
            "SELECT s.slug AS origen, t.slug AS destino, r.kind, r.evidence "
            "FROM knowledge_relations r JOIN pages s ON s.id = r.source_id "
            "JOIN pages t ON t.id = r.target_id JOIN workspaces w ON w.id = s.workspace_id "
            "WHERE w.slug = 'copia'"
        ).fetchone()
    assert dict(fila) == {
        "origen": "nieta",
        "destino": "index",
        "kind": "depends_on",
        "evidence": "Lo dice el runbook",
    }
    assert client.get("/api/pages/hija?ws=copia").json()["slug"] in ("hija", "nieta")
    assert _sin_informe(_exportar(client, "copia")) == _sin_informe(primera)


def test_images_are_restored_only_under_their_own_hash(client, jwt):
    imagen = b"\x89PNG\r\n\x1a\n" + b"1" * 20
    buena = hashlib.sha256(imagen).hexdigest()[:32] + ".png"
    falsa = "a" * 32 + ".png"
    pagina = f"---\ntype: X\n---\n![](/uploads/{buena}) ![](/uploads/{falsa})".encode()
    archivos = {"p.md": pagina, f"uploads/{buena}": imagen, f"uploads/{falsa}": imagen}
    datos = _importar(client, _zip(archivos)).json()
    assert (datos["images"], datos["files"]) == (1, 1)
    assert client.get(f"/uploads/{buena}").content == imagen
    assert client.get(f"/uploads/{falsa}").status_code == 404
    assert _sin_informe(_exportar(client, datos["slug"])) == archivos


def test_a_dry_run_writes_nothing(client, jwt):
    antes = _workspaces()
    r = _importar(client, _zip(ARCHIVOS), dry_run="true")
    assert (r.status_code, r.json()["slug"], r.json()["pages"]) == (200, None, 3)
    assert r.json()["title"] == "Acme"
    r = _importar(client, _zip({"a.md": b"---\ntype: [\n---\n"}), dry_run="true")
    assert r.status_code == 200 and r.json()["errors"][0]["path"] == "a.md"
    assert _workspaces() == antes


@pytest.mark.parametrize(
    "archivos",
    [
        {"a.md": b"---\ntype: X\ntype: Y\n---\n"},
        {"a.md": b"---\ntype: X\nb: &x [1]\nc: *x\n---\n"},
        {"a.md": b"---\ntype: X\nsin cierre"},
        {"a.md": b"---\ntype: X\n---\n\xff"},
        {"a.md": b"---\ntype: X\n---\n\x00"},
        {"a.md": b"---\ntype: X\n---\n", "sub/index.md": b"---\na: b\n---\n"},
        {"a.md": b"---\ntype: X\n---\n", "log.md": b"## ayer\n"},
        {"a.md": b"sin tipo"},
        {"../a.md": b"---\ntype: X\n---\n"},
        {"b/../../a.md": b"---\ntype: X\n---\n"},
        {"b\\a.md": b"---\ntype: X\n---\n"},
    ],
)
def test_a_wrong_bundle_creates_nothing(client, jwt, archivos):
    antes = _workspaces()
    assert _importar(client, _zip(archivos, "")).status_code == 400
    assert _workspaces() == antes


def test_hostile_archives_are_rejected(client, jwt, monkeypatch):
    enlace = zipfile.ZipInfo("a.md")
    enlace.external_attr = (stat.S_IFLNK | 0o777) << 16
    salida = io.BytesIO()
    with zipfile.ZipFile(salida, "w") as z:
        z.writestr(enlace, "/etc/passwd")
    assert "Symbolic" in _importar(client, salida.getvalue()).json()["detail"]
    assert _importar(client, b"no es un zip").status_code == 400
    raw = _zip(ARCHIVOS)
    roto = raw.replace(b"sin salto final", b"sin salto FINAL")
    assert _importar(client, roto).status_code == 400
    monkeypatch.setattr(okf_import, "MAX_FILES", 2)
    assert "Too many files" in _importar(client, raw).json()["detail"]


def test_a_failure_halfway_leaves_no_workspace(client, jwt, monkeypatch):
    def falla(*args):
        raise ValueError("a medias")

    antes = _workspaces()
    monkeypatch.setattr(okf_import, "_insert_relations", falla)
    assert _importar(client, _zip(ARCHIVOS)).status_code == 400
    assert _workspaces() == antes


def test_restricted_tokens_cannot_import(client, jwt):
    politica = {"grants": [{"workspace": "personal", "actions": ["read", "create"]}]}
    token = client.post("/api/tokens", json={"name": "t", "policy": politica}).json()["token"]
    r = client.post(
        "/api/okf/import",
        files={"file": ("b.zip", _zip(ARCHIVOS))},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 403


def test_links_between_imported_pages_open_and_count_as_references(client, jwt):
    _importar(client, _zip(ARCHIVOS))
    vista = client.get("/api/pages/tables-orders/view?ws=acme").json()
    assert vista["links"] == {"customers.md": "tables-customers"}
    destino = client.get("/api/pages/tables-customers/view?ws=acme").json()
    assert [b["slug"] for b in destino["backlinks"]] == ["tables-orders"]
    partes = destino["backlinks"][0]["context"]
    assert [p["text"] for p in partes if p["match"]] == ["clientes"]
    grafo = client.get("/api/graph?ws=acme").json()
    assert {"tables-orders", "tables-customers"} <= {n["slug"] for n in grafo["nodes"]}

    client.post("/api/pages/tables-customers/rename?ws=acme", json={"slug": "clientes"})
    vista = client.get("/api/pages/tables-orders/view?ws=acme").json()
    assert vista["links"] == {"customers.md": "clientes"}
    assert _exportar(client, "acme")["tables/orders.md"] == PEDIDOS
    client.delete("/api/pages/clientes?ws=acme")
    vista = client.get("/api/pages/tables-orders/view?ws=acme").json()
    assert vista["links"] == {"customers.md": None}


def test_native_pages_do_not_resolve_file_links(client, jwt):
    slug = client.post("/api/pages", json={"title": "N", "content": "[a](b.md)"}).json()["slug"]
    assert client.get(f"/api/pages/{slug}/view").json()["links"] == {}

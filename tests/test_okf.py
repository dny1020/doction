"""The OKF 0.3 bundle: valid for other tools, and honest about what it leaves out."""

import io
import json
import re
import zipfile

import pytest
import yaml

from app import db, okf
from tests.helpers import get_token, mcp_call, tool_data


@pytest.fixture()
def jwt(client):
    return get_token(client)


def _crear(client, titulo, contenido="Texto", **extra):
    cuerpo = {"title": titulo, "content": contenido, **extra}
    r = client.post("/api/pages", json=cuerpo)
    assert r.status_code == 201, r.text
    return r.json()["slug"]


def _bundle(client):
    r = client.get("/api/workspaces/personal/okf")
    assert r.status_code == 200, r.text
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        return {n.removeprefix("personal/"): z.read(n) for n in z.namelist()}


def _leer(archivos, ruta):
    texto = archivos[ruta].decode()
    assert texto.startswith("---\n")
    bloque, _, cuerpo = texto[4:].partition("\n---\n")
    return yaml.safe_load(bloque), cuerpo


def _informe(archivos):
    return json.loads(archivos[okf.REPORT_NAME])


def test_every_page_is_a_concept_and_the_index_lists_it(client, jwt):
    _crear(client, "Kamailio", "---\ntype: Service\ndescription: Proxy SIP\n---\nHola")
    _crear(client, "Nota [1]", "Sin tipo")
    archivos = _bundle(client)
    paginas = [n for n in archivos if n.endswith(".md") and n != "index.md"]
    assert len(paginas) == len(client.get("/api/pages").json())
    for ruta in paginas:
        front, _ = _leer(archivos, ruta)
        assert isinstance(front["type"], str) and front["type"]
        assert front["generated"]["by"] and front["title"]
    front, cuerpo = _leer(archivos, "index.md")
    assert front["okf_version"] == "0.3"
    assert "* [Kamailio](kamailio.md) - Proxy SIP" in cuerpo
    assert "* [Nota \\[1\\]](nota-1.md)" in cuerpo
    front, _ = _leer(archivos, "nota-1.md")
    assert front["type"] == "Document" and front["x-doction-untyped"] is True


def test_hierarchy_becomes_folders_and_reserved_names_are_avoided(client, jwt):
    padre = _crear(client, "Index", "Ver [[log]]")
    _crear(client, "Log", "Volver a [[index|la portada]]", parent_slug=padre)
    _crear(client, "Index page")
    archivos = _bundle(client)
    front, cuerpo = _leer(archivos, "index-page.md")
    assert front["x-doction-slug"] == "index"
    assert cuerpo == "Ver [log](index-page/log-page.md)"
    _, cuerpo = _leer(archivos, "index-page/log-page.md")
    assert cuerpo == "Volver a [la portada](../index-page.md)"
    assert _leer(archivos, "index-page-page.md")[0]["x-doction-slug"] == "index-page"


def test_wikilinks_become_links_except_in_code_or_without_a_page(client, jwt):
    _crear(client, "Destino")
    codigo = "```\n[[destino]]\n```\n~~~\n[[destino]]\n~~~\n`[[destino]]`\n"
    tabla = "| a |\n|---|\n| [[destino\\|ir]] |\n"
    _crear(
        client,
        "Origen",
        f"[[Destino]], [[destino#Cómo volver|vuelve]] y [[no existe]]\n{codigo}{tabla}",
    )
    archivos = _bundle(client)
    _, cuerpo = _leer(archivos, "origen.md")
    esperado = f"[Destino](destino.md), [vuelve](destino.md#como-volver) y [[no existe]]\n{codigo}"
    assert cuerpo == esperado + "| a |\n|---|\n| [ir](destino.md) |\n"
    assert {"page": "origen.md", "target": "no existe"} in _informe(archivos)["links_without_page"]


def test_renamed_pages_keep_their_links_and_aliases(client, jwt):
    _crear(client, "Viejo")
    _crear(client, "Origen", "[[viejo]]")
    assert client.post("/api/pages/viejo/rename", json={"slug": "nuevo"}).status_code == 200
    archivos = _bundle(client)
    assert _leer(archivos, "origen.md")[1] == "[viejo](nuevo.md)"
    assert _leer(archivos, "nuevo.md")[0]["x-doction-aliases"] == ["viejo"]


def test_unknown_metadata_keeps_its_lines(client, jwt):
    bloque = "x-acme: { a: 1 }   # nota\nport: 010\nversion: 1.10\nruta:\n  - uno\n  - dos: no"
    _crear(client, "Página", f"---\n{bloque}\ntags: sip, voz\ntype: Service\n---\nTexto #extra")
    archivos = _bundle(client)
    assert bloque in archivos["pagina.md"].decode()
    front, _ = _leer(archivos, "pagina.md")
    assert front["tags"] == ["sip", "voz", "extra"]
    assert _informe(archivos)["metadata_rewritten"] == []


@pytest.mark.parametrize(
    "bloque",
    [
        "title: a: b\ntype: Service",
        "{type: Service, extra: 1}",
        "type: Service\nextra: 1\nmapa: {a: 1, a: 2}",
        "type: Service\nextra: !raro 1",
        'type: Service\nextra: "\x7f 😀 \u2028"',
    ],
)
def test_unusual_metadata_still_exports_as_valid_yaml(client, jwt, bloque):
    _crear(client, "Rara", f"---\n{bloque}\n---\nTexto")
    archivos = _bundle(client)
    front, cuerpo = _leer(archivos, "rara.md")
    assert front["type"] == "Service" and front["title"] == "Rara"
    assert cuerpo == "Texto"


def test_states_and_replacements(client, jwt):
    _crear(client, "Vieja", "---\ntype: Service\nstatus: superseded\n---\nx")
    _crear(client, "Activa", "---\nstatus: active\n---\nx")
    relacion = {"kind": "supersedes", "target": "vieja", "evidence": "ADR 7"}
    _crear(client, "Nueva", "---\ntype: Service\n---\nx", relations=[relacion])
    _crear(client, "Copia", "x", relations=[{"kind": "derived_from", "target": "nueva"}])
    archivos = _bundle(client)
    front, _ = _leer(archivos, "vieja.md")
    assert (front["status"], front["superseded_by"]) == ("deprecated", "/nueva.md")
    assert front["x-doction-status"] == "superseded"
    assert _leer(archivos, "activa.md")[0]["status"] == "stable"
    guardada = _leer(archivos, "nueva.md")[0]["x-doction-relations"][0]
    assert (guardada["kind"], guardada["target"]) == ("supersedes", "/vieja.md")
    assert guardada["evidence"] == "ADR 7"
    assert _leer(archivos, "copia.md")[0]["sources"] == [{"resource": "/nueva.md"}]


def test_derivations_are_added_to_the_declared_sources(client, jwt):
    _crear(client, "Base")
    fuente = "sources:\n  - id: rfc\n    resource: https://example.com/rfc\n    usage_count: 5"
    relacion = [{"kind": "derived_from", "target": "base"}]
    _crear(client, "Hija", f"---\n{fuente}\n---\nx[^rfc]", relations=relacion)
    fuentes = _leer(_bundle(client), "hija.md")[0]["sources"]
    assert fuentes == [
        {"id": "rfc", "resource": "https://example.com/rfc", "usage_count": 5},
        {"resource": "/base.md"},
    ]


def test_only_checks_seen_by_the_server_are_exported_as_verified(client, jwt):
    falso = '---\nverified: { by: "human:jefa", at: "2099-01-01T00:00:00Z" }\n---\nTexto'
    slug = _crear(client, "Revisable", falso)
    archivos = _bundle(client)
    front, _ = _leer(archivos, "revisable.md")
    assert "verified" not in front
    assert front["x-doction-declared"]["verified"]["by"] == "human:jefa"
    assert _informe(archivos)["review_claims_moved"] == ["revisable.md"]

    client.post(
        "/api/knowledge/verify_knowledge", json={"slug": slug, "expected_revision": 1}
    ).raise_for_status()
    tool_data(mcp_call(client, jwt, "verify_knowledge", {"slug": slug, "expected_revision": 1}))
    front, _ = _leer(_bundle(client), "revisable.md")
    assert [v["by"] for v in front["verified"]] == ["human:user-1", "process:user-1"]
    assert front["generated"]["by"] == "human:user-1"
    assert front["generated"]["at"] <= front["verified"][0]["at"]

    client.put(f"/api/pages/{slug}", json={"content": "Otro texto"})
    assert "verified" not in _leer(_bundle(client), "revisable.md")[0]


def test_images_travel_and_missing_ones_are_reported(client, jwt):
    imagen = b"\x89PNG\r\n\x1a\n" + b"0" * 20
    subida = client.post("/api/uploads", files={"file": ("a.png", imagen, "image/png")})
    url = subida.json()["url"]
    perdida = "0" * 32 + ".png"
    _crear(client, "Con foto", f"![]({url}) ![](/uploads/{perdida})")
    archivos = _bundle(client)
    assert archivos[url.lstrip("/")] == imagen
    assert _informe(archivos)["images_missing"] == [perdida]


def test_no_email_and_no_deleted_page_leaves_the_server(client, jwt):
    _crear(client, "Borrada", "secreto")
    _crear(client, "Hija", "Ver [[borrada]]", parent_slug="borrada")
    client.delete("/api/pages/borrada")
    archivos = _bundle(client)
    todo = b"\n".join(archivos.values())
    assert b"u@test.com" not in todo and b"secreto" not in todo
    assert not [n for n in archivos if "borrada" in n]
    assert any(re.fullmatch(r"(.+/)?hija\.md", n) for n in archivos)


def test_export_needs_membership_and_an_unrestricted_token(client, jwt):
    assert client.get("/api/workspaces/nope/okf").status_code == 404
    politica = {"grants": [{"workspace": "personal", "actions": ["read"]}]}
    token = client.post("/api/tokens", json={"name": "t", "policy": politica}).json()["token"]
    cabecera = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/workspaces/personal/okf", headers=cabecera).status_code == 403


def test_exporting_changes_nothing(client, jwt):
    _crear(client, "Página", "[[otra]]")
    consulta = "SELECT id, content, revision, updated_at FROM pages ORDER BY id"
    with db.connect() as conn:
        antes = conn.execute(consulta).fetchall()
    _bundle(client)
    with db.connect() as conn:
        assert conn.execute(consulta).fetchall() == antes

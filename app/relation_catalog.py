"""One vocabulary for stored relations, MCP and human interfaces."""

CATALOG = {
    "belongs_to": ("Belongs to", "Pertenece a"),
    "affects": ("Affects", "Afecta a"),
    "derived_from": ("Derived from", "Se fundamenta en"),
    "supersedes": ("Supersedes", "Sustituye a"),
    "decided_by": ("Decided by", "Decidido por"),
    "related_to": ("Related to", "Relacionado con"),
    "depends_on": ("Depends on", "Depende de"),
    "applies_to": ("Applies to", "Se aplica a"),
    "implements": ("Implements", "Implementa"),
}


def catalogue():
    return [{"kind": k, "labels": {"en": v[0], "es": v[1]}} for k, v in CATALOG.items()]

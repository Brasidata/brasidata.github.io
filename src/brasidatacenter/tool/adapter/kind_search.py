"""Looks a term up in what the ontologies call things: the kinds of the AECO taxonomy and the classes of IFC4.

A kind (a wall, a diaphragm wall, a floor trap) has a name in each language (``skos:prefLabel``), other names it is
known by (``skos:altLabel``) and, when the ontologies bind it to an IFC class (``domain/aeco/representation/bsi_ifc.ttl``),
the class it is in IFC, the predefined type when the binding names one, the material names it requires (as a fallback when the predefined type is not decided, when the binding says so) and the property
criteria (an expected value, or values the property must not have). A person types the word they know, in any language,
with or without accents or capitals: this finds the kinds that word names and the IFC classes it leads to.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from typing import Any

from rdflib import BNode, Graph, Namespace, URIRef
from rdflib.namespace import OWL, RDF, RDFS, SKOS

from brasidatacenter.resources import ontology_path
from brasidatacenter.tool.adapter import ontology_cache
from brasidatacenter.tool.adapter.class_definition import class_names, is_kind_of

_KINDS: tuple[str, ...] = ("domain", "aeco", "taxonomy", "kind.ttl")
_PLURALS: tuple[str, ...] = ("domain", "aeco", "taxonomy", "kind_plural.ttl")
_TRANSLATIONS: tuple[str, ...] = ("domain", "aeco", "taxonomy", "kind_translation.ttl")
_BINDINGS: tuple[str, ...] = ("domain", "aeco", "representation", "bsi_ifc.ttl")
_AECO = Namespace("http://datacenter.app.br/ontology/domain/aeco/core/schema.ttl#")
_IFC4 = "https://standards.buildingsmart.org/IFC/DEV/IFC4/FINAL/OWL#"

#: How well a name must match to be shown, by what it is: the whole name, the start of it, whole words of it, the start of a word of it.
_EXACT, _START, _WORDS, _PART = 100, 80, 60, 40
#: A name the kind is known by besides its own counts less.
_ALTERNATIVE = 10


def _fold(text: str) -> str:
    """The text in lower case and without accents, so that ``Parede``, ``PAREDE`` and ``párêde`` are one word."""
    decomposed = unicodedata.normalize("NFD", text.casefold())
    return "".join(character for character in decomposed if not unicodedata.combining(character))


def _compact(folded: str) -> str:
    return re.sub(r"[^0-9a-z]", "", folded)


def _local(node: Any) -> str:
    return str(node).rsplit("#", 1)[-1]


def _one(graph: Graph, subject: Any, predicate: Any, label: str) -> Any:
    """The single value of the predicate, or None when it has none.

    Raises:
        ValueError: the predicate has more than one value.
    """
    values = list(graph.objects(subject, predicate))
    if len(values) > 1:
        raise ValueError(f"{label} has {len(values)} values.")
    return values[0] if values else None


def _property_criterion(graph: Graph, binding: Any, value: Any) -> dict[str, Any]:
    """
    The property criterion the binding states: the property, and either the value it must have or the values it must not.

    Raises:
        ValueError: the criterion is not a node, names no property, or has both an expected value and forbidden values, or neither.
    """
    if not isinstance(value, BNode):
        raise ValueError(
            f"The property criterion of {_local(binding)} must be a node with the property name and either an expected value or forbidden values."
        )
    name_value = _one(graph, value, _AECO.ifcPropertyName, f"The property name of {_local(binding)}")
    if name_value is None or not str(name_value).strip():
        raise ValueError(f"The property criterion of {_local(binding)} has no property name.")
    name = str(name_value).strip()
    if name.count(".") != 1 or name.startswith(".") or name.endswith("."):
        raise ValueError(
            f"The property criterion {name} of {_local(binding)} must be the property set, a dot and the property."
        )
    equals_value = _one(graph, value, _AECO.ifcPropertyEquals, f"The expected value of {name} on {_local(binding)}")
    forbidden = sorted(str(item) for item in set(graph.objects(value, _AECO.ifcPropertyForbidden)))
    has_equals = equals_value is not None
    has_forbidden = bool(forbidden)
    if has_equals == has_forbidden:
        raise ValueError(
            f"The property criterion {name} of {_local(binding)} must have either an expected value or forbidden values."
        )
    return {
        "name": name,
        "equals": None if not has_equals else str(equals_value),
        "forbidden": None if not has_forbidden else forbidden,
    }


@lru_cache(maxsize=1)
def _kinds() -> list[dict[str, Any]]:
    """
    Each kind of the taxonomy: its identifier, its names by language, the others it is known by (``others``, every one, and
    ``alternatives``, the ones written in a language, by language: the plurals of the names among them), the names the
    supplements give (``kind_plural.ttl``, ``kind_translation.ttl``), its definitions.
    """
    graph: Graph = ontology_cache.parsed(ontology_path(*_KINDS))
    supplements: list[Graph] = [ontology_cache.parsed(ontology_path(*path)) for path in (_PLURALS, _TRANSLATIONS)]
    kinds: list[dict[str, Any]] = []
    for subject in graph.subjects(RDF.type, OWL.Class):
        if not isinstance(subject, URIRef):
            continue
        names: dict[str, str] = {}
        for source in (graph, *supplements):
            for label in source.objects(subject, SKOS.prefLabel):
                names.setdefault(getattr(label, "language", None) or "", str(label))
        labels = [label for source in (graph, *supplements) for label in source.objects(subject, SKOS.altLabel)]
        others = sorted({str(label) for label in labels})
        alternatives: dict[str, list[str]] = {}
        for label in labels:
            language = getattr(label, "language", None)
            if language and str(label) not in alternatives.setdefault(language.lower(), []):
                alternatives[language.lower()].append(str(label))
        definitions: dict[str, str] = {}
        for definition in graph.objects(subject, SKOS.definition):
            definitions.setdefault(getattr(definition, "language", None) or "", str(definition))
        if not names:
            continue
        kinds.append({"iri": str(subject), "identifier": _local(subject), "names": names, "others": others, "alternatives": alternatives, "definitions": definitions})
    return kinds


@lru_cache(maxsize=1)
def _classes_of_kinds() -> dict[str, list[dict[str, Any]]]:
    """
    The IFC classes each kind is bound to, by the IRI of the kind. A binding carries the class, the predefined type when the
    binding names one, whether an undefined predefined type is of the kind, the material names (``requiresIfcMaterial``),
    whether those names are only a fallback for an undecided predefined type (``materialIsFallback``) and the property
    criteria (``ifcPropertyCriterion``: an expected value, or the values the property must not have).

    Raises:
        ValueError: a binding names a property with ``requiresIfcProperty`` and no value, a property criterion is incomplete, or a material fallback has no predefined type, no material, or also matches the undefined type as the plain kind.
    """
    graph: Graph = ontology_cache.parsed(ontology_path(*_BINDINGS))
    bound: dict[str, list[dict[str, Any]]] = {}
    for binding in graph.subjects(RDFS.subClassOf, _AECO.IfcElementBinding):
        classes: list[str] = []
        kinds: list[str] = []
        predefined: str | None = None
        materials: list[str] = []
        properties: list[dict[str, Any]] = []
        when_undefined = False
        material_fallback = False
        for parent in graph.objects(binding, RDFS.subClassOf):
            if isinstance(parent, URIRef) and str(parent).startswith(_IFC4):
                classes.append(_local(parent))
            elif isinstance(parent, BNode):
                prop = graph.value(parent, OWL.onProperty)
                value = graph.value(parent, OWL.hasValue)
                if prop == _AECO.bindsIfcElementFor and value is not None:
                    kinds.append(str(value))
                elif prop is not None and _local(prop).startswith("predefinedType_") and value is not None:
                    predefined = _local(value)
                elif prop == _AECO.requiresIfcProperty and value is not None:
                    raise ValueError(
                        f"The binding {_local(binding)} uses requiresIfcProperty ({value}), which only names a property. "
                        "A property criterion has an expected value or forbidden values (aeco:ifcPropertyCriterion)."
                    )
                elif prop == _AECO.requiresIfcMaterial and value is not None:
                    material_name = str(value).strip()
                    if not material_name:
                        raise ValueError(f"The binding {_local(binding)} requires an IfcMaterial name, and the name is empty.")
                    materials.append(material_name)
                elif prop == _AECO.ifcPropertyCriterion and value is not None:
                    properties.append(_property_criterion(graph, binding, value))
                elif prop == _AECO.matchesUndefinedPredefinedType and value is not None:
                    when_undefined = bool(value.toPython())
                elif prop == _AECO.materialIsFallback and value is not None:
                    material_fallback = bool(value.toPython())
        if material_fallback and (predefined is None or not materials or when_undefined):
            raise ValueError(
                f"The binding {_local(binding)} says the material is a fallback, so it must name the predefined type and at least one material, and it must not also match the undefined type as the plain kind."
            )
        properties.sort(key=lambda item: (item["name"], item["equals"] or "", tuple(item["forbidden"] or [])))
        for kind in kinds:
            for name in classes:
                entry = {
                    "class": name,
                    "predefined": predefined,
                    "when_undefined": when_undefined,
                    "materials": sorted(set(materials)),
                    "material_fallback": material_fallback,
                    "properties": properties,
                }
                if entry not in bound.setdefault(kind, []):
                    bound[kind].append(entry)
    return bound


@lru_cache(maxsize=1)
def _component_kinds() -> dict[str, list[str]]:
    """The kinds each kind is made of (``aeco:hasComponentKind``), by the IRI of the kind: a whole, such as an air conditioning system."""
    graph: Graph = ontology_cache.parsed(ontology_path(*_KINDS))
    components: dict[str, list[str]] = {}
    for whole, part in graph.subject_objects(_AECO.hasComponentKind):
        components.setdefault(str(whole), []).append(str(part))
    return components


def _bindings_of(iri: str, visited: tuple[str, ...] = ()) -> list[dict[str, Any]]:
    """
    The IFC classes the kind is bound to, and those of the kinds it is made of, however deep: the elements of a whole are the
    elements of its components.

    Raises:
        ValueError: the kinds are made of one another, so that a kind would be a component of itself.
    """
    if iri in visited:
        raise ValueError(f"The kinds are made of one another: {' -> '.join((*visited, iri))}.")
    found: list[dict[str, Any]] = list(_classes_of_kinds().get(iri, []))
    for component in _component_kinds().get(iri, []):
        for entry in _bindings_of(component, (*visited, iri)):
            if entry not in found:
                found.append(entry)
    return found


def _score(query: str, names: list[tuple[str, int]]) -> int:
    """How well the query names a kind: the best of its names, each with the weight it has. 0 when none does."""
    words = query.split()
    compact_query = _compact(query)
    best = 0
    for name, weight in names:
        folded = _fold(name)
        compact = _compact(folded)
        label_words = re.split(r"[^0-9a-z]+", folded)
        if not compact_query:
            continue
        if folded == query or compact == compact_query:
            score = _EXACT
        elif folded.startswith(query) or compact.startswith(compact_query):
            score = _START
        elif words and all(word in label_words for word in words):
            score = _WORDS
        elif words and all(any(label_word.startswith(word) for label_word in label_words) for word in words):
            score = _PART
        else:
            continue
        best = max(best, score - weight)
    return best


def search(term: str, limit: int = 8) -> dict[str, Any]:
    """
    What the term names: ``kinds``, the kinds of the taxonomy, best match first, each with its names by language, its
    definitions and the IFC bindings it has (class, predefined type, material names and property criteria), and those of the
    kinds it is made of (an air conditioning system has the ones of its components); and ``ifc_classes``, the classes of IFC4
    whose name has the term in it.
    """
    query = _fold(term).strip()
    if not query:
        return {"kinds": [], "ifc_classes": []}

    scored: list[tuple[int, int, dict[str, Any]]] = []
    for kind in _kinds():
        names = [(name, 0) for name in kind["names"].values()] + [(name, _ALTERNATIVE) for name in kind["others"]]
        score = _score(query, names)
        if score > 0:
            scored.append((score, len(min(kind["names"].values(), key=len)), kind))
    scored.sort(key=lambda item: (-item[0], item[1], item[2]["identifier"]))

    kinds = [
        {
            "identifier": kind["identifier"],
            "iri": kind["iri"],
            "names": kind["names"],
            "definitions": kind["definitions"],
            "ifc": _bindings_of(kind["iri"]),
        }
        for _, _, kind in scored[:limit]
    ]
    compact_query = _compact(query)
    classes = sorted(
        (name for name in class_names() if compact_query and compact_query in _compact(_fold(name))),
        key=lambda name: (_compact(_fold(name)) != "ifc" + compact_query, len(name), name),
    )
    return {"kinds": kinds, "ifc_classes": classes[:limit]}


def named_kinds() -> list[dict[str, Any]]:
    """
    The kinds a person can ask for the IFC elements of: the ones bound to an IFC class that is an IfcElement or a kind of it
    (a room is an IfcSpace, which is not one), or made of kinds that are (an air conditioning system). Each is ``{"identifier": str, "names": {language: [str]}}``, ``names`` being
    the names it is asked for in each language, by the tag of the language: the name of the kind first, then the others it is
    known by in the language (its plural among them). A kind with no name in a language has no entry for it.
    """
    found: list[dict[str, Any]] = []
    for kind in _kinds():
        if not any(is_kind_of(binding["class"], "IfcElement") for binding in _bindings_of(kind["iri"])):
            continue
        names: dict[str, list[str]] = {}
        for tag, name in kind["names"].items():
            if tag:
                names.setdefault(tag.lower(), []).append(name)
        for tag, labels in kind["alternatives"].items():
            for label in labels:
                if label not in names.setdefault(tag, []):
                    names[tag].append(label)
        if names:
            found.append({"identifier": kind["identifier"], "names": names})

    return sorted(found, key=lambda item: item["identifier"])


def kind_bindings(identifier: str) -> list[dict[str, Any]]:
    """
    The IFC classes the kind is bound to. Each binding is ``class``, ``predefined``, ``when_undefined``, ``materials``,
    ``material_fallback`` and ``properties``. ``predefined`` is the predefined type the elements have when the binding names one, otherwise None.
    ``when_undefined`` says whether an element whose predefined type is not defined is of the kind. ``materials`` are the
    names of the IfcMaterial an element may carry, empty when the binding states no material. ``material_fallback`` says
    whether those names apply only when the predefined type of the element and of its type object are unset, NOTDEFINED or
    USERDEFINED; a type that matches needs no material, and another type is not the kind. A property criterion is
    ``name``, ``equals`` and ``forbidden``: the property set, a dot and the property, and either the value it must have
    (``forbidden`` is None) or the values it must not have (``equals`` is None). The empty string is the empty value.

    Raises:
        LookupError: no kind of the taxonomy has the identifier, or the kind is bound to no IFC class.
        ValueError: a binding names a property without an expected value or forbidden values, a property criterion has both or neither, or a material fallback has no predefined type, no material, or also matches the undefined type as the plain kind.
    """
    for kind in _kinds():
        if kind["identifier"] == identifier:
            bindings = _bindings_of(kind["iri"])
            if not bindings:
                raise LookupError(f"The kind {identifier} is bound to no IFC class.")
            return bindings
    raise LookupError(f"No kind of the taxonomy has the identifier {identifier}.")

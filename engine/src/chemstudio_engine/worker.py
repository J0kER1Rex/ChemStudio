"""ChemStudio chemistry worker: line-delimited JSON-RPC 2.0 over stdin/stdout.

Indigo handles KET / MOL / SDF conversion; RDKit validates and renders SVG.
Logs and stray prints go to stderr; stdout carries only JSON-RPC responses.
"""
import base64
import hashlib
import io
import itertools
import json
import math
import re
import sys
from xml.etree import ElementTree

from indigo import Indigo, IndigoException
from rdkit import Chem, RDLogger, rdBase
from rdkit.Chem import Crippen, Descriptors, Draw, rdDepictor, rdFMCS, rdMolDescriptors
from rdkit.Chem.Draw import rdMolDraw2D
from rdkit.Chem.MolStandardize import rdMolStandardize
from rdkit.Geometry import Point2D

indigo = Indigo()
indigo.setOption("molfile-saving-mode", "3000")


class EngineError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


_PROP_HEADER = re.compile(r">.*?<([^>]*)>")
SINGLE_RECORD = ("mol", "ket", "cdxml", "cdx")  # one structure per file
# CDXML page content other than structures (Indigo reads only fragments).
_PAGE_OBJECTS = ("t", "graphic", "arrow", "curve", "embeddedobject", "table", "scheme", "step", "bracketedgroup")


def sdf_properties(record):
    """SDF data items after `M  END`, in file order; repeated names and
    multi-line values are kept as they are (Indigo keeps one value per name)."""
    lines = record.splitlines()
    i = next((n + 1 for n, line in enumerate(lines) if line.startswith("M  END")), len(lines))
    props = []
    while i < len(lines):
        m = _PROP_HEADER.match(lines[i])
        i += 1
        if not m:
            continue
        values = []
        while i < len(lines) and lines[i].strip():
            values.append(lines[i])
            i += 1
        props.append({"name": m.group(1), "value": "\n".join(values)})
    return props


def sdf_records(lines):
    """(index, first line number, record text) for each `$$$$`-terminated record;
    `lines` may be a file object, so records stream."""
    if isinstance(lines, str):
        lines = lines.splitlines(keepends=True)
    buf, start, index = [], 1, 0
    for n, line in enumerate(lines, 1):
        if line.strip() == "$$$$":
            yield index, start, "".join(buf)
            buf, start, index = [], n + 1, index + 1
        else:
            buf.append(line)
    if "".join(buf).strip():
        yield index, start, "".join(buf)


_DOCTYPE = re.compile(r"<!DOCTYPE\b[^>\[]*>", re.I)


def clean_cdxml(text):
    """Refuse entity declarations and internal DTD subsets (XXE / entity expansion), and remove the
    external DTD reference every ChemDraw file carries, before any XML parser sees the text."""
    if re.search(r"<!ENTITY", text, re.I) or re.search(r"<!DOCTYPE\b[^>]*\[", text, re.I):
        raise EngineError("INVALID_ARGUMENT", "CDXML with <!ENTITY> declarations or an internal DTD is refused")
    return _DOCTYPE.sub("", text)


def page_loss(fmt, raw):
    """Page content a structure import drops: CDXML text, arrows, graphics...; CDX as a whole."""
    if fmt == "cdx":
        return [{"kind": "page_objects", "detail": "CDX text, arrows and graphics are not imported; structures only"}]
    if fmt != "cdxml":
        return []
    return [{"kind": "page_objects", "detail": f"{n} CDXML <{tag}> object(s) not imported"}
            for tag, n in cdxml_page_objects(raw).items()]


def cdxml_page_objects(text):
    """Counts of CDXML page objects that are not structures (text, arrows, graphics...)."""
    text = clean_cdxml(text)
    counts = {}
    try:
        root = ElementTree.fromstring(text.encode("utf-8", "surrogateescape"))
    except ElementTree.ParseError as e:
        raise EngineError("INVALID_STRUCTURE", f"CDXML: {e}")
    for page in root.iter("page"):
        for el in page:
            if el.tag in _PAGE_OBJECTS:
                counts[el.tag] = counts.get(el.tag, 0) + 1
    return counts


def iter_records(fmt, data=None, path=None):
    """(index, line, raw, name, properties) for every record of the input, streaming
    from `path` (a file the core has already checked) or reading `data`."""
    if fmt == "cdx":
        if path is None:
            raise EngineError("INVALID_ARGUMENT", "CDX is binary: import it from a file")
        with open(path, "rb") as f:
            yield 0, 1, f.read(), "", []
        return
    if path is not None:
        f = open(path, encoding="utf-8-sig", errors="surrogateescape", newline="")
    else:
        f = io.StringIO(data)
    with f:
        if fmt in ("smiles", "inchi"):
            for n, line in enumerate(f, 1):
                parts = line.strip().split(None, 1)
                if parts:
                    yield n - 1, n, parts[0], (parts[1] if len(parts) > 1 else parts[0]), []
        elif fmt in ("sdf", "mol"):
            for index, line, raw in sdf_records(f):
                name = raw.splitlines()[0].strip() if raw.strip() else ""
                yield index, line, raw, name, sdf_properties(raw)
        elif fmt in ("ket", "cdxml"):
            text = f.read()
            yield 0, 1, clean_cdxml(text) if fmt == "cdxml" else text, "", []
        else:
            raise EngineError("UNSUPPORTED_FEATURE", f"format {fmt!r}")


def load(raw, fmt=None):
    """Indigo molecule from record text or CDX bytes (bytes-safe for odd encodings). InChI goes
    through RDKit (Indigo has no InChI reader without its plugin) with fresh 2D coordinates."""
    if fmt == "inchi":
        rd = Chem.MolFromInchi(raw)
        if rd is None:
            raise EngineError("INVALID_STRUCTURE", f"invalid InChI {raw[:60]!r}")
        rdDepictor.Compute2DCoords(rd)
        return indigo.loadMolecule(_scaled_molblock(rd))
    return indigo.loadMoleculeFromBuffer(raw if isinstance(raw, bytes) else raw.encode("utf-8", "surrogateescape"))


def _scaled_molblock(rd):
    """Molfile of an RDKit depiction (1.5-unit bonds) at KET scale (1.0-unit bonds); wedges from RDKit."""
    conf = rd.GetConformer()
    for i in range(rd.GetNumAtoms()):
        p = conf.GetAtomPosition(i)
        conf.SetAtomPosition(i, (p.x / 1.5, p.y / 1.5, 0.0))
    return Chem.MolToMolBlock(rd)


def _digest(raw):
    return hashlib.sha256(raw if isinstance(raw, bytes) else raw.encode("utf-8", "surrogateescape")).hexdigest()


def _record(mol, index, line, raw, fmt, name, properties):
    """One imported record: 2D KET for drawing, 3D coordinates kept apart."""
    conformer = None
    if mol.hasZCoord():
        conformer = [list(atom.xyz()) for atom in mol.iterateAtoms()]
    if conformer is not None or not mol.hasCoord():
        mol.layout()  # 2D coordinates for the KET only; the 3D set stays in `conformer`
    return {
        "index": index,
        "name": name,
        "ket": json.loads(mol.json()),
        "properties": properties,
        "conformer_3d": conformer,
        "source": {"format": fmt, "record": index, "line": line,
                   "raw": raw if isinstance(raw, str) else None, "sha256": _digest(raw)},
    }


def molecule_import(format, data=None, path=None):
    if (data is None) == (path is None):
        raise EngineError("INVALID_ARGUMENT", "give exactly one of data or path")
    records, errors, loss = [], [], []
    for index, line, raw, name, props in iter_records(format, data, path):
        try:
            loss += page_loss(format, raw)
            records.append(_record(load(raw, format), index, line, raw, format, name, props))
        except (IndigoException, EngineError) as e:
            errors.append({"record": index, "line": line, "message": str(e)})
    if path is not None:
        with open(path, "rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
    else:
        digest = _digest(data)
    return {"records": records, "errors": errors, "loss": loss, "input_sha256": digest}


# ---- export ----

def _rdkit_mol(mol):
    """Sanitized RDKit copy of an Indigo molecule (explicit H removed), or None."""
    if not mol.hasCoord():  # stereo travels to RDKit as wedges, which need coordinates
        mol = mol.clone()
        mol.layout()
    rd = Chem.MolFromMolBlock(_molfile(mol), sanitize=True, removeHs=False)
    return None if rd is None else Chem.RemoveHs(rd, sanitize=False)


def _rdkit_smiles(mol):
    """Canonical isomeric and flat SMILES via RDKit, or None when RDKit cannot read it."""
    rd = _rdkit_mol(mol)
    if rd is None:
        return None
    return Chem.MolToSmiles(rd), Chem.MolToSmiles(rd, isomericSmiles=False)


LINE_FORMATS = ("smiles", "inchi", "inchikey")  # one record per line, name after a space


def _molfile(mol, mode="3000"):
    indigo.setOption("molfile-saving-mode", mode)
    try:
        return mol.molfile()
    finally:
        indigo.setOption("molfile-saving-mode", "3000")


def write_record(mol, fmt, properties):
    """Text (or CDX bytes) of one structure in `fmt`; SDF carries the data items."""
    if fmt not in LINE_FORMATS and not mol.hasCoord():
        mol.layout()
    if fmt in LINE_FORMATS:  # RDKit: Indigo drops stereo read from KET wedges here
        rd = _rdkit_mol(mol)
        if rd is None:
            raise EngineError("INVALID_STRUCTURE", f"no {fmt} for a structure RDKit cannot read")
        text = {"smiles": Chem.MolToSmiles, "inchi": Chem.MolToInchi, "inchikey": Chem.MolToInchiKey}[fmt](rd)
        if not text:
            raise EngineError("INVALID_STRUCTURE", "InChI generation failed")
        return text
    if fmt in ("mol", "sdf"):
        text = _molfile(mol, "auto")  # V2000, or V3000 when the structure needs it
        if fmt == "sdf":
            text += "".join(f"> <{p['name']}>\n{p['value']}\n\n" for p in properties) + "$$$$\n"
        return text
    if fmt == "ket":
        return mol.json()
    if fmt == "cdxml":
        return mol.cdxml()
    if fmt == "cdx":
        return base64.b64decode(mol.b64cdx())
    raise EngineError("UNSUPPORTED_FEATURE", f"export format {fmt!r}")


def conversion_loss(mol, out, fmt, properties):
    """What did not survive: re-read the written structure and compare with RDKit,
    plus the data a format cannot hold."""
    loss = []
    if properties and fmt != "sdf":
        loss.append({"kind": "properties", "detail": f"{len(properties)} SDF data item(s) not stored in {fmt}"})
    if mol.hasZCoord() and fmt in ("smiles", "inchi", "inchikey", "cdxml", "cdx"):
        loss.append({"kind": "conformer_3d", "detail": f"3D coordinates not kept in {fmt}"})
    if fmt in ("cdxml", "cdx"):
        loss.append({"kind": "page_objects", "detail": f"{fmt} holds the structure only (no captions, arrows or styles)"})
    if fmt == "inchikey":
        return loss + [{"kind": "one_way", "detail": "an InChIKey is a hash: it cannot be read back into a structure"}]
    try:
        before, after = _rdkit_smiles(mol), _rdkit_smiles(load(out, fmt))
    except (IndigoException, EngineError) as e:
        return loss + [{"kind": "structure", "detail": f"written {fmt} cannot be read back: {e}"}]
    if before and after and before != after:
        kind = "stereo" if before[1] == after[1] else "structure"
        loss.append({"kind": kind, "detail": f"{before[0]} -> {after[0]}"})
    return loss


def molecule_convert(ket, format, properties=()):
    """One document molecule (2D KET) to `format`; CDX comes back base64."""
    try:
        mol = indigo.loadMolecule(json.dumps(ket))
    except IndigoException as e:
        raise EngineError("INVALID_STRUCTURE", str(e))
    out = write_record(mol, format, list(properties))
    loss = conversion_loss(mol, out, format, list(properties))
    if isinstance(out, bytes):
        return {"base64": base64.b64encode(out).decode(), "loss": loss}
    return {"text": out, "loss": loss}


def batch_convert(input, output, from_format, to_format):
    """Stream records from `input` to `output`; every failure and loss is reported per record."""
    failed, loss, written = [], [], 0
    single = to_format in SINGLE_RECORD
    mode, kw = ("wb", {}) if to_format == "cdx" else ("w", {"encoding": "utf-8", "errors": "surrogateescape", "newline": "\n"})
    with open(output, mode, **kw) as out:
        for index, line, raw, name, props in iter_records(from_format, path=input):
            try:
                mol = load(raw, from_format)
                if single and written:
                    raise EngineError("UNSUPPORTED_FEATURE", f"{to_format} holds one structure; use sdf or smiles")
                if name and to_format in ("sdf", "mol"):
                    mol.setName(name)  # title line
                text = write_record(mol, to_format, props)
                out.write(text if to_format not in LINE_FORMATS else f"{text} {name}".rstrip() + "\n")
                lost = page_loss(from_format, raw) + conversion_loss(mol, text, to_format, props)
                loss += [dict(item, record=index) for item in lost]
                written += 1
            except (IndigoException, EngineError) as e:
                failed.append({"record": index, "line": line, "message": str(e)})
    return {"written": written, "failed": failed, "loss": loss}


def batch_render(input, format, style, font_file=None):
    """Publication SVG of every record of a file (cells for the core's grid composer)."""
    cells, failed = [], []
    for index, line, raw, name, props in iter_records(format, path=input):
        try:
            mol = load(raw, format)
            if mol.hasZCoord() or not mol.hasCoord():
                mol.layout()
            cells.append(dict(render_svg(json.loads(mol.json()), style, font_file), record=index, name=name,
                              properties=props))
        except (IndigoException, EngineError) as e:
            failed.append({"record": index, "line": line, "message": str(e)})
    return {"cells": cells, "failed": failed}


def _query(smarts):
    q = Chem.MolFromSmarts(smarts)  # a query object, never sanitized as a molecule
    if q is None:
        raise EngineError("INVALID_ARGUMENT", f"invalid SMARTS {smarts!r}")
    return q


def _matches(rd, q):
    return [list(m) for m in rd.GetSubstructMatches(q, maxMatches=100)]


def batch_search(input, format, smarts):
    q, hits, failed, scanned = _query(smarts), [], [], 0
    for index, line, raw, name, _ in iter_records(format, path=input):
        scanned += 1
        try:
            rd = Chem.MolFromMolBlock(_molfile(load(raw, format)), removeHs=False)
        except (IndigoException, EngineError):
            rd = None
        if rd is None:
            failed.append({"record": index, "line": line, "message": "structure could not be read"})
        elif m := _matches(rd, q):
            hits.append({"record": index, "line": line, "name": name, "matches": m})
    return {"scanned": scanned, "hits": hits, "failed": failed}


def molecule_search(kets, smarts):
    """`kets`: [[molecule_id, ket], ...] in document order. Molecules that fail to load are reported, not skipped."""
    q, hits, failed = _query(smarts), [], []
    for mol_id, ket in kets:
        try:
            if m := _matches(_to_rdkit(ket), q):
                hits.append({"molecule_id": mol_id, "matches": m})
        except EngineError as e:
            failed.append({"molecule_id": mol_id, "message": str(e)})
    return {"hits": hits, "failed": failed}

def _to_rdkit(ket):
    """KET -> Indigo -> Molfile V3000 -> sanitized RDKit copy (never written back)."""
    try:
        molblock = indigo.loadMolecule(json.dumps(ket)).molfile()
    except IndigoException as e:
        raise EngineError("INVALID_STRUCTURE", str(e))
    mol = Chem.MolFromMolBlock(molblock, sanitize=False, removeHs=False)
    if mol is None:
        raise EngineError("INVALID_STRUCTURE", "RDKit could not read the molfile")
    try:
        Chem.SanitizeMol(mol)
    except Exception as e:  # RDKit raises several sanitization exception types
        raise EngineError("INVALID_STRUCTURE", str(e))
    return mol


def molecule_validate(ket):
    """Valence / aromaticity check without raising: {valid, problems[, smiles, atoms, bonds]}."""
    try:
        molblock = indigo.loadMolecule(json.dumps(ket)).molfile()
    except IndigoException as e:
        return {"valid": False, "problems": [{"atoms": [], "type": "KetError", "message": str(e)}]}
    mol = Chem.MolFromMolBlock(molblock, sanitize=False, removeHs=False)
    if mol is None:
        return {"valid": False, "problems": [{"atoms": [], "type": "MolfileError", "message": "RDKit could not read the molfile"}]}
    problems = []
    for p in Chem.DetectChemistryProblems(mol):
        atoms = [p.GetAtomIdx()] if hasattr(p, "GetAtomIdx") else list(getattr(p, "GetAtomIndices", list)())
        problems.append({"atoms": atoms, "type": p.GetType(), "message": p.Message()})
    if problems:
        return {"valid": False, "problems": problems}
    try:
        Chem.SanitizeMol(mol)
    except Exception as e:  # anything DetectChemistryProblems did not name
        return {"valid": False, "problems": [{"atoms": [], "type": type(e).__name__, "message": str(e)}]}
    return {"valid": True, "problems": [], "smiles": Chem.MolToSmiles(mol),
            "atoms": mol.GetNumAtoms(), "bonds": mol.GetNumBonds()}


def molecule_describe(ket):
    mol = _to_rdkit(ket)
    return {
        "formula": rdMolDescriptors.CalcMolFormula(mol),
        "mw": Descriptors.MolWt(mol),
        "exact_mass": Descriptors.ExactMolWt(mol),
        "logp": Crippen.MolLogP(mol),
        "tpsa": rdMolDescriptors.CalcTPSA(mol),
        "hbd": rdMolDescriptors.CalcNumHBD(mol),
        "hba": rdMolDescriptors.CalcNumHBA(mol),
        "heavy_atoms": mol.GetNumHeavyAtoms(),
    }


def molecule_clean_2d(ket):
    """CoordGen 2D layout: RDKit computes coordinates, Indigo keeps the stereo
    configuration and re-marks wedges for the new geometry."""
    try:
        mol = indigo.loadMolecule(json.dumps(ket))
    except IndigoException as e:
        raise EngineError("INVALID_STRUCTURE", str(e))
    rd = Chem.MolFromMolBlock(_molfile(mol), removeHs=False)
    if rd is None or rd.GetNumAtoms() != mol.countAtoms():
        raise EngineError("INVALID_STRUCTURE", "structure cannot be laid out by RDKit")
    rdDepictor.SetPreferCoordGen(True)
    rdDepictor.Compute2DCoords(rd)
    pos = rd.GetConformer().GetPositions() / 1.5  # RDKit depicts 1.5-unit bonds; KET uses 1.0
    for atom, (x, y, _) in zip(mol.iterateAtoms(), pos):
        atom.setXYZ(float(x), float(y), 0.0)
    mol.markStereobonds()
    return {"ket": json.loads(mol.json())}


# ---- reactions ----

REACTION_SIDES = ("reactants", "agents", "products")


def _sides(rxn):
    return (rxn.iterateReactants(), rxn.iterateCatalysts(), rxn.iterateProducts())


def _component_ket(m):
    m = m.clone()
    if m.hasZCoord() or not m.hasCoord():
        m.layout()
    return json.loads(m.json())


def iter_reactions(fmt, data=None, path=None):
    """(index, line, raw, name): one reaction per line of reaction SMILES, or one RXN file."""
    if fmt not in ("rxn", "smiles"):
        raise EngineError("UNSUPPORTED_FEATURE", f"reaction format {fmt!r}")
    f = open(path, encoding="utf-8-sig", errors="surrogateescape", newline="") if path is not None else io.StringIO(data)
    with f:
        if fmt == "rxn":
            yield 0, 1, f.read(), None
            return
        for n, line in enumerate(f, 1):
            parts = line.strip().split(None, 1)
            if parts:
                yield n - 1, n, parts[0], parts[1] if len(parts) > 1 else ""


def reaction_import(format, data=None, path=None):
    """Reactions as component KETs (reactants, agents, products), 2D-laid out where needed."""
    if (data is None) == (path is None):
        raise EngineError("INVALID_ARGUMENT", "give exactly one of data or path")
    records, errors, loss = [], [], []
    for index, line, raw, name in iter_reactions(format, data, path):
        try:
            rxn = indigo.loadReaction(raw)
            sides = {k: [_component_ket(m) for m in it] for k, it in zip(REACTION_SIDES, _sides(rxn))}
            if not sides["reactants"] and not sides["products"]:
                raise EngineError("INVALID_STRUCTURE", "no reactants or products")
            if any(rxn.atomMappingNumber(a) for m in rxn.iterateMolecules() for a in m.iterateAtoms()):
                loss.append({"kind": "atom_mapping", "record": index, "detail": "atom-atom mapping numbers are not kept"})
            records.append(dict(sides, index=index, name=name if name is not None else rxn.name(),
                                source={"format": format, "record": index, "line": line, "raw": raw, "sha256": _digest(raw)}))
        except (IndigoException, EngineError) as e:
            errors.append({"record": index, "line": line, "message": str(e)})
    if path is not None:
        with open(path, "rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
    else:
        digest = _digest(data)
    return {"records": records, "errors": errors, "loss": loss, "input_sha256": digest}


def _side_smiles(kets):
    out = []
    for ket in kets:
        smiles = _rdkit_smiles(indigo.loadMolecule(json.dumps(ket)))
        if smiles is None:
            raise EngineError("INVALID_STRUCTURE", "a reaction component RDKit cannot read")
        out.append(smiles[0])
    return out


def reaction_convert(reaction, format):
    """RXN (V2000, V3000 when needed) or reaction SMILES; written output is read back and compared."""
    try:
        rxn = indigo.createReaction()
        for side, add in zip(REACTION_SIDES, (rxn.addReactant, rxn.addCatalyst, rxn.addProduct)):
            for ket in reaction.get(side, []):
                add(indigo.loadMolecule(json.dumps(ket)))
    except IndigoException as e:
        raise EngineError("INVALID_STRUCTURE", str(e))
    before = [_side_smiles(reaction.get(side, [])) for side in REACTION_SIDES]
    if format == "rxn":
        if reaction.get("name"):
            rxn.setName(reaction["name"])
        indigo.setOption("molfile-saving-mode", "auto")
        try:
            text = rxn.rxnfile()
        finally:
            indigo.setOption("molfile-saving-mode", "3000")
    elif format == "smiles":
        text = ">".join(".".join(side) for side in before)
    else:
        raise EngineError("UNSUPPORTED_FEATURE", f"reaction format {format!r}")
    back = indigo.loadReaction(text)
    after = [[_rdkit_smiles(m.clone())[0] for m in it] for it in _sides(back)]
    loss = [] if after == before else [{"kind": "structure", "detail": f"{before} -> {after}"}]
    return {"text": text, "loss": loss}


# ---- alignment and standardization ----

def _to_rdkit_with_indigo(ket):
    """(Indigo molecule, sanitized RDKit copy) with the same atom order."""
    try:
        mol = indigo.loadMolecule(json.dumps(ket))
    except IndigoException as e:
        raise EngineError("INVALID_STRUCTURE", str(e))
    rd = Chem.MolFromMolBlock(_molfile(mol), removeHs=False)
    if rd is None or rd.GetNumAtoms() != mol.countAtoms():
        raise EngineError("INVALID_STRUCTURE", "structure cannot be read by RDKit")
    return mol, rd


def molecule_align(reference, targets, core_smarts=None):
    """2D coordinates of each target with its common core placed exactly on the reference's core
    (the rest laid out around it). Topology, stereo configuration and 3D data are untouched:
    only atom positions change and Indigo re-marks the wedges for them."""
    _, ref = _to_rdkit_with_indigo(reference)
    pairs = [_to_rdkit_with_indigo(k) for k in targets]
    if core_smarts:
        core = core_smarts
    else:
        # Strict ring fusion: otherwise a naphthalene perimeter (fusion bond dropped) can tie and win.
        mcs = rdFMCS.FindMCS([ref] + [rd for _, rd in pairs], ringMatchesRingOnly=True, completeRingsOnly=True,
                             ringCompare=rdFMCS.RingCompare.StrictRingFusion, timeout=10)
        if mcs.numAtoms < 2:
            raise EngineError("INVALID_STRUCTURE", "the molecules share no common core of two or more atoms")
        core = mcs.smartsString
    q = _query(core)
    ref_match = ref.GetSubstructMatch(q)
    if not ref_match:
        raise EngineError("INVALID_STRUCTURE", "the core does not match the reference")
    ref_pos = ref.GetConformer().GetPositions()
    scale = 1.5 / (Draw.MeanBondLength(ref) or 1.0)  # RDKit depicts 1.5-unit bonds
    results = []
    for (mol, rd), ket in zip(pairs, targets):
        # Only a mapping with the same bonds among the core atoms as the reference can take its coordinates.
        match = next((m for m in rd.GetSubstructMatches(q, uniquify=False, maxMatches=1000)
                      if all((ref.GetBondBetweenAtoms(a, b) is None) == (rd.GetBondBetweenAtoms(c, d) is None)
                             for (a, c), (b, d) in itertools.combinations(zip(ref_match, m), 2))), None)
        if not match:
            results.append({"matched": False, "ket": ket})
            continue
        cmap = {t: Point2D(ref_pos[r][0] * scale, ref_pos[r][1] * scale) for r, t in zip(ref_match, match)}
        coordgen = rdDepictor.GetPreferCoordGen()
        rdDepictor.SetPreferCoordGen(False)  # RDKit's own depictor keeps coordMap atoms exactly; CoordGen does not
        try:
            rdDepictor.Compute2DCoords(rd, coordMap=cmap, canonOrient=False)
        finally:
            rdDepictor.SetPreferCoordGen(coordgen)
        pos = rd.GetConformer().GetPositions() / scale
        for atom, (x, y, _) in zip(mol.iterateAtoms(), pos):
            atom.setXYZ(float(x), float(y), 0.0)
        mol.markStereobonds()
        sq = [(pos[t][0] - ref_pos[r][0]) ** 2 + (pos[t][1] - ref_pos[r][1]) ** 2 for r, t in zip(ref_match, match)]
        rmsd = math.sqrt(sum(sq) / len(sq)) * scale / 1.5  # in reference bond lengths
        results.append({"matched": True, "ket": json.loads(mol.json()), "core_atoms": len(match), "core_rmsd": round(rmsd, 6)})
    return {"core_smarts": core, "reference_core_atoms": len(ref_match), "results": results}


def _tautomer_keeping_stereo(m):
    """Canonical tautomer; RDKit's default would erase stereo next to tautomeric sites (e.g. an α-carbon)."""
    p = rdMolStandardize.CleanupParameters()
    p.tautomerRemoveSp3Stereo = False
    p.tautomerRemoveBondStereo = False
    return rdMolStandardize.TautomerEnumerator(p).Canonicalize(m)


STANDARDIZE = {
    "largest_fragment": lambda m: rdMolStandardize.LargestFragmentChooser(preferOrganic=True).choose(m),
    "neutralize": lambda m: rdMolStandardize.Uncharger().uncharge(m),
    "canonical_tautomer": _tautomer_keeping_stereo,
    "normalize": lambda m: rdMolStandardize.Normalize(m),
}


def molecule_standardize(ket, operations):
    """Explicit standardization (never applied on import). Atoms that remain keep their 2D place."""
    _, rd = _to_rdkit_with_indigo(ket)
    Chem.SanitizeMol(rd)
    m, changes = Chem.Mol(rd), []
    before = Chem.MolToSmiles(Chem.RemoveHs(rd, sanitize=False))
    for op in operations:
        if op not in STANDARDIZE:
            raise EngineError("INVALID_ARGUMENT", f"unknown standardization {op!r}")
        prev = Chem.MolToSmiles(Chem.RemoveHs(m, sanitize=False))
        m = STANDARDIZE[op](m)
        now = Chem.MolToSmiles(Chem.RemoveHs(m, sanitize=False))
        if now != prev:
            changes.append({"operation": op, "before": prev, "after": now})
    after = Chem.MolToSmiles(Chem.RemoveHs(m, sanitize=False))
    out = {"changed": bool(changes), "before": before, "after": after, "changes": changes,
           "formula_before": rdMolDescriptors.CalcMolFormula(rd), "formula_after": rdMolDescriptors.CalcMolFormula(m)}
    if changes:
        if not m.GetNumConformers():
            rdDepictor.Compute2DCoords(m)
            out["ket"] = json.loads(indigo.loadMolecule(_scaled_molblock(m)).json())
        else:
            out["ket"] = json.loads(indigo.loadMolecule(Chem.MolToMolBlock(m)).json())
    return out


# RDKit writes SVG coordinates with one decimal; draw K times larger and let the
# viewBox scale back, so geometry is exact to 0.01 pt.
K = 10.0
_HEADER = re.compile(r"width='[\d.]+px' height='[\d.]+px' viewBox='[^']*'")
_PATH_TOKEN = re.compile(r"[MmLlHhVvCcSsQqTtAaZz]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_ARITY = {"M": 2, "L": 2, "T": 2, "H": 1, "V": 1, "C": 6, "S": 4, "Q": 4, "A": 7, "Z": 0}


def path_points(d):
    """End and control points of an SVG path in absolute coordinates (a conservative
    bounding set: Bezier curves lie inside their control polygon). Handles
    spaces/commas, relative commands, H/V, implicit repeats and arcs."""
    pts, x, y, start, cmd, args = [], 0.0, 0.0, (0.0, 0.0), None, []
    for tok in _PATH_TOKEN.findall(d):
        if tok.isalpha():
            cmd, args = tok, []
            if cmd in "Zz":
                x, y = start
            continue
        if cmd is None or cmd in "Zz":
            raise ValueError(f"path data {d[:40]!r}: number without command")
        args.append(float(tok))
        up, rel = cmd.upper(), cmd.islower()
        if len(args) < _ARITY[up]:
            continue
        ox, oy = (x, y) if rel else (0.0, 0.0)
        if up == "H":
            x = args[0] + ox
        elif up == "V":
            y = args[0] + oy
        elif up == "A":
            rx, ry = abs(args[0]), abs(args[1])
            pts += [(x - rx, y - ry), (x + rx, y + ry)]
            x, y = args[5] + ox, args[6] + oy
            pts += [(x - rx, y - ry), (x + rx, y + ry)]
        else:
            pts += [(args[i] + ox, args[i + 1] + oy) for i in range(0, len(args) - 2, 2)]
            x, y = args[-2] + ox, args[-1] + oy
        pts.append((x, y))
        if up == "M":
            start = (x, y)
            cmd = "l" if rel else "L"  # further pairs after M are line-tos
        args = []
    return pts


def _drawn_points(svg):
    pts = [p for d in re.findall(r"\sd='([^']*)'", svg) for p in path_points(d)]
    for el in re.findall(r"<(?:ellipse|circle)\b[^>]*>", svg):
        a = {k: float(v) for k, v in re.findall(r"\b(cx|cy|rx|ry|r)='([-\d.eE+]+)'", el)}
        rx, ry = a.get("rx", a.get("r", 0.0)), a.get("ry", a.get("r", 0.0))
        pts += [(a["cx"] - rx, a["cy"] - ry), (a["cx"] + rx, a["cy"] + ry)]
    return pts


_BOND_PATH = re.compile(r"<path class='bond-(\d+) atom-\d+ atom-\d+' d='([^']*)' style='([^']*)' />\n?")


def _wedges(svg, bond):
    """Stereo wedges with the preset geometry, which RDKit has no options for: the wide end is
    `bold_width`, hashes are `hash_spacing` apart and as thick as the bond lines (RDKit draws them
    at half width). RDKit's own wedge gives the axis: its tip, and the wide end, where its last
    hash coincides with the base of the solid triangle."""
    lw, bold, step = bond["line_width"] * K, bond["bold_width"] * K, bond["hash_spacing"] * K
    by_bond = {}
    for m in _BOND_PATH.finditer(svg):
        by_bond.setdefault(m.group(1), []).append(m)
    edits = []
    for ms in by_bond.values():
        styles = [m.group(3) for m in ms]
        filled = [m for m in ms if "fill:#" in m.group(3)]
        thin = [m for m in ms if "fill:none" in m.group(3) and _stroke(m.group(3)) < lw * 0.99]
        if filled and len(path_points(filled[0].group(2))) == 3:  # solid wedge: tip, two base corners
            tip, a, b = path_points(filled[0].group(2))
            end = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        elif len(thin) >= 2 and len(thin) == len(ms):  # hashed wedge: line i of n at i/n of the axis
            lines = sorted((path_points(m.group(2))[:2] for m in thin), key=lambda p: math.dist(*p))
            mid = [((p[0] + q[0]) / 2, (p[1] + q[1]) / 2) for p, q in (lines[0], lines[-1])]
            n = len(lines)
            tip = tuple((n * mid[0][i] - mid[1][i]) / (n - 1) for i in (0, 1))
            end = mid[1]
        else:
            continue
        length = math.dist(tip, end)
        if length == 0:
            continue
        ux, uy = (end[0] - tip[0]) / length, (end[1] - tip[1]) / length
        px, py = -uy, ux
        colour = re.search(r"(?:fill|stroke):(#[0-9A-Fa-f]{6})", styles[0]).group(1)
        cls = re.search(r"class='([^']*)'", ms[0].group(0)).group(1)
        if filled:
            h = bold / 2
            d = (f"M {tip[0]:.1f},{tip[1]:.1f} L {end[0] + px * h:.1f},{end[1] + py * h:.1f} "
                 f"L {end[0] - px * h:.1f},{end[1] - py * h:.1f} Z")
            new = f"<path class='{cls}' d='{d}' style='fill:{colour};fill-rule:evenodd;stroke:none' />\n"
        else:
            segs, dist = [], length
            while dist >= step / 2:
                h = bold * dist / length / 2
                cx, cy = tip[0] + ux * dist, tip[1] + uy * dist
                segs.append(f"M {cx + px * h:.1f},{cy + py * h:.1f} L {cx - px * h:.1f},{cy - py * h:.1f}")
                dist -= step
            new = (f"<path class='{cls}' d='{' '.join(segs)}' style='fill:none;stroke:{colour};"
                   f"stroke-width:{lw:.1f}px;stroke-linecap:butt' />\n")
        edits.append((ms, new))
    for ms, new in edits:
        svg = svg.replace(ms[0].group(0), new, 1)
        for m in ms[1:]:
            svg = svg.replace(m.group(0), "", 1)
    return svg


def _stroke(style):
    m = re.search(r"stroke-width:([\d.]+)px", style)
    return float(m.group(1)) if m else 0.0


def render_svg(ket, style, font_file=None):
    """RDKit ACS 1996 drawing with one mean bond = style.bond.length SVG units (1 unit = 1 pt)."""
    mol = _to_rdkit(ket)
    # Indigo's V3000 marks plain stereocentres as an ABS enhanced-stereo group; RDKit would print
    # "abs" at each. Absolute is the default meaning, so only AND/OR groups keep their labels.
    groups = [g for g in mol.GetStereoGroups() if g.GetGroupType() != Chem.StereoGroupType.STEREO_ABSOLUTE]
    if len(groups) != len(mol.GetStereoGroups()):
        mol = Chem.RWMol(mol)
        mol.SetStereoGroups(groups)
    bond, label = style["bond"], style["label"]
    mean = Draw.MeanBondLength(mol) or 1.0
    px_per_unit = bond["length"] * K / mean
    pos = mol.GetConformer().GetPositions()
    span = lambda i: (pos[:, i].max() - pos[:, i].min()) * px_per_unit + 8 * bond["length"] * K
    drawer = rdMolDraw2D.MolDraw2DSVG(int(span(0)), int(span(1)))  # large enough that the fixed scale holds
    opts = drawer.drawOptions()
    rdMolDraw2D.SetACS1996Mode(opts, mean)
    opts.fixedBondLength = px_per_unit
    opts.scalingFactor = px_per_unit
    opts.bondLineWidth = bond["line_width"] * K
    opts.multipleBondOffset = bond["spacing_percent"] / 100.0
    opts.fixedFontSize = round(label["size"] * K)
    opts.maxFontSize = opts.fixedFontSize
    opts.clearBackground = False
    if font_file:
        opts.fontFile = font_file
    drawer.DrawMolecule(mol)
    drawer.FinishDrawing()
    svg = _wedges(drawer.GetDrawingText(), bond)

    xy = _drawn_points(svg)  # bonds and FreeType label glyphs
    if not xy:
        raise EngineError("INVALID_STRUCTURE", "nothing was drawn")
    pad = (label["margin"] + bond["line_width"]) * K
    x0, y0 = min(p[0] for p in xy) - pad, min(p[1] for p in xy) - pad
    w, h = max(p[0] for p in xy) + pad - x0, max(p[1] for p in xy) + pad - y0
    header = f"width='{w / K:.3f}px' height='{h / K:.3f}px' viewBox='{x0:.1f} {y0:.1f} {w:.1f} {h:.1f}'"
    svg = _HEADER.sub(header, svg, count=1)
    return {"svg": svg, "width_pt": round(w / K, 3), "height_pt": round(h / K, 3), "bond_length_pt": bond["length"]}


def system_versions():
    return {"python": sys.version.split()[0], "executable": sys.executable,
            "rdkit": rdBase.rdkitVersion, "indigo": indigo.version()}


METHODS = {
    "molecule.import": molecule_import,
    "molecule.validate": molecule_validate,
    "molecule.describe": molecule_describe,
    "molecule.convert": molecule_convert,
    "molecule.clean_2d": molecule_clean_2d,
    "molecule.search": molecule_search,
    "molecule.align": molecule_align,
    "molecule.standardize": molecule_standardize,
    "reaction.import": reaction_import,
    "reaction.convert": reaction_convert,
    "batch.convert": batch_convert,
    "batch.render": batch_render,
    "batch.search": batch_search,
    "render.svg": render_svg,
    "system.versions": system_versions,
}


def handle(line):
    req = json.loads(line)
    rid = req.get("id")
    try:
        fn = METHODS.get(req.get("method"))
        if fn is None:
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"unknown method {req.get('method')!r}"}}
        return {"jsonrpc": "2.0", "id": rid, "result": fn(**(req.get("params") or {}))}
    except EngineError as e:
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32000, "message": str(e), "data": {"code": e.code}}}
    except Exception as e:  # keep the worker alive; report the failure to the caller
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": f"{type(e).__name__}: {e}"}}


def main():
    RDLogger.DisableLog("rdApp.*")  # problems are returned as structured errors, not log lines
    out = sys.stdout
    sys.stdout = sys.stderr  # anything printed by libraries must not corrupt the protocol stream
    for line in sys.stdin:
        if line.strip():
            out.write(json.dumps(handle(line)) + "\n")
            out.flush()


if __name__ == "__main__":
    main()

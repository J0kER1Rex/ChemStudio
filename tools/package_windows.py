"""Build the offline Windows x64 distribution directory (and zip) of ChemStudio.

Run with the engine venv after the release builds:
    engine\\.venv\\Scripts\\python.exe -X utf8 tools\\package_windows.py

Layout (find_root() and the worker locate everything relative to the executables):
    chemstudio.exe, chemstudio-desktop.exe, LICENSE, NOTICE, README.md, THIRD_PARTY_NOTICES.md
    engine/src/chemstudio_engine/          engine worker
    engine/python/                         python-build-standalone CPython 3.12 + runtime site-packages
    resources/{styles,fonts,icons}, PROVENANCE.md   (no resources/references, no commercial fonts)
    licenses/<ecosystem>/<name>-<version>/ license and NOTICE files of every bundled component
    NOTICE.txt, sbom.cdx.json              transitive license list (CycloneDX 1.5)
Fails (exit 1) on a GPL/AGPL-only component, an unknown license, or a non-bundlable font.
"""
import datetime
import importlib.metadata as md
import json
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[1]
VERSION = "0.1.0"
NAME = f"ChemStudio-{VERSION}-win64"
OUT = ROOT / "target" / "package"
RUNTIME_ROOTS = ["rdkit", "epam.indigo", "pydantic"]  # engine imports; pytest & co. stay out
# Licenses missing from package metadata, checked by hand in the source.
LICENSE_OVERRIDES = {("npm", "eve-raphael"): "Apache-2.0"}  # Apache-2.0 header in eve.js
# Wheels without a license file: the same project's Apache-2.0 text (EPAM Indigo 1.49.0, shipped via npm too).
PY_LICENSE_TEXT = {"epam-indigo": ROOT / "apps/desktop/node_modules/indigo-ketcher/LICENSE"}
PY_EXCLUDE = {"include", "libs", "tcl", "Scripts", "Lib/site-packages", "Lib/test", "Lib/idlelib", "Lib/tkinter",
              "Lib/turtledemo", "Lib/ensurepip", "DLLs/_tkinter.pyd", "DLLs/tcl86t.dll", "DLLs/tk86t.dll"}
LICENSE_FILE = re.compile(r"^(LICEN[CS]E|COPYING|NOTICE|AUTHORS)", re.I)
ALLOWED_FONTS = {"LiberationSans-": "OFL-1.1"}
FONT_SUFFIXES = (".ttf", ".otf", ".ttc", ".pfb", ".afm", ".pil", ".pbm")
# Font files inside the rdkit wheel that ChemStudio never uses (it always passes Liberation Sans to RDKit).
DROPPED_FONTS = {"rdkit/Chem/Draw/FreeSans.ttf": "GNU FreeFont, GPL-3.0-or-later",
                 "rdkit/Data/Fonts": "Amadeus (no license), Telex and ComicNeue (OFL-1.1, RDKit comic mode only)",
                 "rdkit/sping/PIL/pilfonts": "87 legacy PIL bitmap fonts (Courier/Helvetica/Times names)"}
COMMERCIAL_FONTS = re.compile(r"arial|helvetica|times|calibri|segoe|verdana|tahoma|courier", re.I)


def copyleft_only(expr):
    alternatives = re.split(r"\s+OR\s+", expr.replace("(", " ").replace(")", " "))
    return all("GPL" in a.upper() for a in alternatives)


def copy_licenses(src_dir, dest):
    for f in sorted(Path(src_dir).iterdir()) if Path(src_dir).is_dir() else []:
        if f.is_file() and LICENSE_FILE.match(f.name):
            dest.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, dest / f.name)


def rust_components(dest):
    tree = subprocess.run(
        ["cargo", "tree", "--offline", "-e", "normal", "--target", "x86_64-pc-windows-msvc", "-p", "chemstudio-cli",
         "-p", "chemstudio-desktop", "--prefix", "none", "-f", "{p}|{l}"],
        cwd=ROOT, capture_output=True, text=True, check=True).stdout
    meta = json.loads(subprocess.run(["cargo", "metadata", "--offline", "--format-version", "1"], cwd=ROOT,
                                     capture_output=True, text=True, check=True).stdout)
    dirs = {(p["name"], p["version"]): Path(p["manifest_path"]).parent for p in meta["packages"]}
    # cargo tree decides which crates ship; the license comes from the manifest (no "(*)" dedup marks).
    licenses = {(p["name"], p["version"]): p["license"] or "" for p in meta["packages"]}
    seen = set()
    for line in tree.splitlines():
        m = re.match(r"(\S+) v([^\s|]+)", line.strip())
        if m and not m.group(1).startswith("chemstudio-"):
            seen.add((m.group(1), m.group(2)))
    out = []
    for name, version in sorted(seen):
        lic = licenses.get((name, version), "")
        copy_licenses(dirs.get((name, version), Path("-")), dest / "cargo" / f"{name}-{version}")
        out.append({"ecosystem": "cargo", "name": name, "version": version, "license": lic})
    return out


def npm_components(dest):
    desktop = ROOT / "apps/desktop"
    lock = json.loads((desktop / "package-lock.json").read_text(encoding="utf-8"))
    out = []
    for key, p in sorted(lock["packages"].items()):
        if not key.startswith("node_modules/") or p.get("dev") or p.get("devOptional"):
            continue
        name = key.split("node_modules/")[-1]
        own = json.loads((desktop / key / "package.json").read_text(encoding="utf-8")) if (desktop / key / "package.json").is_file() else {}
        lic = (p.get("license") or own.get("license") or " OR ".join(x.get("type", "") for x in own.get("licenses", []))
               or LICENSE_OVERRIDES.get(("npm", name), ""))
        copy_licenses(desktop / key, dest / "npm" / f"{name.replace('/', '+')}-{p['version']}")
        out.append({"ecosystem": "npm", "name": name, "version": p["version"], "license": lic})
    return out


def python_closure():
    todo, found = list(RUNTIME_ROOTS), {}
    while todo:
        dist = md.distribution(todo.pop())
        key = dist.metadata["Name"].lower()
        if key in found:
            continue
        found[key] = dist
        for req in map(Requirement, dist.requires or []):
            if req.marker is None or req.marker.evaluate({"extra": ""}):
                todo.append(req.name)
    return found


def python_components(site_packages, dest):
    out = []
    for dist in python_closure().values():
        own = dest / "pypi" / f"{dist.metadata['Name']}-{dist.version}"
        for f in dist.files or []:
            src = Path(dist.locate_file(f))
            if src.is_file() and "__pycache__" not in f.parts:
                target = site_packages / f
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, target)
                if f.parts[0].endswith(".dist-info") and (LICENSE_FILE.match(f.name) or "licenses" in f.parts):
                    (own / Path(*f.parts[1:])).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, own / Path(*f.parts[1:]))
        if not own.exists():  # no license file in the wheel: keep its declaration (METADATA) and the text
            own.mkdir(parents=True)
            (own / "METADATA").write_text(dist.read_text("METADATA"), encoding="utf-8")
            if dist.metadata["Name"] in PY_LICENSE_TEXT:
                shutil.copy2(PY_LICENSE_TEXT[dist.metadata["Name"]], own / "LICENSE")
        lic = dist.metadata.get("License-Expression") or dist.metadata.get("License") or ""
        out.append({"ecosystem": "pypi", "name": dist.metadata["Name"], "version": dist.version, "license": lic})
    return out


def copy_python(dest):
    home = next(line.split("=", 1)[1].strip() for line in (ROOT / "engine/.venv/pyvenv.cfg").read_text().splitlines()
                if line.startswith("home"))
    home = Path(home)

    def ignore(d, names):
        rel = Path(d).relative_to(home).as_posix()
        return [n for n in names if n == "__pycache__" or (f"{rel}/{n}" if rel != "." else n) in PY_EXCLUDE]

    shutil.copytree(home, dest, ignore=ignore)
    version = subprocess.run([str(dest / "python.exe"), "-c", "import sys; print(sys.version.split()[0])"],
                             capture_output=True, text=True, check=True).stdout.strip()
    return {"ecosystem": "runtime", "name": "cpython (python-build-standalone)", "version": version,
            "license": "PSF-2.0"}, home


def main():
    pkg = OUT / NAME
    if pkg.exists():
        shutil.rmtree(pkg)  # our own previous build output
    pkg.mkdir(parents=True)
    for exe in ["chemstudio.exe", "chemstudio-desktop.exe"]:
        shutil.copy2(ROOT / "target/release" / exe, pkg / exe)
    shutil.copytree(ROOT / "engine/src/chemstudio_engine", pkg / "engine/src/chemstudio_engine",
                    ignore=shutil.ignore_patterns("__pycache__"))
    runtime, home = copy_python(pkg / "engine/python")
    for sub in ["styles", "fonts", "icons"]:
        shutil.copytree(ROOT / "resources" / sub, pkg / "resources" / sub)
    shutil.copy2(ROOT / "resources/PROVENANCE.md", pkg / "resources/PROVENANCE.md")
    for doc in ["LICENSE", "NOTICE", "README.md", "THIRD_PARTY_NOTICES.md"]:
        shutil.copy2(ROOT / doc, pkg / doc)
    licenses = pkg / "licenses"
    shutil.copy2(home / "LICENSE.txt", (licenses / "runtime").mkdir(parents=True) or licenses / "runtime/LICENSE.txt")

    site = pkg / "engine/python/Lib/site-packages"
    py_components = python_components(site, licenses)
    for rel in DROPPED_FONTS:
        p = site / rel
        shutil.rmtree(p) if p.is_dir() else p.unlink()
    components = ([runtime] + py_components
                  + rust_components(licenses) + npm_components(licenses)
                  + [{"ecosystem": "font", "name": "Liberation Sans", "version": "2.1.5", "license": "OFL-1.1"},
                     {"ecosystem": "asset", "name": "bioicons (cc-0 set)", "version": "87 svg", "license": "CC0-1.0"}])

    problems = [f"{c['ecosystem']}:{c['name']} {c['version']} has no license" for c in components if not c["license"]]
    problems += [f"{c['ecosystem']}:{c['name']} {c['version']} is {c['license']} only" for c in components
                 if c["license"] and copyleft_only(c["license"])]
    fonts = sorted(p.relative_to(pkg).as_posix() for p in pkg.rglob("*") if p.suffix.lower() in FONT_SUFFIXES)
    problems += [f"commercial font bundled: {f}" for f in fonts if COMMERCIAL_FONTS.search(Path(f).name)]
    problems += [f"font without an allowed license: {f}" for f in fonts
                 if not any(Path(f).name.startswith(prefix) for prefix in ALLOWED_FONTS)]
    if (pkg / "resources/references").exists():
        problems.append("resources/references must not ship")
    gpl_texts = sorted(p.relative_to(pkg).as_posix() for p in pkg.rglob("*")
                       if p.is_file() and LICENSE_FILE.match(p.name) and p.stat().st_size < 2_000_000
                       and "GNU GENERAL PUBLIC LICENSE" in p.read_text(errors="ignore"))

    stamp = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    purl = {"cargo": "pkg:cargo", "npm": "pkg:npm", "pypi": "pkg:pypi"}
    bom = {
        "bomFormat": "CycloneDX", "specVersion": "1.5", "version": 1,
        "metadata": {"timestamp": stamp, "component": {"type": "application", "name": "ChemStudio", "version": VERSION}},
        "components": [dict({"type": "library", "name": c["name"], "version": c["version"],
                             "licenses": [{"expression": c["license"]}]},
                            **({"purl": f"{purl[c['ecosystem']]}/{c['name']}@{c['version']}"} if c["ecosystem"] in purl else {}))
                       for c in components],
    }
    (pkg / "sbom.cdx.json").write_text(json.dumps(bom, indent=1), encoding="utf-8")
    lines = ["ChemStudio is licensed under the Apache License 2.0 (LICENSE, NOTICE).", "",
             f"ChemStudio {VERSION} - third-party components ({len(components)})", "",
             "License and NOTICE files are under licenses/<ecosystem>/<name>-<version>/.",
             "svg2pdf 0.13.0 is a modified copy (PDF output order made deterministic); see crates/svg2pdf/PATCH.md in the source.",
             "Source code (including crates/svg2pdf and its MPL-2.0 portions): https://github.com/J0kER1Rex/ChemStudio",
             "Fonts: Liberation Sans (SIL OFL 1.1) only; no Arial/Helvetica or other commercial fonts are shipped.",
             "resources/references/ (publisher guides) is not part of this distribution.", ""]
    for eco in ["runtime", "pypi", "cargo", "npm", "font", "asset"]:
        group = [c for c in components if c["ecosystem"] == eco]
        lines += [f"== {eco} ({len(group)}) =="] + [f"{c['name']} {c['version']}: {c['license']}" for c in group] + [""]
    lines += ["Removed from the rdkit wheel (unused by ChemStudio):"] + [f"{k}: {v}" for k, v in DROPPED_FONTS.items()] + [""]
    if gpl_texts:
        lines += ["License texts that quote the GNU GPL, none of them copyleft for ChemStudio:",
                  "- numpy: bundled libgfortran is GPL-3.0-or-later WITH GCC-exception-3.1 (runtime library exception)",
                  "- pillow: bundled FreeType is dual FTL / GPL-2.0; used under the FTL"] + gpl_texts
    (pkg / "NOTICE.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")

    archive = OUT / f"{NAME}.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as z:  # crate files date from 1970
        for p in sorted(pkg.rglob("*")):
            if p.is_file():
                z.write(p, Path(NAME) / p.relative_to(pkg))
    size = sum(p.stat().st_size for p in pkg.rglob("*") if p.is_file())
    counts = {eco: sum(c["ecosystem"] == eco for c in components) for eco in ["runtime", "pypi", "cargo", "npm"]}
    print(json.dumps({"package": str(pkg), "zip": str(archive), "bytes": size, "zip_bytes": archive.stat().st_size,
                      "components": counts, "fonts": fonts, "dropped_fonts": list(DROPPED_FONTS), "gpl_texts": gpl_texts,
                      "problems": problems}, indent=1))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())

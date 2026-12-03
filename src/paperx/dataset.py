"""Package a paper's extracted numbers as a validation dataset with provenance.

`paperx dataset KEY [KEY ...] -o OUTDIR` writes:
  OUTDIR/figure_data.csv   every digitized chart value, long format, one provenance block per row
  OUTDIR/tables/<KEY>_Tn.csv  each table, as verified (corrected where Claude corrected it)
  OUTDIR/provenance.json   per paper: citation, DOI, source hash, tool versions; per item: page,
                           caption, verification status, reading precision
  OUTDIR/README.md         what the columns mean and how far to trust them

Only items that passed verification (as extracted or after correction) are included unless
--include-unverified is given, in which case their status column says so.
"""
from __future__ import annotations

import csv
import json
import shutil
from pathlib import Path

from .figdata import normalize_panel, series_axes

OK = ("pass", "pass_after_correction")


def _cite(meta: dict) -> str:
    """Author-year citation. Zotero's creators and date come first (they keep name particles such as
    'van der' and use the publication year); then a year in a Zotero-style file name
    ('Author - 2015 - Title.pdf'); then Crossref, whose 'issued' year is often the online-first year."""
    import re

    from .zotero import lookup

    z = lookup(meta.get("source_sha256") or "") or {}
    m = re.search(r" - ((?:19|20)\d\d) - ", meta.get("source_file") or "")
    authors = z.get("authors") or [a.split()[-1] for a in meta.get("authors") or [] if a.strip()]
    year = z.get("year") or (int(m.group(1)) if m else None) or meta.get("year")
    if not authors:
        return f"{(meta.get('title') or meta.get('source_file') or '?')[:40]} ({year or 'n.d.'})"
    etal = " et al." if len(authors) > 2 else (f" and {authors[1]}" if len(authors) == 2 else "")
    return f"{authors[0]}{etal} ({year or 'n.d.'})"


def build(archive: Path, keys: list[str], outdir: Path, include_unverified: bool = False,
          with_papers: bool = False) -> dict:
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "tables").mkdir(exist_ok=True)
    (outdir / "replots").mkdir(exist_ok=True)
    prov = {"papers": []}
    n_rows = n_tables = 0
    with open(outdir / "figure_data.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["citation", "doi", "archive_key", "figure", "page", "panel", "panel_title", "series",
                    "x", "x_label", "x_unit", "x_scale", "x_inverted", "y", "y_label", "y_unit", "y_scale",
                    "y_inverted", "y_low", "y_high",
                    "read_precision", "verification"])
        for key in keys:
            folder = archive / key
            meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
            cite = _cite(meta)
            paper = {"archive_key": key, "citation": cite, "title": meta.get("title"), "doi": meta.get("doi"),
                     "authors": meta.get("authors"), "year": meta.get("year"), "venue": meta.get("venue"),
                     "source_sha256": meta.get("source_sha256"), "tool_versions": meta.get("tool_versions"),
                     "figures": [], "tables": []}
            for dj in sorted((folder / "figures").glob("F*.data.json")):
                d = json.loads(dj.read_text(encoding="utf-8"))
                fid = d["figure"]
                fmeta = json.loads((folder / "figures" / f"{fid}.json").read_text(encoding="utf-8"))
                if d["status"] not in OK and not include_unverified:
                    continue
                label = f"{(fmeta.get('label') or 'figure').capitalize()} {fmeta.get('number') or '?'}"
                rp = folder / "figures" / f"{fid}.replot.png"
                if rp.exists():  # original | re-plot, for checking a series by eye
                    shutil.copyfile(rp, outdir / "replots" / f"{key}_{fid}.png")
                paper["figures"].append({"figure": label, "id": fid, "page": fmeta.get("page"), "caption": d.get("caption"),
                                         "verification": d["status"], "approximate": True,
                                         "panels": [{"panel": p["panel"], "axes": normalize_panel(p)["axes"],
                                                     "read_precision": p["read_precision"], "notes": p["notes"]}
                                                    for p in d["panels"]]})
                for p in d["panels"]:
                    for s in p["series"]:
                        xa, ya = series_axes(p, s)
                        for pt in s["points"]:
                            w.writerow([cite, meta.get("doi") or "", key, label, fmeta.get("page"), p["panel"], p["title"],
                                        s["name"], pt["x"], xa.get("label", ""), xa.get("unit", ""), xa.get("scale", ""),
                                        bool(xa.get("inverted")), pt["y"], ya.get("label", ""), ya.get("unit", ""),
                                        ya.get("scale", ""), bool(ya.get("inverted")),
                                        "" if pt["y_low"] is None else pt["y_low"],
                                        "" if pt["y_high"] is None else pt["y_high"], p["read_precision"], d["status"]])
                            n_rows += 1
            for tj in sorted((folder / "tables").glob("T*.json")):
                if not tj.stem[1:].isdigit():
                    continue
                t = json.loads(tj.read_text(encoding="utf-8"))
                st = (t.get("verification") or {}).get("status")
                if st not in OK and not include_unverified:
                    continue
                name = f"{key}_{t['id']}.csv"
                shutil.copyfile(folder / "tables" / f"{t['id']}.csv", outdir / "tables" / name)
                paper["tables"].append({"table": f"Table {t.get('number') or '?'}", "file": f"tables/{name}",
                                        "page": t.get("page"), "caption": t.get("caption"), "verification": st,
                                        "corrected_by_claude": bool(t.get("corrected"))})
                n_tables += 1
            prov["papers"].append(paper)
    (outdir / "provenance.json").write_text(json.dumps(prov, indent=1, ensure_ascii=False), encoding="utf-8")
    (outdir / "README.md").write_text(README.format(n_rows=n_rows, n_tables=n_tables,
                                                    papers="\n".join(f"- {p['citation']}: {p['title']} "
                                                                     f"(doi:{p['doi']})" for p in prov["papers"])),
                                      encoding="utf-8")
    out = {"figure_rows": n_rows, "tables": n_tables, "papers": len(prov["papers"]), "out": str(outdir)}
    if with_papers:
        out["paper_folders"] = export_papers(archive, keys, outdir)
    return out


def _folder_name(meta: dict, key: str) -> str:
    cite = _cite(meta)
    first = "".join(c for c in cite.split(" et al.")[0].split(" and ")[0].split(" (")[0] if c.isalnum()) or "paper"
    m = __import__("re").search(r"\((\d{4})\)", cite)
    year = m.group(1) if m else (meta.get("year") or "nd")
    return f"{first}{year}_{key}"


def export_papers(archive: Path, keys: list[str], outdir: Path) -> list[str]:
    """Copy each paper's archive folder (without raw/) into OUTDIR/papers/<Author><year>_<KEY>/ and
    write OUTDIR/INDEX.md: one section per paper with its verified tables, equations and figures."""
    from .figdata import normalize_panel  # noqa: F401  (keeps import cycle explicit)

    papers_dir = outdir / "papers"
    papers_dir.mkdir(parents=True, exist_ok=True)
    lines = ["# Index of extracted papers", "",
             "One section per paper. Status words: `pass` (verified against the page image as extracted), "
             "`pass_after_correction` (re-read from the image by Claude, then verified by a fresh check), "
             "`fail` / `uncertain` / `unverified` (do not rely on it without checking the page image).", ""]
    names = []
    for key in keys:
        folder = archive / key
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        name = _folder_name(meta, key)
        dest = papers_dir / name
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(folder, dest, ignore=shutil.ignore_patterns("raw", "*.extracted.csv", "*.correction_attempt.csv"))
        names.append(name)
        vr = json.loads((folder / "verify_report.json").read_text(encoding="utf-8"))
        own = lambda p: p.stem[1:].isdigit()  # noqa: E731
        tabs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted((folder / "tables").glob("T*.json"),
                                                                           key=lambda p: p.stem) if own(p)]
        figs = [json.loads(p.read_text(encoding="utf-8")) for p in (folder / "figures").glob("F*.json") if own(p)]
        figs.sort(key=lambda m: int(m["id"][1:]))
        eqs = json.loads((folder / "equations.json").read_text(encoding="utf-8")) if (folder / "equations.json").exists() else []
        st = lambda m: (m.get("verification") or {}).get("status", "unverified")  # noqa: E731
        stats = meta.get("stats") or {}
        title = " ".join((meta.get("title") or meta.get("source_file") or "").split())
        lines += [f"## {_cite(meta)}: {title}", "",
                  f"- Folder: `papers/{name}/` (body text in `paper.md`; tables in `tables/`; equations in "
                  f"`equations.json`; figures and chart data in `figures/`; references in `references.bib`)",
                  f"- DOI: {meta.get('doi') or 'none found'}; {meta.get('pages')} pages; source file `{meta.get('source_file')}`",
                  f"- Tables: {sum(st(t) in OK for t in tabs)} of {len(tabs)} verified. "
                  f"Display equations: {sum(st(e) in OK for e in eqs)} of {len(eqs)} verified. "
                  f"References: {stats.get('doi_verified', 0)} of {stats.get('references', 0)} matched to a DOI.", ""]
        if tabs:
            lines.append("| Table | Page | Status | Caption |")
            lines.append("|---|---|---|---|")
            for t in tabs:
                lines.append(f"| `tables/{t['id']}.csv` (Table {t.get('number') or '?'}) | {t.get('page')} | {st(t)} | "
                             f"{(t.get('caption') or '').replace('|', '/')[:150]} |")
            lines.append("")
        numbered = [m for m in figs if m.get("number") or (m.get("data") or {}).get("points")]
        if numbered:
            lines.append("| Figure | Page | Chart data | Caption |")
            lines.append("|---|---|---|---|")
            for m in numbered:
                d = m.get("data") or {}
                if d.get("points"):
                    data = f"{d['status']}, {d['points']} values in `figures/{m['id']}.data.csv`"
                elif d:
                    data = d.get("status", "")
                else:
                    data = "not read"
                label = f"{(m.get('label') or 'figure').capitalize()} {m.get('number') or '(unnumbered)'}"
                lines.append(f"| `figures/{m['id']}.png` ({label}) | {m.get('page')} | {data} | "
                             f"{(m.get('caption') or '').replace('|', '/')[:150]} |")
            lines.append("")
        open_err = [f for f in vr["flags"] if f["severity"] == "error"]
        if open_err:
            lines.append("Open problems:")
            lines += [f"- {f['item']}: {f['reason'][:220]}" for f in open_err]
            lines.append("")
    (outdir / "INDEX.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return names


def make_zip(outdir: Path, zip_path: Path) -> dict:
    """Zip OUTDIR (deflated). Returns file count and size."""
    import zipfile

    zip_path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for p in sorted(outdir.rglob("*")):
            if p.is_file():
                z.write(p, Path(outdir.name) / p.relative_to(outdir))
                n += 1
    return {"zip": str(zip_path), "files": n, "bytes": zip_path.stat().st_size}


README = """# Validation data extracted with paperx

Papers:
{papers}

## figure_data.csv ({n_rows} rows)

Values read from chart images. They are approximate: each value was read against the axis ticks by
Claude, re-plotted, and the re-plot was compared with the original figure by a separate Claude call.
`verification` is `pass` (matched on the first check) or `pass_after_correction` (matched after
Claude re-read the chart). `read_precision` is the model's own estimate of reading precision for that panel.
On a benchmark of six charts drawn from known data (bench/figdata_bench.py), every point was found;
median error was 0.0 to 0.24% of the axis range and the largest single error 1.5%. Real figures, and
especially scans and crowded plots, are harder: check the re-plot images in `replots/` before relying
on a series, and read each panel's `notes` in provenance.json (overlapping curves, detection limits,
axis caveats). Data re-plotted from other studies (for example experimental points) should be cited
to their original source.

Columns: citation, doi, archive_key, figure, page, panel, panel_title, series, x, x_label, x_unit,
x_scale (linear/log/categorical), x_inverted, y, y_label, y_unit, y_scale, y_inverted, y_low/y_high (error-bar ends as read,
blank if none drawn), read_precision, verification.

## tables/ ({n_tables} files)

Tables as verified against the page image. Tables marked `corrected_by_claude` in provenance.json were
rewritten from the image after the parser's version failed the check, and then passed a fresh check.

## replots/

For every figure in figure_data.csv: the original chart (left) beside a re-plot of the extracted values
(right). Look here before relying on a series.

## provenance.json

Per paper: citation, DOI, source PDF SHA-256, tool versions. Per item: page, caption, verification status.
Cite the original papers, not this file.
"""

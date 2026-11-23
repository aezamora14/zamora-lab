#!/usr/bin/env python3
"""
Check PubMed for new publications and add them to assets/site-data.js.

Run by .github/workflows/update-publications.yml once a week; can also be run
by hand from the repository root:

    python3 scripts/update_publications.py

It only ever ADDS entries. Papers already on the site (matched by PubMed ID)
are left exactly as they are, so hand edits to titles or journal names are
never overwritten. To keep a paper off the site for good (for example one by
a different author with the same name), add its PubMed ID to
scripts/publications-ignore.txt.
"""
import html
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

# ── Settings ────────────────────────────────────────────────────────────────
SEARCH_TERM = "Zamora AE[Author]"          # the PubMed search that defines "my papers"
DATA_FILE = Path("assets/site-data.js")
IGNORE_FILE = Path("scripts/publications-ignore.txt")
SUMMARY_FILE = Path("new-publications.md")  # read by the workflow for the pull-request text

# Preferred display names, keyed by PubMed's journal abbreviation. Journals not
# listed here are shown with PubMed's full name in title case.
JOURNAL_NAMES = {
    "Blood": "Blood",
    "Blood Adv": "Blood Advances",
    "J Immunother Cancer": "Journal for ImmunoTherapy of Cancer",
    "Int J Mol Sci": "International Journal of Molecular Sciences",
    "Front Immunol": "Frontiers in Immunology",
    "Front Mol Med": "Frontiers in Molecular Medicine",
    "Front Oncol": "Frontiers in Oncology",
    "Nat Immunol": "Nature Immunology",
    "Nat Med": "Nature Medicine",
    "J Clin Oncol": "Journal of Clinical Oncology",
    "Sci Transl Med": "Science Translational Medicine",
    "Sci Immunol": "Science Immunology",
    "J Clin Invest": "Journal of Clinical Investigation",
    "JCI Insight": "JCI Insight",
    "Cell Rep Med": "Cell Reports Medicine",
    "J Exp Med": "Journal of Experimental Medicine",
    "J Immunol": "Journal of Immunology",
    "Clin Cancer Res": "Clinical Cancer Research",
    "Bone Marrow Transplant": "Bone Marrow Transplantation",
    "bioRxiv": "bioRxiv",
    "ArXiv": "arXiv",
    "PLoS One": "PLoS One",
}

EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
SMALL_WORDS = {"a", "an", "and", "as", "at", "by", "for", "in", "of", "on", "or", "the", "to"}


def fetch_json(endpoint, **params):
    params.update(retmode="json", tool="zamora-lab-site")
    url = EUTILS + endpoint + "?" + urllib.parse.urlencode(params)
    for attempt in range(4):
        try:
            with urllib.request.urlopen(url, timeout=30) as resp:
                return json.load(resp)
        except Exception as err:  # network hiccup or rate limit: wait and retry
            if attempt == 3:
                raise
            print(f"PubMed request failed ({err}); retrying…", file=sys.stderr)
            time.sleep(3 * (attempt + 1))


def title_case(name):
    words = name.split()
    out = []
    for i, w in enumerate(words):
        if w.isupper() and len(w) > 1:            # keep acronyms such as JCI
            out.append(w)
        elif i and w.lower() in SMALL_WORDS:
            out.append(w.lower())
        else:
            out.append(w[:1].upper() + w[1:])
    return " ".join(out)


def clean_title(raw):
    t = html.unescape(re.sub(r"<[^>]+>", "", raw or "")).strip()
    t = re.sub(r"\(([+-])\)", r"\1", t)           # CD8(+) -> CD8+
    t = re.sub(r"^\[(.*)\]\.?$", r"\1", t)        # [Translated title].
    return t.rstrip(".").strip()


def journal_name(doc):
    abbr = doc.get("source", "")
    if abbr in JOURNAL_NAMES:
        return JOURNAL_NAMES[abbr]
    full = (doc.get("fulljournalname") or abbr).split(" : ")[0]
    full = re.sub(r"\s*\([^)]*\)\s*$", "", full)  # drop "(Baltimore, Md. : 1950)"
    return title_case(full)


def to_entry(pmid, doc):
    types = doc.get("pubtype", [])
    kind = "preprint" if "Preprint" in types else "review" if "Review" in types else "article"
    ids = {a.get("idtype"): a.get("value") for a in doc.get("articleids", [])}
    year = int((doc.get("pubdate") or doc.get("epubdate") or "0")[:4] or 0)
    entry = {
        "year": year,
        "type": kind,
        "title": clean_title(doc.get("title")),
        "authors": ", ".join(a["name"] for a in doc.get("authors", []) if a.get("authtype", "Author") == "Author"),
        "journal": journal_name(doc),
        "pmid": pmid,
    }
    if ids.get("doi"):
        entry["doi"] = ids["doi"]
    if ids.get("pmc"):
        entry["pmc"] = ids["pmc"]
    return entry, doc.get("sortpubdate", "")


def to_js(entry):
    parts = []
    for key, value in entry.items():
        parts.append(f"{key}: {value}" if key == "year" else f"{key}: {json.dumps(value, ensure_ascii=False)}")
    return "    { " + ", ".join(parts) + " },\n"


def main():
    data = DATA_FILE.read_text(encoding="utf-8")
    on_site = set(re.findall(r'pmid:\s*"(\d+)"', data))
    ignored = set()
    if IGNORE_FILE.exists():
        for line in IGNORE_FILE.read_text(encoding="utf-8").splitlines():
            line = line.split("#")[0].strip()
            if line:
                ignored.add(line)

    found = fetch_json("esearch.fcgi", db="pubmed", term=SEARCH_TERM, retmax=500)["esearchresult"]["idlist"]
    new_ids = [p for p in found if p not in on_site and p not in ignored]
    print(f"PubMed lists {len(found)} papers; {len(on_site)} already on the site; {len(new_ids)} new.")
    if SUMMARY_FILE.exists():
        SUMMARY_FILE.unlink()
    if not new_ids:
        return

    result = fetch_json("esummary.fcgi", db="pubmed", id=",".join(new_ids))["result"]
    entries = [to_entry(p, result[p]) for p in new_ids if p in result and "error" not in result[p]]
    entries.sort(key=lambda pair: pair[1], reverse=True)          # newest first

    anchor = "  publications: [\n"
    if data.count(anchor) != 1:
        sys.exit("Could not find the publications list in assets/site-data.js; nothing changed.")
    data = data.replace(anchor, anchor + "".join(to_js(e) for e, _ in entries))
    DATA_FILE.write_text(data, encoding="utf-8")

    lines = ["New on PubMed since the last check:", ""]
    for e, _ in entries:
        link = f"https://pubmed.ncbi.nlm.nih.gov/{e['pmid']}/"
        lines.append(f"- **{e['title']}**  \n  {e['authors']}  \n  *{e['journal']}* ({e['year']}) · [PubMed]({link})")
    lines += [
        "",
        "**Merge** this pull request to publish these on the lab website.",
        "",
        "If a paper is not yours, close this pull request and add its PubMed ID to "
        "`scripts/publications-ignore.txt` so it is not suggested again.",
    ]
    SUMMARY_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    for e, _ in entries:
        print(f"  + {e['pmid']}  {e['title']}")


if __name__ == "__main__":
    main()

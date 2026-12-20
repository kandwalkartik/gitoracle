"""Rebuild the bundled dashboard sample directly from the trusted M2 fixture."""
import json
from pathlib import Path

from analysis import analyze, index_sources

ROOT = Path(__file__).resolve().parents[1]


def sample():
    sources = {}
    for revision in ("base", "head"):
        path = ROOT / "tests" / "fixtures" / "change_pipeline" / revision
        sources[revision] = {file.relative_to(path).as_posix(): file.read_text(encoding="utf-8")
                             for file in sorted(path.rglob("*.py"))}
    report = analyze(index_sources(sources["base"]), index_sources(sources["head"]))
    return {"report": report, "sources": sources}


if __name__ == "__main__":
    (ROOT / "dashboard" / "sample.json").write_text(
        json.dumps(sample(), separators=(",", ":"), sort_keys=True) + "\n", encoding="utf-8")

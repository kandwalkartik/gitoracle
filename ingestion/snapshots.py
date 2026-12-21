"""Versioned, immutable source snapshots with content-addressed blob reuse."""
from __future__ import annotations

from dataclasses import asdict

from ingestion.github import AnalysisError, GitHubClient, Repository, Revision, SourceFile, decode_source
from services.storage import Store, cache_key

SNAPSHOT_CACHE_VERSION = "sources-v1"


class SnapshotReader:
    def __init__(self, github: GitHubClient, store: Store):
        self.github, self.store = github, store
        self.blobs: dict[str, tuple[int, str]] = {}
        self.snapshot_cache_hits = 0
        self.blob_cache_hits = 0

    def load_pair(self, repo: Repository, base: Revision, head: Revision) -> tuple[dict, dict]:
        # Plan both revisions first. A cached head can also supply base blobs.
        sources, pending = {}, {}
        for rev in dict.fromkeys((base, head)):
            self.github.checkpoint()
            key = cache_key([SNAPSHOT_CACHE_VERSION, repo.id, repo.full_name, asdict(rev), asdict(self.github.limits)])
            cached = self.store.get("snapshot", key)
            if cached is not None:
                self.snapshot_cache_hits += 1
                for file in cached["files"]:
                    self.blobs[file["blob_sha"]] = (file["size"], file["text"])
                sources[rev] = {f["path"]: f["text"] for f in cached["files"]}
            else:
                pending[rev] = (key, self.github.files(repo, rev))

        missing = {file.blob_sha for _, files in pending.values() for file in files
                   if file.blob_sha not in self.blobs}
        self.github.check_blob_budget(len(missing))
        for rev, (key, files) in pending.items():
            sources[rev] = self._download(repo, key, files)
        return sources[base], sources[head]

    def _download(self, repo: Repository, key: str, entries: tuple[SourceFile, ...]) -> dict[str, str]:
        files, text_bytes = [], 0
        for file in entries:
            self.github.checkpoint()
            previous = self.blobs.get(file.blob_sha)
            if previous is not None:
                size, text = previous
                if size != file.size:
                    raise AnalysisError("BLOB_MISMATCH", "Same Git blob has inconsistent size")
                self.blob_cache_hits += 1
            else:
                raw = self.github.blob(repo, file)
                text = decode_source(raw)
                self.blobs[file.blob_sha] = (len(raw), text)
            try:
                decoded_size = len(text.encode("utf-8"))
            except UnicodeError:
                raise AnalysisError("SOURCE_ENCODING", "A Python source file has unsupported Unicode") from None
            text_bytes += decoded_size
            if decoded_size > self.github.limits.max_file_bytes or text_bytes > self.github.limits.max_total_bytes:
                raise AnalysisError("SOURCE_LIMIT", "Decoded source exceeds configured byte limits")
            files.append({**asdict(file), "text": text})
        self.store.put("snapshot", key, {"files": files})
        return {f["path"]: f["text"] for f in files}

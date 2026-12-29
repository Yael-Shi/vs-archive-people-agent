"""Resumable, private per-body predictions for offline mention comparisons.

Keep the cache outside the checkout. Only the detector receives segments.
Store proposals so a resume can verify all derived evidence before paid work.
"""

from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

from vs_archive_people.artifacts.io import (
    read_json,
    sha256_bytes,
    sha256_json,
    write_json_atomic,
)
from vs_archive_people.find_mentions.align import align_proposals
from vs_archive_people.find_mentions.candidates import parse_candidate_payload
from vs_archive_people.find_mentions.gemini import (
    MAX_BATCH_CODE_POINTS,
    MODEL_NAME,
    prompt_sha256,
)
from vs_archive_people.find_mentions.proposals import SemanticDetector, SemanticProposal
from vs_archive_people.find_mentions.run import _detect_body
from vs_archive_people.find_mentions.segment import Segment, segment_body


@dataclass(frozen=True)
class Body:
    archive_item_id: int
    evidence_source: str
    text: str

    def segments(self) -> list[Segment]:
        segments = segment_body(self.text)
        if not segments or len(self.text) >= MAX_BATCH_CODE_POINTS:
            raise ValueError("Expected a single nonempty detector batch")
        return segments


@dataclass
class _Replay:
    proposals: list[SemanticProposal]

    def detect(self, segments: list[Segment]) -> list[SemanticProposal]:
        return self.proposals


def _record(body: Body, candidates: list[dict], run_hash: str) -> dict:
    proposals = parse_candidate_payload({"candidates": candidates})
    mentions, notes = _detect_body(
        body.text,
        [],
        _Replay(proposals),
        archive_item_id=body.archive_item_id,
        evidence_source=body.evidence_source,
    )
    # The official mention output omits the ranges needed for independent catalog replay.
    _, _, ranges = align_proposals(body.text, body.segments(), proposals)
    return {
        "archive_item_id": body.archive_item_id,
        "evidence_source": body.evidence_source,
        "text_sha256": sha256_bytes(body.text.encode()),
        "model": MODEL_NAME,
        "prompt": prompt_sha256(),
        "run_sha256": run_hash,
        "candidates": candidates,
        "candidates_sha256": sha256_json(candidates),
        "mentions": mentions,
        "diagnostics": notes,
        "non_person_ranges": [list(pair) for pair in ranges],
    }


def _check_local(body: Body, local: dict) -> None:
    if (
        type(body.archive_item_id) is not int
        or type(local["archive_item_id"]) is not int
    ):
        raise ValueError("Invalid item ID")
    if local["archive_item_id"] != body.archive_item_id or local[
        "text_sha256"
    ] != sha256_bytes(body.text.encode()):
        raise ValueError("Local predictions belong to another body")
    for key in ("original", "known", "joint"):
        seen = set()
        for start, end in local[key]:
            if (
                type(start) is not int
                or type(end) is not int
                or not 0 <= start < end <= len(body.text)
                or not body.text[start:end].strip()
                or (start, end) in seen
            ):
                raise ValueError(f"Invalid {key} span for {body.archive_item_id}")
            seen.add((start, end))


def predict_batch(
    bodies: list[Body],
    local: list[dict],
    folder: Path,
    run_hash: str,
    *,
    detector_factory: Callable[[], SemanticDetector] | None = None,
) -> dict[int, dict]:
    """Preflight the entire batch. With no factory, only read and replay."""
    if not run_hash or any(
        type(b.archive_item_id) is not int or not b.evidence_source.strip()
        for b in bodies
    ):
        raise ValueError("Missing run or body provenance")
    ids = {body.archive_item_id for body in bodies}
    if not bodies or len(ids) != len(bodies) or len(local) != len(bodies):
        raise ValueError("Expected one local result per body")
    by_id = {row["archive_item_id"]: row for row in local}
    if by_id.keys() != ids:
        raise ValueError("Unexpected local item IDs")
    paths = {i: folder / f"{i}.json" for i in ids}
    if folder.exists() and (
        not folder.is_dir() or set(folder.glob("*.json")) - set(paths.values())
    ):
        raise ValueError("Unexpected cache entries")
    results = {}
    pending = []
    for body in bodies:
        i = body.archive_item_id
        _check_local(body, by_id[i])
        body.segments()
        path = paths[i]
        if not path.exists():
            pending.append(body)
            continue
        row = read_json(path)
        expected = _record(body, row["candidates"], run_hash)
        if sha256_json(row) != sha256_json(expected):
            raise ValueError(f"Inconsistent cached result for {i}")
        results[i] = row

    if pending and detector_factory is not None:
        detector: SemanticDetector = detector_factory()
        for body in pending:
            print("Processing", body.archive_item_id, flush=True)
            proposals = detector.detect(body.segments())
            candidates = [asdict(p) for p in proposals]
            row = _record(body, candidates, run_hash)
            write_json_atomic(paths[body.archive_item_id], row)
            results[body.archive_item_id] = row
    return results

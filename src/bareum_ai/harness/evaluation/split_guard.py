"""채점 전에 확인하는 분할 보호와 파일 사이 일관성."""

import unicodedata
from collections.abc import Iterable, Sequence

from bareum_ai.harness.split_integrity import check_manifest

from .catalog import Catalog
from .errors import InputError, SplitError
from .inputs import AnswerSet, DocKey, RunRecord

SELECTABLE_SPLITS = ("dev", "test")


def select_split(answer_sets: Sequence[AnswerSet], manifest: object, split: str) -> list[AnswerSet]:
    """요청한 분할의 정답 파일만 돌려준다. 모든 정답 파일을 먼저 검사한다."""
    violations = check_manifest(manifest)
    if violations:
        details = "; ".join(f"{v.code} {v.group or ''} {v.reason}" for v in violations)
        raise SplitError(f"분할 무결성 검사 위반 {len(violations)}건: {details}")
    if split not in SELECTABLE_SPLITS:
        raise SplitError(f"측정할 수 없는 분할입니다: {split}")
    groups = _groups(manifest)
    selected = []
    for found in answer_sets:
        items = (*found.answers, *found.coverage)
        splits = {_split_of(item.doc, item.source, groups) for item in items}
        if "cbr" in splits:
            raise SplitError(f"{found.name}: cbr 분할 문서는 측정에 쓸 수 없습니다")
        if len(splits) > 1:
            raise SplitError(f"{found.name}: 한 정답 파일에 여러 분할이 섞였습니다: {sorted(splits)}")
        if splits == {split}:
            selected.append(found)
    if not selected:
        raise SplitError(f"{split} 분할의 정답 파일이 없습니다")
    return selected


def check_rows_split(rows: Iterable, manifest: dict, split: str) -> None:
    """예측·처리 시간 줄이 모두 요청한 분할의 문서인지 확인한다. select_split 뒤에 부른다."""
    groups = _groups(manifest)
    for row in rows:
        found = _split_of(row.doc, row.source, groups)
        if found != split:
            raise SplitError(f"{row.source}: {split} 측정에 {found} 분할 문서가 있습니다: {row.doc}")


def categories(manifest: dict) -> dict[str, str]:
    """group_id -> 문서 유형(manifest category). 둘 다 NFC. select_split 뒤에 부른다."""
    return {_nfc(g["group_id"]): _nfc(g["category"]) for g in manifest["groups"]}


def check_consistency(
    answer_sets: Sequence[AnswerSet],
    predictions: Sequence,
    runs: Sequence[RunRecord],
    catalog: Catalog,
    doc_types: dict[str, str],
) -> None:
    answers = [a for s in answer_sets for a in s.answers]
    coverage = [c for s in answer_sets for c in s.coverage]
    _check_one_document_per_instance((*answers, *coverage, *predictions, *runs))
    _check_unique(answers, lambda a: a.label_id, "같은 label_id가 두 번 있습니다")
    _check_unique(
        [a for a in answers if catalog.is_exact(a.rule_id)],
        _position,
        "같은 위치에 정답이 둘 이상입니다",
    )
    _check_unique(
        [p for p in predictions if catalog.is_exact(p.rule_id)],
        _position,
        "같은 위치에 예측이 둘 이상입니다",
    )
    for a in answers:
        if a.doc_type != doc_types[a.doc[0]]:
            raise InputError(
                f"{a.source}: doc_type이 manifest category와 다릅니다: "
                f"{a.doc_type} != {doc_types[a.doc[0]]}"
            )


def completed_runs(
    answer_sets: Sequence[AnswerSet], predictions: Sequence, runs: Sequence[RunRecord]
) -> list[RunRecord]:
    """채점에 쓰는 모든 문서(정답·범위·예측)의 완료 기록을 돌려준다. 하나라도 없으면 중단한다.

    실행하지 않은 문서를 '예측 없음'으로 채점하면 놓침과 정상 판정이 섞여 들어간다.
    """
    needed = {}
    for s in answer_sets:
        for item in (*s.answers, *s.coverage):
            needed.setdefault(item.instance_id, item.source)
    for p in predictions:
        needed.setdefault(p.instance_id, p.source)

    completed = {r.instance_id: r for r in runs if r.status == "completed"}
    missing = [f"{i} ({source})" for i, source in needed.items() if i not in completed]
    if missing:
        raise InputError(
            f"완료 기록이 없는 문서가 {len(missing)}건입니다: {', '.join(missing[:5])}"
        )
    return [completed[i] for i in needed]


def _position(item) -> tuple:
    return item.rule_id, item.instance_id, item.anchor


def _check_unique(items: Iterable, key, message: str) -> None:
    seen = {}
    for item in items:
        first = seen.setdefault(key(item), item)
        if first is not item:
            raise InputError(f"{message}: {first.source}, {item.source}")


def _check_one_document_per_instance(items: Iterable) -> None:
    """같은 instance_id는 어느 파일에서든 같은 문서, 같은 파싱 결과를 가리켜야 한다."""
    seen = {}
    for item in items:
        first = seen.setdefault(item.instance_id, item)
        for name, differs in (
            ("group_id·variant", first.doc != item.doc),
            ("parsed_sha256", first.parsed_sha256 != item.parsed_sha256),
        ):
            if differs:
                raise InputError(
                    f"같은 instance_id의 {name}가 다릅니다: "
                    f"{first.source}, {item.source} ({item.instance_id})"
                )


def _groups(manifest: dict) -> dict[str, tuple[str, set[str]]]:
    return {
        _nfc(g["group_id"]): (g["split"], {f["variant"] for f in g["files"]})
        for g in manifest["groups"]
    }


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def _split_of(doc: DocKey, source: str, groups: dict) -> str:
    group_id, variant = doc
    if group_id not in groups:
        raise SplitError(f"{source}: manifest에 없는 group_id입니다: {group_id}")
    split, variants = groups[group_id]
    if variant not in variants:
        raise SplitError(f"{source}: manifest에 없는 variant입니다: {group_id} {variant}")
    return split

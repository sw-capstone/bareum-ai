"""rules.yaml에서 채점에 필요한 값만 읽는다."""

from dataclasses import dataclass

from bareum_ai import specs

from .errors import InputError

# scope_policy.match: 위치가 같아야 하는 방식과 구간이 겹치는 정도로 맞추는 방식
EXACT_MATCHES = ("block_id", "section_id", "rule_id")
# span_overlap은 min_iou 없이 겹치기만 하면 맞춘다
OVERLAP_MATCHES = ("char_offset_overlap", "span_set_overlap", "span_overlap")


@dataclass(frozen=True)
class Rule:
    rule_id: str
    scope: str
    judgment: str
    suppresses: tuple[str, ...] = ()

    @property
    def axis(self) -> str:
        return self.rule_id.split("-", 1)[0]


@dataclass(frozen=True)
class Catalog:
    version: str
    rules: dict[str, Rule]
    scope_policy: dict[str, dict]

    def is_exact(self, rule_id: str) -> bool:
        return self.scope_policy[self.rules[rule_id].scope]["match"] not in OVERLAP_MATCHES


def load_catalog() -> Catalog:
    spec = specs.load("rules")
    rules = {
        rule_id: Rule(rule_id, body["scope"], body["judgment"], tuple(body.get("suppresses", ())))
        for rule_id, body in spec["rules"].items()
    }
    for scope, policy in spec["scope_policy"].items():
        if policy["match"] not in (*EXACT_MATCHES, *OVERLAP_MATCHES):
            raise InputError(f"rules.yaml {scope}: 알 수 없는 match 방식입니다: {policy['match']}")
    return Catalog(str(spec["meta"]["version"]), rules, spec["scope_policy"])

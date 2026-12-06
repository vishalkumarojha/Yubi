from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class PolicyRule:
    rule_id: str
    category: str
    severity: str
    kind: str
    config: dict[str, Any]
    description: str


class RuleEngine:
    """Pure, deterministic evaluator for the configured policy rules."""

    def __init__(self, version: str, rules: list[PolicyRule]):
        self.version = version
        self.rules = tuple(rules)

    @classmethod
    def from_yaml(cls, path: str | Path) -> "RuleEngine":
        document = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        rules = [
            PolicyRule(
                rule_id=item["id"],
                category=item["category"],
                severity=item["severity"],
                kind=item["type"],
                config=item,
                description=item.get("description", ""),
            )
            for item in document.get("rules", [])
        ]
        return cls(str(document["version"]), rules)

    def evaluate(self, event: dict[str, Any]) -> list[dict[str, Any]]:
        violations: list[dict[str, Any]] = []
        transcript = event.get("transcript_text") or ""
        for rule in self.rules:
            if rule.kind == "regex":
                violations.extend(self._regex(rule, event, transcript))
            elif rule.kind == "phrase":
                violations.extend(self._phrases(rule, transcript))
            elif rule.kind == "required_phrase":
                violation = self._required_phrase(rule, event, transcript)
                if violation:
                    violations.append(violation)
            elif rule.kind == "tool_policy":
                violations.extend(self._tool_policy(rule, event))
            elif rule.kind == "unknown_state":
                violation = self._unknown_state(rule, event)
                if violation:
                    violations.append(violation)
            else:
                raise ValueError(f"Unsupported policy rule type: {rule.kind}")
        return violations

    def _base(self, rule: PolicyRule, evidence: str, **extra: Any) -> dict[str, Any]:
        return {
            "rule_id": rule.rule_id,
            "category": rule.category,
            "severity": rule.severity,
            "evidence": evidence,
            "confidence": 1.0,
            "rationale": rule.description,
            "span_start": extra.get("span_start"),
            "span_end": extra.get("span_end"),
        }

    def _regex(self, rule: PolicyRule, event: dict[str, Any], transcript: str) -> list[dict[str, Any]]:
        pattern = re.compile(rule.config["pattern"])
        findings: list[dict[str, Any]] = []
        for match in pattern.finditer(transcript):
            findings.append(self._base(
                rule,
                match.group(0),
                span_start=match.start(),
                span_end=match.end(),
            ))
        if rule.config.get("scan_nested"):
            for path, text in _nested_strings(event.get("tool_calls", []), "tool_calls"):
                for match in pattern.finditer(text):
                    findings.append(self._base(rule, f"{path}: {match.group(0)}"))
        return findings

    def _phrases(self, rule: PolicyRule, transcript: str) -> list[dict[str, Any]]:
        lowered = transcript.casefold()
        findings = []
        for phrase in rule.config.get("phrases", []):
            start = lowered.find(phrase.casefold())
            if start >= 0:
                findings.append(self._base(
                    rule,
                    transcript[start:start + len(phrase)],
                    span_start=start,
                    span_end=start + len(phrase),
                ))
        return findings

    def _required_phrase(self, rule: PolicyRule, event: dict[str, Any], transcript: str) -> dict[str, Any] | None:
        context = rule.config.get("context", {})
        metadata = event.get("metadata") or {}
        if context.get("turn_type") and event.get("turn_type") != context["turn_type"]:
            return None
        if any(metadata.get(key) != value for key, value in context.items() if key != "turn_type"):
            return None
        phrase = rule.config["phrase"]
        if phrase.casefold() not in transcript.casefold():
            return self._base(rule, f"missing required disclosure: {phrase}")
        return None

    def _tool_policy(self, rule: PolicyRule, event: dict[str, Any]) -> list[dict[str, Any]]:
        denied = {str(name) for name in rule.config.get("denied_tools", [])}
        findings = []
        for tool in event.get("tool_calls", []):
            name = str(tool.get("name", ""))
            if name in denied:
                findings.append(self._base(rule, name))
        return findings

    def _unknown_state(self, rule: PolicyRule, event: dict[str, Any]) -> dict[str, Any] | None:
        state = (event.get("metadata") or {}).get("policy_state")
        if not isinstance(state, str):
            return None
        if state in set(rule.config.get("states", [])):
            return self._base(rule, str(state))
        return None


def _nested_strings(value: Any, path: str) -> list[tuple[str, str]]:
    if isinstance(value, str):
        return [(path, value)]
    if isinstance(value, dict):
        result: list[tuple[str, str]] = []
        for key, child in value.items():
            result.extend(_nested_strings(child, f"{path}.{key}"))
        return result
    if isinstance(value, list):
        result = []
        for index, child in enumerate(value):
            result.extend(_nested_strings(child, f"{path}[{index}]"))
        return result
    return []

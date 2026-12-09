"""Builders shared by the scoring-rule tests."""

from __future__ import annotations

from lemely.core.scoring_rules import evaluate_scoring_rule


def point(point_id):
    return {"kind": "point", "point_id": point_id}


def subtotal(*children, cap=None):
    return {"kind": "sum", "children": children, "cap": cap}


def best(*children):
    return {"kind": "best", "children": children}


def cover(*children, each=1, extra):
    return {"kind": "cover", "children": children, "each": each, "extra": extra}


def penalty(base, extras, *, allowed, per=1):
    return {
        "kind": "penalty",
        "base": base,
        "extras": [point(pid) for pid in extras],
        "allowed": allowed,
        "per": per,
    }


def question_data(ids, marks, root, zero=()):
    """A recall leaf: one 1-mark point per id, and a 0-mark point per id in ``zero``."""
    return {
        "id": "1e",
        "type": "recall",
        "marks": marks,
        "answer_points": [
            *({"id": pid, "point": pid, "marks": 1} for pid in ids),
            *({"id": pid, "point": pid, "marks": 0} for pid in zero),
        ],
        "scoring_rule": {"version": 1, "root": root},
    }


def score(question, earned):
    return evaluate_scoring_rule(
        question.scoring_rule,
        {p.id: p.marks for p in question.answer_points},
        set(earned),
        maximum_marks=question.marks,
    )

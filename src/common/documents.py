"""Validate ranked document references without echoing provider content."""

import sys


def validate_ranking(results: object, document_count: int, top_n: int) -> list[dict]:
    """Return unique input indices in descending score order, including raw logits."""
    if not isinstance(results, list) or not 1 <= top_n <= document_count or len(results) != top_n:
        raise ValueError("Unexpected result count")
    ranked = []
    seen = set()
    for item in results:
        if not isinstance(item, dict):
            raise ValueError("Invalid ranking result")
        index = item.get("index")
        score = item.get("relevance_score")
        if type(index) is not int or not 0 <= index < document_count or index in seen:
            raise ValueError("Invalid document index")
        if (
            type(score) not in (int, float)
            or not -sys.float_info.max <= score <= sys.float_info.max
        ):
            raise ValueError("Invalid relevance score")
        seen.add(index)
        ranked.append({"index": index, "relevance_score": float(score)})
    return sorted(ranked, key=lambda row: row["relevance_score"], reverse=True)

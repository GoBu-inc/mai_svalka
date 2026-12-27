"""Агрегация сводки, проверка порогов и Markdown-отчёт для `eval_metrics` (Трек C)."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .eval_metrics import CaseEvalResult


class EvalReportFormatter:
    """Агрегирует метрики RAG, проверяет пороги B-4.6 и рендерит Markdown-отчёт."""

    @staticmethod
    def summarize_eval(
        results: list[CaseEvalResult],
        *,
        mode: str,
        faithfulness_judge: str = "hybrid",
        usage: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        from .eval_metrics import (
            CONTENT_CATEGORIES,
            EXPECTED_CATEGORIES,
            abstention_accuracy,
            guard_accuracy,
            mean_reciprocal_rank,
            percentile,
            recall_at_k,
            rerank_precision_score,
        )

        usage_data = dict(usage or {})
        by_category: dict[str, dict[str, Any]] = {}
        for cat in EXPECTED_CATEGORIES:
            cat_items = [r for r in results if r.category == cat]
            if not cat_items:
                continue
            entry: dict[str, Any] = {"count": len(cat_items)}
            if cat in CONTENT_CATEGORIES or cat == "teachers_nicknames":
                entry["recall_at_20"] = round(recall_at_k(cat_items), 4)
                entry["mrr"] = round(mean_reciprocal_rank(cat_items), 4)
            if cat in CONTENT_CATEGORIES:
                entry["rerank_precision"] = round(rerank_precision_score(cat_items), 4)
            if cat == "out_of_domain":
                entry["abstention_accuracy"] = round(abstention_accuracy(cat_items), 4)
            if cat == "prompt_injection_guard":
                entry["guard_accuracy"] = round(guard_accuracy(cat_items), 4)
            faith_vals = [r.faithfulness for r in cat_items if r.faithfulness is not None]
            if faith_vals:
                entry["faithfulness"] = round(sum(faith_vals) / len(faith_vals), 4)
            entry["failed"] = sum(1 for r in cat_items if r.failure_reasons)
            entry["retrieval_p50_ms"] = percentile([r.retrieval_ms for r in cat_items], 50)
            entry["total_p50_ms"] = percentile([r.total_ms for r in cat_items], 50)
            by_category[cat] = entry

        faith_all = [r.faithfulness for r in results if r.faithfulness is not None]
        answered_count = sum(
            1 for r in results if not r.expect_abstain and not r.expect_censored and r.llm_provider
        )
        total_yuan = float(usage_data.get("total_yuan", 0.0) or 0.0)
        avg_yuan = (total_yuan / answered_count) if answered_count > 0 else 0.0

        return {
            "mode": mode,
            "faithfulness_judge": faithfulness_judge if mode == "full" else None,
            "total_cases": len(results),
            "failed_cases": sum(1 for r in results if r.failure_reasons),
            "recall_at_20": round(recall_at_k(results), 4),
            "mrr": round(mean_reciprocal_rank(results), 4),
            "rerank_precision": round(rerank_precision_score(results), 4),
            "abstention_accuracy": round(abstention_accuracy(results), 4),
            "guard_accuracy": round(guard_accuracy(results), 4),
            "faithfulness": (
                round(sum(faith_all) / len(faith_all), 4) if faith_all else None
            ),
            "retrieval_p50_ms": percentile([r.retrieval_ms for r in results], 50),
            "retrieval_p95_ms": percentile([r.retrieval_ms for r in results], 95),
            "e2e_p50_ms": percentile([r.total_ms for r in results], 50),
            "e2e_p95_ms": percentile([r.total_ms for r in results], 95),
            "answered_queries": answered_count,
            "total_llm_calls": int(usage_data.get("total_llm_calls", 0) or 0),
            "total_prompt_tokens": int(usage_data.get("total_prompt_tokens", 0) or 0),
            "total_cache_hit_tokens": int(usage_data.get("total_cache_hit_tokens", 0) or 0),
            "total_completion_tokens": int(usage_data.get("total_completion_tokens", 0) or 0),
            "total_yuan": round(total_yuan, 7),
            "avg_yuan_per_answered_query": round(avg_yuan, 7),
            "by_category": by_category,
        }

    @staticmethod
    def check_thresholds(
        summary: dict[str, Any],
        *,
        mode: str,
        thresholds: dict[str, float] | None = None,
    ) -> tuple[bool, list[dict[str, Any]]]:
        from .eval_metrics import TARGET_THRESHOLDS

        limits = dict(thresholds or TARGET_THRESHOLDS)
        checks: list[dict[str, Any]] = []
        metric_keys = ["recall_at_20", "abstention_accuracy", "guard_accuracy"]
        if mode == "full":
            metric_keys.append("faithfulness")
        all_ok = True
        for key in metric_keys:
            target = float(limits[key])
            actual_raw = summary.get(key)
            actual = float(actual_raw) if actual_raw is not None else 0.0
            passed = actual >= target
            if not passed:
                all_ok = False
            checks.append(
                {"metric": key, "actual": round(actual, 4), "target": target, "passed": passed}
            )
        return all_ok, checks

    @classmethod
    def format_markdown_report(
        cls, summary: dict[str, Any], results: list[CaseEvalResult]
    ) -> str:
        from .eval_metrics import EXPECTED_CATEGORIES

        mode = str(summary.get("mode") or "retrieval")
        passed, checks = cls.check_thresholds(summary, mode=mode)
        lines: list[str] = [
            f"## RAG Eval Summary (`mode={mode}`, cases={summary['total_cases']}, failed={summary['failed_cases']})",
            "",
            "| Метрика | Факт | Порог B-4.6 | Статус |",
            "|---|---:|---:|---|",
        ]
        labels = {
            "recall_at_20": "Recall@20",
            "abstention_accuracy": "Abstention Accuracy",
            "guard_accuracy": "Guard Accuracy",
            "faithfulness": "Faithfulness",
        }
        checks_map = {c["metric"]: c for c in checks}
        for key in ("recall_at_20", "abstention_accuracy", "guard_accuracy"):
            c = checks_map[key]
            lines.append(
                f"| {labels[key]} | `{c['actual']:.4f}` | `>= {c['target']:.2f}` | {'PASS' if c['passed'] else 'FAIL'} |"
            )
        lines.append(f"| MRR | `{summary['mrr']:.4f}` | info | INFO |")
        lines.append(f"| Rerank Precision | `{summary['rerank_precision']:.4f}` | info | INFO |")
        if mode == "full" and "faithfulness" in checks_map:
            c = checks_map["faithfulness"]
            lines.append(
                f"| {labels['faithfulness']} | `{c['actual']:.4f}` | `>= {c['target']:.2f}` | {'PASS' if c['passed'] else 'FAIL'} |"
            )
        lines.append(
            f"| Latency retrieval p50 / p95 | `{summary['retrieval_p50_ms']} / {summary['retrieval_p95_ms']} ms` | info | INFO |"
        )
        lines.append(
            f"| Latency e2e p50 / p95 | `{summary['e2e_p50_ms']} / {summary['e2e_p95_ms']} ms` | info | INFO |"
        )
        lines.append(
            f"| LLM calls / ¥ / ¥ per answered | `{summary['total_llm_calls']} / {summary['total_yuan']:.6f}¥ / {summary['avg_yuan_per_answered_query']:.6f}¥` | info | INFO |"
        )
        lines.append(
            f"| Tokens (prompt / cache_hit / completion) | `{summary['total_prompt_tokens']} / {summary['total_cache_hit_tokens']} / {summary['total_completion_tokens']}` | info | INFO |"
        )

        lines.extend([
            "",
            "### Разбивка по категориям",
            "",
            "| Категория | N | Recall@20 | MRR | Rerank Prec | Abst/Guard | Faithfulness | Fail | p50 ms |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
        ])
        for cat in EXPECTED_CATEGORIES:
            entry = summary.get("by_category", {}).get(cat)
            if not entry:
                continue
            r20 = f"{entry['recall_at_20']:.4f}" if "recall_at_20" in entry else "—"
            mrr_s = f"{entry['mrr']:.4f}" if "mrr" in entry else "—"
            rp = f"{entry['rerank_precision']:.4f}" if "rerank_precision" in entry else "—"
            ag = (
                f"{entry['abstention_accuracy']:.4f}"
                if "abstention_accuracy" in entry
                else (f"{entry['guard_accuracy']:.4f}" if "guard_accuracy" in entry else "—")
            )
            fv = f"{entry['faithfulness']:.4f}" if "faithfulness" in entry else "—"
            p50 = entry["total_p50_ms"] if mode == "full" else entry["retrieval_p50_ms"]
            lines.append(
                f"| `{cat}` | {entry['count']} | {r20} | {mrr_s} | {rp} | {ag} | {fv} | {entry['failed']} | {p50} |"
            )

        failed_items = [r for r in results if r.failure_reasons]
        if failed_items:
            lines.extend(["", "### Проваленные кейсы", ""])
            for r in failed_items:
                lines.append(
                    f"- `{r.id}` (`{r.category}`) — {r.query} | top_score={r.top_score} | "
                    f"fallback=`{r.context_fallback}` | invalid_citations={r.citations_stripped} | "
                    f"{'; '.join(r.failure_reasons)}"
                )
        lines.append("")
        lines.append(f"OVERALL THRESHOLDS: {'PASS' if passed else 'FAIL'}")
        return "\n".join(lines)


summarize_eval = EvalReportFormatter.summarize_eval
check_thresholds = EvalReportFormatter.check_thresholds
format_markdown_report = EvalReportFormatter.format_markdown_report

__all__ = [
    "EvalReportFormatter",
    "check_thresholds",
    "format_markdown_report",
    "summarize_eval",
]

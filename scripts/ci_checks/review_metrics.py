"""Fail closed on incomplete evaluator evidence; findings remain advisory."""
import math

QUALITY_ERROR = 'Quality score missing or tool status disagrees with report'
HARNESS_ERROR = 'Harness tool failed or report evidence is incomplete'
STATUSES = ('loads', 'degraded', 'not_loaded')


def quality_score(result):
    score = result.get('quality', {}).get('overall_score')
    if type(score) not in (float, int):
        raise ValueError(QUALITY_ERROR)
    if not math.isfinite(score) or not 0 <= score <= 100:
        raise ValueError(QUALITY_ERROR)
    return score


def quality_result(result, passed):
    if result.get('validator') != 'QUALITY' or result.get('status') not in {'passed', 'failed'}:
        raise ValueError(QUALITY_ERROR)
    if result.get('skipped') or result.get('incomplete_scans'):
        raise ValueError(QUALITY_ERROR)
    if (result.get('status') == 'passed') != passed:
        raise ValueError(QUALITY_ERROR)
    quality_score(result)


def quality_report(code, report):
    error = 'Quality tool failed or report evidence is incomplete'
    if code not in {0, 1} or report.get('overall_status') not in {'passed', 'failed'}:
        raise ValueError(error)
    if report.get('incomplete_scans'):
        raise ValueError(error)
    results = report.get('results')
    if not isinstance(results, list) or len(results) != 1:
        raise ValueError(error)
    passed = report.get('overall_passed') is True
    if (code == 0) != passed:
        raise ValueError(QUALITY_ERROR)
    quality_result(results[0], passed)


def harness_rows(rows):
    if not isinstance(rows, list) or not rows:
        raise ValueError(HARNESS_ERROR)
    for row in rows:
        if row.get('status') not in STATUSES or not row.get('harness'):
            raise ValueError(HARNESS_ERROR)


def harness_report(code, report):
    block = report.get('harness_compatibility')
    if code != 0 or not isinstance(block, dict):
        raise ValueError(HARNESS_ERROR)
    if not block:
        raise ValueError(HARNESS_ERROR)
    for rows in block.values():
        harness_rows(rows)


def validate_report(kind, code, report):
    if kind == 'quality':
        quality_report(code, report)
    else:
        harness_report(code, report)
    return 'advisory'

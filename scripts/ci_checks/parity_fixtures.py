"""Validate native JSON fixture reports without accepting executable content."""
from .parity_common import read_json, require_cases, require_hex, require_object, semantic_digest


ROUTING_ERROR = 'Routing fixtures failed or produced incomplete results'
BENCHMARK_ERROR = 'Benchmark fixtures failed or skipped cases'


def routing_cases(path):
    report = require_object(read_json(path, 1024 * 1024), ROUTING_ERROR)
    cases = require_cases(report.get('results'), ROUTING_ERROR)
    for key in ('total', 'passed'):
        if type(report.get(key)) is not int:
            raise ValueError(ROUTING_ERROR)
        if report[key] != len(cases):
            raise ValueError(ROUTING_ERROR)
    return [routing_case(case) for case in cases]


def routing_case(value):
    case = require_object(value, ROUTING_ERROR)
    if case.get('pass') is not True:
        raise ValueError(ROUTING_ERROR)
    if not isinstance(case.get('name'), str):
        raise ValueError('Routing fixtures omitted semantic results')
    if not isinstance(case.get('actual', case.get('actual_error')), str):
        raise ValueError('Routing fixtures omitted semantic results')
    return {'name': case['name'], 'actual': case.get('actual'),
            'actual_error': case.get('actual_error')}


def benchmark_case(value):
    case = require_object(value, BENCHMARK_ERROR)
    if case.get('status') != 'pass':
        raise ValueError(BENCHMARK_ERROR)
    if case.get('kind') not in ('test', 'suite', 'group'):
        raise ValueError(BENCHMARK_ERROR)
    name = case.get('name')
    if not isinstance(name, str) or not name:
        raise ValueError(BENCHMARK_ERROR)
    path = require_cases(case.get('path'), BENCHMARK_ERROR)
    if any(not isinstance(part, str) for part in path):
        raise ValueError(BENCHMARK_ERROR)
    if path[-1] != name:
        raise ValueError(BENCHMARK_ERROR)
    return {'path': path, 'kind': case['kind']}


def benchmark_cases(path):
    report = require_object(read_json(path, 4 * 1024 * 1024), BENCHMARK_ERROR)
    if type(report.get('schema_version')) is not int or report['schema_version'] != 1:
        raise ValueError(BENCHMARK_ERROR)
    if report.get('complete') is not True:
        raise ValueError(BENCHMARK_ERROR)
    cases = [benchmark_case(case) for case in require_cases(report.get('tests'), BENCHMARK_ERROR)]
    if not any(case['kind'] == 'test' for case in cases):
        raise ValueError(BENCHMARK_ERROR)
    return sorted(cases, key=lambda case: (case['path'], case['kind']))


def normalize(routing_path, benchmark_path, commit):
    require_hex(commit, 40)
    routes = routing_cases(routing_path)
    tests = benchmark_cases(benchmark_path)
    return {'commit': commit, 'routing_sha256': semantic_digest(routes),
            'benchmark_sha256': semantic_digest(tests),
            'routing_cases': len(routes), 'benchmark_cases': sum(case['kind'] == 'test' for case in tests)}

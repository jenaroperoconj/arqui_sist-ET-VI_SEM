"""Run the EP3 Locust scenario against ShopFast on loopback and collect Docker stats."""
import argparse
import csv
import importlib.metadata
import json
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from urllib import request
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[1]
HOST = 'http://127.0.0.1:8000'
MODEL = 'http://127.0.0.1:8080'
SERVICES = {'api', 'model', 'web', 'mysql', 'rabbitmq', 'worker'}
FIELDS = ['utc', 'service', 'container', 'cpu_percent', 'memory_mib']


def now():
    return datetime.now(timezone.utc).isoformat()


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def health_checks():
    opener = request.build_opener(request.ProxyHandler({}), NoRedirect())
    with opener.open(HOST + '/ready', timeout=5) as response:
        ready = json.load(response)
    if ready.get('status') != 'ready' or ready.get('predictor') != 'http':
        raise ValueError('La API debe indicar status=ready y predictor=http en /ready.')
    with opener.open(MODEL + '/ping', timeout=5) as response:
        model = json.load(response)
    if model.get('status') != 'ok' or not model.get('model_version'):
        raise ValueError('El modelo local debe identificar su versión en /ping.')
    return model['model_version']


def compose_rows(*args):
    proc = subprocess.run(['docker', 'compose', *args, '--format', 'json'], cwd=ROOT,
                          capture_output=True, text=True, timeout=15)
    if proc.returncode:
        raise RuntimeError('Docker Compose no pudo leer los contenedores locales de ShopFast.')
    raw = proc.stdout.strip()
    if not raw:
        return []
    return json.loads(raw) if raw.startswith('[') else [json.loads(line) for line in raw.splitlines()]


def local_engine():
    endpoint = os.environ.get('DOCKER_HOST')
    if not endpoint or os.environ.get('DOCKER_CONTEXT'):
        result = subprocess.run(['docker', 'context', 'inspect', '--format',
                                 '{{(index .Endpoints "docker").Host}}'], cwd=ROOT,
                                capture_output=True, text=True, timeout=5, check=True)
        endpoint = result.stdout.strip()
    location = urlsplit(endpoint)
    return (location.scheme == 'unix' and not location.netloc
            or location.scheme == 'npipe' and not location.netloc and location.path.startswith('//./pipe/')
            or location.scheme == 'tcp' and location.hostname in ('localhost', '127.0.0.1', '::1'))


def memory_mib(usage):
    amount, unit = re.fullmatch(r'\s*([0-9.]+)\s*([a-zA-Z]+)\s*', usage.split('/')[0]).groups()
    scales = {'b': 1, 'kb': 1000, 'mb': 1000**2, 'gb': 1000**3, 'tb': 1000**4,
              'kib': 1024, 'mib': 1024**2, 'gib': 1024**3, 'tib': 1024**4}
    return float(amount) * scales[unit.lower()] / 1024**2


def resource_snapshot(services):
    stamp = now()
    snapshot = []
    for row in compose_rows('stats', '--no-stream'):
        name = row.get('Name') or row.get('Container')
        service = services.get(name, row.get('Service'))
        if service in SERVICES:
            snapshot.append(dict(utc=stamp, service=service, container=name,
                                 cpu_percent=float(row['CPUPerc'].rstrip('%')),
                                 memory_mib=memory_mib(row['MemUsage'])))
    if {row['service'] for row in snapshot} != SERVICES:
        raise ValueError('Se requieren mediciones de los seis servicios de Compose.')
    return snapshot


def poll_resources(services, done, samples, missed):
    while not done.is_set():
        tick = time.monotonic()
        try:
            samples.extend(resource_snapshot(services))
        except (OSError, ValueError, RuntimeError, KeyError, AttributeError, subprocess.SubprocessError):
            missed.append(now())
        done.wait(max(0, 10 - (time.monotonic() - tick)))


def resource_summary(rows):
    def peaks(values):
        return {'cpu_mean_percent': statistics.mean(r['cpu_percent'] for r in values),
                'cpu_peak_percent': max(r['cpu_percent'] for r in values),
                'memory_mean_mib': statistics.mean(r['memory_mib'] for r in values),
                'memory_peak_mib': max(r['memory_mib'] for r in values)}
    if not rows:
        return {'sample_count': 0}
    totals = {}
    for row in rows:
        combined = totals.setdefault(row['utc'], dict(cpu_percent=0.0, memory_mib=0.0))
        for key in ('cpu_percent', 'memory_mib'):
            combined[key] += row[key]
    first, last = min(totals), max(totals)
    return {'sample_count': len(totals), 'first_utc': first, 'last_utc': last,
            'sampling_span_seconds': (datetime.fromisoformat(last) - datetime.fromisoformat(first)).total_seconds(),
            'interval_target_s': 10, 'cpu_basis': 'Docker stats: 100% = one logical CPU',
            'all_containers': peaks(totals.values()),
            'by_service': {name: peaks([r for r in rows if r['service'] == name])
                           for name in sorted(SERVICES)}}


def stage(folder, name, users, seconds, env):
    report = folder / (name + '.json')
    cmd = [sys.executable, '-m', 'locust', '-f', str(ROOT / 'performance/locustfile.py'),
           '--headless', '--host', HOST, '-u', str(users), '-r', str(users), '-t', f'{seconds}s',
           '--only-summary', '--csv', str(folder / name), '--csv-full-history']
    with (folder / (name + '.log')).open('w', encoding='utf-8') as log:
        result = subprocess.run(cmd, cwd=ROOT, env={**env, 'SHOPFAST_LOCUST_REPORT': str(report)},
                                stdout=log, stderr=subprocess.STDOUT, timeout=seconds + 60)
    if not report.is_file():
        raise ValueError(f'Locust no generó resultados de {name}. Revise {name}.log.')
    return result.returncode, json.loads(report.read_text(encoding='utf-8'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--compose', action='store_true', help='Medir CPU/RAM de los seis servicios de Docker Compose.')
    parser.add_argument('--output-dir', type=Path, default=ROOT / 'evidence/locust-compose')
    args = parser.parse_args()
    try:
        version = importlib.metadata.version('locust')
    except importlib.metadata.PackageNotFoundError:
        parser.exit(2, 'Instale Locust en este intérprete con python -m pip install locust==2.31.8\n')
    try:
        if args.compose:
            if not shutil.which('docker'):
                raise ValueError('Instale Docker con Compose y levante el proyecto local.')
            if not local_engine():
                raise ValueError('La medición requiere un Docker Engine local.')
            services = {r['Name']: r['Service'] for r in compose_rows('ps', '--status', 'running')}
            resource_snapshot(services)
        model_version = health_checks()
        folder = args.output_dir.resolve()
        if folder.is_dir() and any(folder.iterdir()):
            folder = folder / datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
        folder.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env['NO_PROXY'] = env['no_proxy'] = 'localhost,127.0.0.1,::1'
        print(f'Calentamiento de 60 s a 5 usuarios. Resultados en {folder}', flush=True)
        warm_code, _ = stage(folder, 'calentamiento', 5, 60, env)
        if warm_code:
            raise ValueError('Falló el calentamiento. Revise calentamiento.log, la cuota y las sesiones de demostración.')
        samples, missed = [], []
        done = threading.Event()
        monitor = None
        if args.compose:
            monitor = threading.Thread(target=poll_resources, args=(services, done, samples, missed))
            monitor.start()
        print('Medición de 600 s a 20 usuarios.', flush=True)
        try:
            code, measured = stage(folder, 'medicion', 20, 600, env)
        finally:
            done.set()
            if monitor is not None:
                monitor.join()
        contexts = measured['by_context']
        ranked = [*contexts.values(), measured['overall']]
        passed = all(r.get('requests', 0) > 0 and r['error_percent'] < 1
                     and r['latency_ms']['p95'] < 500 for r in ranked)
        actual_rps = measured['overall'].get('throughput_rps', 0.0)
        summary = {'tool': f'Locust {version}', 'host': HOST, 'model_version': model_version,
                   'target_rps': 20, 'observed_rps': actual_rps, 'observed_minus_target_rps': actual_rps - 20,
                   'planned_seconds': 600,
                   'warmup_seconds': 60, 'measurement': measured, 'locust_exit_code': code,
                   'latency_and_error_thresholds_met': passed}
        if args.compose:
            start, end = measured['started_utc'], measured['finished_utc']
            rows = [r for r in samples if start <= r['utc'] <= end]
            with (folder / 'recursos.csv').open('w', encoding='utf-8', newline='') as out:
                writer = csv.DictWriter(out, fieldnames=FIELDS)
                writer.writeheader()
                writer.writerows(rows)
            resources = resource_summary(rows)
            resources['failed_polls'] = sum(start <= stamp <= end for stamp in missed)
            summary['resources'] = resources
            if not rows or resources['failed_polls']:
                code = 1
        summary['run_exit_code'] = code or int(not passed)
        (folder / 'resumen.json').write_text(json.dumps(summary, indent=2) + '\n', encoding='utf-8')
        print(f"Rankings: {measured['overall']['requests']}; errores: {measured['overall']['errors']}; "
              f"caudal observado: {actual_rps:.3f} rps (objetivo: 20 rps).")
        print(folder / 'resumen.json')
        return summary['run_exit_code']
    except (ValueError, OSError, KeyError, AttributeError, RuntimeError, subprocess.SubprocessError) as exc:
        parser.exit(2, f'Prueba detenida: {exc}\n')


if __name__ == '__main__':
    sys.exit(main())

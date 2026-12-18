"""Poll committed evaluation and training results independently of API workers."""
import logging
import os
from functools import lru_cache
import tempfile
import time
from pathlib import Path

import mlflow
import pandas as pd
import psycopg
import requests
from evidently.metric_preset import DataDriftPreset
from evidently.report import Report
from prometheus_client import Gauge, start_http_server

scores = Gauge("spotifree_score", "Latest result", ["source", "metric"])
drift = Gauge("spotifree_drift_share", "Fraction of drifting features", ["window"])
success = Gauge("spotifree_monitor_success", "Last poll completed")


@lru_cache
def experiment_id(kind):
    return mlflow.set_experiment("spotifree-" + kind).experiment_id


def record(kind, key, params, metrics, report=None):
    experiment = experiment_id(kind)
    runs = mlflow.search_runs(
        experiment_ids=[experiment],
        filter_string=f"tags.record_id = '{key}' AND attributes.status = 'FINISHED'",
        output_format="list", max_results=1,
    )
    if runs:
        return runs[0].data.metrics
    with mlflow.start_run(experiment_id=experiment, run_name=f"{kind}-{key}",
                          tags={"record_id": str(key)}):
        mlflow.log_params(params)
        if report is not None:
            metrics = report()
        mlflow.log_metrics(metrics)
    return metrics


def drift_report(rows):
    data = pd.DataFrame([features for _, features in rows])
    data = data.select_dtypes(include="number").dropna(axis=1)
    report = Report(metrics=[DataDriftPreset()])
    report.run(reference_data=data.iloc[100:], current_data=data.iloc[:100])
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "drift.html"
        report.save_html(str(path))
        mlflow.log_artifact(str(path))
    return {"drift_share": report.as_dict()["metrics"][0]["result"]["share_of_drifted_columns"]}


def evaluate_if_due():
    secret = os.getenv("EVAL_RUN_SECRET", "").strip()
    if not secret:
        return
    api = "http://app:8000/api/v1/eval"
    status = requests.get(f"{api}/status", timeout=20)
    status.raise_for_status()
    if status.json()["schedule"]["due"]:
        response = requests.post(
            f"{api}/run", headers={"X-Eval-Secret": secret}, json={},
            timeout=180, allow_redirects=False,
        )
        response.raise_for_status()


def poll():
    with psycopg.connect(options="-c default_transaction_read_only=on") as db:
        snapshots = db.execute(
            "SELECT id, source, k, metrics FROM eval_snapshots ORDER BY id DESC LIMIT 20"
        ).fetchall()
        models = db.execute(
            "SELECT id, algorithm, n_samples, n_positives, metrics "
            "FROM scorer_models ORDER BY id DESC LIMIT 20"
        ).fetchall()
        rows = db.execute(
            "SELECT id, features FROM recommendation_impressions "
            "ORDER BY shown_at DESC, id DESC LIMIT 200"
        ).fetchall()

    scores.clear()
    if snapshots:
        _, source, k, metrics = snapshots[0]
        for name, value in metrics.items():
            scores.labels(f"{source} k={k}", name).set(value)
    if models:
        for name, value in models[0][-1].items():
            scores.labels("scorer", name).set(value)

    for key, source, k, metrics in snapshots:
        record("ranking", key, {"source": source, "k": k}, metrics)
    for key, algorithm, samples, positives, metrics in models:
        record("scorer", key, {"algorithm": algorithm, "samples": samples,
                               "positives": positives}, metrics)
    if len(rows) == 200:
        metrics = record("drift", rows[0][0], {"window": 100}, {},
                         lambda: drift_report(rows))
        drift.labels("100").set(metrics["drift_share"])
    else:
        drift.clear()


if __name__ == "__main__":
    start_http_server(9100)
    while True:
        healthy = True
        try:
            evaluate_if_due()
        except Exception:
            logging.exception("Scheduled evaluation failed")
            healthy = False
        try:
            poll()
        except Exception:
            logging.exception("Monitoring poll failed")
            healthy = False
        success.set(int(healthy))
        time.sleep(60)

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

from inference_usage_metering.demo import run_demo


def test_demo_runs_offline_with_sqlite(tmp_path: Path) -> None:
    output = io.StringIO()
    result = run_demo(tmp_path, stream=output)

    text = output.getvalue()
    assert "Synthetic demo events" in text
    assert "Demo completed successfully" in text
    assert "No PostgreSQL, Redis, Docker, or GPU was used" in text
    assert result["events"] == 9
    totals = result["totals"]
    assert totals["requests"] == 9
    assert totals["successful"] == 6
    assert totals["failed"] == 1
    assert totals["cancelled"] == 1
    assert totals["partial"] == 1
    assert totals["input_tokens"] == 1270
    assert totals["output_tokens"] == 535
    assert totals["total_tokens"] == 1805
    assert totals["usage_coverage"] == 0.777778

    json_path = Path(result["json_export"])
    csv_path = Path(result["csv_export"])
    database_path = Path(result["database"])
    assert database_path.exists()
    assert json_path.exists() and csv_path.exists()

    envelope = json.loads(json_path.read_text(encoding="utf-8"))
    assert envelope["meta"]["count"] == 9
    assert len(envelope["data"]) == 9
    assert all("metadata" not in row for row in envelope["data"])

    rows = list(csv.DictReader(io.StringIO(csv_path.read_text(encoding="utf-8"))))
    assert len(rows) == 9
    assert {row["tenant_id"] for row in rows} == {"tenant_acme", "tenant_globex"}
    assert "prompt" not in csv_path.read_text(encoding="utf-8").lower()
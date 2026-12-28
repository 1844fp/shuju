"""Run inside the evaluation site's own environment with a project-local sandbox DB."""
import json
from pathlib import Path
import sys

from fastapi.testclient import TestClient
from apps.api.main import app

packet = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
with TestClient(app) as client:
    headers = {"x-project": "ai-data-exchange"}
    response = client.get("/api/v1/resources/dataset", headers=headers)
    response.raise_for_status()
    matches = [item for item in response.json() if item["body"]["snapshot"] == packet["version"]]
    if not matches:
        response = client.post("/api/v1/datasets", headers=headers, json=packet["dataset"])
        response.raise_for_status()
    print("evaluation dataset accepted", packet["version"])

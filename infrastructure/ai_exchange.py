"""Local publication bridge. Consumer paths are explicit, release files stay in work/."""
import argparse
from datetime import date
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile

if __package__:
    from .ai_data import ROOT, canonical, publish
else:
    from ai_data import ROOT, canonical, publish


def reviewed(rows, reviews, today):
    result = []
    for row in rows:
        if row["kind"] != "evidence" or row["rights"] == "synthetic":
            continue
        review = reviews.get(row["id"], {})
        if review.get("status") == "withdrawn":
            continue
        if (review.get("status") != "checked" or review.get("record") != row
                or not review.get("license_url", "").startswith("https://")
                or not review.get("source_url", "").startswith("https://")
                or not date.fromisoformat(review["checked"]) <= today <= date.fromisoformat(review["expires"])):
            raise ValueError(f"missing, changed or expired evidence review: {row['id']}")
        result.append(dict(id=row["id"], number=len(result)+1, kind="literature", level="excerpt",
                           title=row["source"], text=row["text"], locator=row["locator"],
                           review=review))
    return result


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("manifest", type=Path)
    cli.add_argument("reviews", type=Path)
    cli.add_argument("--eval-root", type=Path, default=Path("E:/Codex/评测中台"))
    cli.add_argument("--writing-root", type=Path, default=Path("E:/AI/codex/writing-site"))
    args = cli.parse_args()
    base = ROOT / "work/ai-data"
    base.mkdir(exist_ok=True, parents=True)
    with sqlite3.connect(base / "catalog.sqlite") as db, args.manifest.open(encoding="utf-8-sig") as f:
        version = publish(db, f)
        rows = json.loads(db.execute("SELECT payload FROM snapshot WHERE version=?", (version,)).fetchone()[0])
    sources = reviewed(rows, json.loads(args.reviews.read_text(encoding="utf-8-sig")), date.today())
    cases = [dict(id=r["id"], input={"instruction":r["prompt"], "synthetic":r["rights"]=="synthetic"},
                  expected={"answer":r["answer"]}, checks=[{"field":"answer","equals":r["answer"]}],
                  tags=[r["split"],r["rubric"],r["source"]], evaluation="yanxu-writing-v1")
             for r in rows if r["kind"]=="evaluation" and r["split"]=="test"]
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1",
               EVAL_DB=str(base/"evaluation-sandbox.sqlite"), EVAL_SERVICE_PROFILE="writing")
    with tempfile.TemporaryDirectory(dir=base) as directory:
        path = Path(directory)/"exchange.json"
        packet = dict(version=version, evidence=sources, dataset=dict(name="AI writing QA", snapshot=version,cases=cases))
        path.write_text(canonical(packet), encoding="utf-8")
        subprocess.run(["node", str(ROOT/"infrastructure/ai_writing_consumer.mjs"),
                        str(args.writing_root.resolve()), str(path)], check=True)
        if cases:
            subprocess.run([str(args.eval_root/".venv/Scripts/python.exe"),"-B","-c",
                            (ROOT/"infrastructure/ai_eval_consumer.py").read_text(encoding="utf-8"),
                            str(path)],cwd=args.eval_root, env=env,check=True)
        os.replace(path, base/"current-exchange.json")
    print(version)


if __name__ == "__main__":
    main()

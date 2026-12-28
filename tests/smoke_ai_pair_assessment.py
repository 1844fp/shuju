"""Browser smoke with scripted choices only; never produces human assessment data."""
from pathlib import Path
import json
import os
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"infrastructure"),str(ROOT/"work/ai-data/review-browser-libs")]
from ai_pair_assessment import prepare,BASE,score
from playwright.sync_api import sync_playwright


def main():
    batch=BASE/"2d96564c639ec220"
    manifest=json.loads((batch/"manifest.json").read_text(encoding="utf8"))
    os.environ["TEMP"]=os.environ["TMP"]=str(ROOT/"work")
    with tempfile.TemporaryDirectory(dir=ROOT/"work") as folder, sync_playwright() as pw:
        browser=pw.chromium.launch(channel="msedge",headless=True)
        results=[]
        for role in ("gold","operator"):
            page=browser.new_page()
            page.goto((batch/(role+".html")).as_uri())
            data=json.loads(page.locator("#payload").text_content())
            assert all(("model" in p)==(role=="operator") for p in data["items"])
            for index in range(len(data["items"])):
                if index in (0,3):
                    if index:
                        page.reload()
                    page.locator("#who").fill("AUTOMATED-FIXTURE-"+role)
                    page.locator("#start").click()
                assert page.locator("#progress").inner_text().startswith(str(index+1)+" /")
                page.locator("[data-v=different]").click()
            with page.expect_download() as download:
                page.locator("#download").click()
            path=Path(folder)/(role+".json")
            download.value.save_as(path)
            results.append(json.loads(path.read_text(encoding="utf8")))
            page.close()
        browser.close()
        report=score(manifest,*results)
        assert report["total"]==30 and report["excluded_uncertain"]==0
        assert report["paired_metrics"]["reviewed"]["recall"] is None
        for key,value in [("reviewer",results[0]["reviewer"]),("batch","wrong"),("entries",[])]:
            try:
                score(manifest,results[0],dict(results[1],**{key:value}))
            except ValueError:
                continue
            raise AssertionError("invalid report accepted: "+key)
        print("Browser smoke: 2 forms, 60 scripted choices, resume, export, score and invalid submissions passed.")


if __name__=="__main__":
    main()

#!/usr/bin/env python3
"""村里長開票資料抓取（GitHub Actions 版）

全台約 7,781 個村里，中選會每個村里一頁。一輪全部掃過（約數分鐘），
已經開完的村里不再重抓，所以越晚越快。結果寫成 villages/{縣市代碼}.json
與 villages/summary.json，強制推到 village 分支（只保留最新一份）。

用法：python3 villages.py --minutes 345
      python3 villages.py --once --no-push --limit 300   # 本機測試
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from scrape import TW, STOP_AFTER, fetch, parse_candidates

HERE = Path(__file__).resolve().parent
DEF = json.loads((HERE / "villages_def.json").read_text(encoding="utf-8"))
WORKERS = 12
OUT = HERE / "villages_out"

# key "c-d-v" -> 村里結果
state = {}
missing = {}      # 中選會沒有這頁（例如無人登記），key -> 下次再試的時間
errors = []


def key(c, d, v):
    return f"{c}-{d}-{v}"


def url(c, d, v):
    return f"TV/{c}00{d}{v}0000.html"


def is_final(r):
    return bool(r) and r["stations"] > 0 and r["reported"] >= r["stations"]


def load_previous():
    """接手上一次的結果，已開完的村里就不用再抓。"""
    try:
        subprocess.run(["git", "fetch", "-q", "--depth", "1", "origin", "village"], cwd=HERE, check=True, capture_output=True)
    except Exception:  # noqa: BLE001
        return
    for a in DEF:
        try:
            raw = subprocess.run(["git", "show", f"FETCH_HEAD:villages/{a['c']}.json"], cwd=HERE,
                                 check=True, capture_output=True).stdout
            for t in json.loads(raw)["towns"]:
                for vil in t["villages"]:
                    if vil.get("r"):
                        state[key(a["c"], t["d"], vil["v"])] = vil["r"]
        except Exception:  # noqa: BLE001
            pass
    print(f"接手上一輪資料：{len(state)} 個村里", flush=True)


def one(job):
    c, d, v = job
    try:
        r = parse_candidates(fetch(url(c, d, v)))
        r["at"] = time.time()
        return job, r, None
    except Exception as e:  # noqa: BLE001
        return job, None, e


def run_pass(limit=None):
    jobs = []
    now = time.time()
    for a in DEF:
        for t in a["towns"]:
            for v, _ in t["v"]:
                k = key(a["c"], t["d"], v)
                if is_final(state.get(k)) or missing.get(k, 0) > now:
                    continue
                jobs.append((a["c"], t["d"], v))
    if limit:
        jobs = jobs[:limit]
    ok = 0
    with ThreadPoolExecutor(WORKERS) as ex:
        for (c, d, v), r, err in ex.map(one, jobs):
            k = key(c, d, v)
            if err:
                if "404" in str(err):
                    missing[k] = time.time() + 15 * 60
                else:
                    errors.insert(0, {"at": time.time(), "where": k, "msg": str(err)[:120]})
                    del errors[30:]
                continue
            state[k] = r
            ok += 1
    return ok, len(jobs)


def build():
    files, summary = {}, {"now": time.time(), "counties": {}, "errors": errors[:10]}
    for a in DEF:
        towns, s = [], {"total": 0, "fetched": 0, "done": 0, "counted": 0, "leaders": {}, "elected": {}}
        for t in a["towns"]:
            vils = []
            for v, name in t["v"]:
                r = state.get(key(a["c"], t["d"], v))
                s["total"] += 1
                vils.append({"v": v, "name": name, "r": r})
                if not r:
                    continue
                s["fetched"] += 1
                s["done"] += is_final(r)
                cs = r["candidates"]
                if sum(x["votes"] for x in cs) > 0:
                    s["counted"] += 1
                    won = [x for x in cs if x["elected"]]
                    lead = won[0] if won else max(cs, key=lambda x: x["votes"])
                    s["leaders"][lead["party"]] = s["leaders"].get(lead["party"], 0) + 1
                    if won or is_final(r):
                        s["elected"][lead["party"]] = s["elected"].get(lead["party"], 0) + 1
            towns.append({"d": t["d"], "name": t["name"], "villages": vils})
        files[f"villages/{a['c']}.json"] = {"c": a["c"], "name": a["name"], "now": time.time(), "towns": towns}
        summary["counties"][a["c"]] = s
    files["villages/summary.json"] = summary
    return files


def write(files):
    for path, obj in files.items():
        p = OUT / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def push():
    repo, token = os.environ["REPO"], os.environ["GITHUB_TOKEN"]
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["cp", "-R", str(OUT / "villages"), tmp], check=True)

        def git(*args):
            subprocess.run(["git", *args], cwd=tmp, check=True, capture_output=True)
        git("init", "-q", "-b", "village")
        git("config", "user.name", "github-actions[bot]")
        git("config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
        git("add", "villages")
        git("commit", "-q", "-m", "更新村里長資料")
        git("push", "-q", "-f", f"https://x-access-token:{token}@github.com/{repo}.git", "village")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=345)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--no-push", action="store_true")
    ap.add_argument("--limit", type=int)
    args = ap.parse_args()
    if datetime.now(TW) > STOP_AFTER:
        print("已過開票時段，不再抓取。")
        return
    if not args.no_push:
        load_previous()
    end = time.time() + args.minutes * 60
    n = 0
    while True:
        t0 = time.time()
        ok, total = run_pass(args.limit)
        write(build())
        if not args.no_push:
            try:
                push()
            except subprocess.CalledProcessError as e:
                print("推送失敗", (e.stderr or b"").decode()[-200:], file=sys.stderr)
        done = sum(1 for r in state.values() if is_final(r))
        print(f"{datetime.now(TW):%H:%M:%S} 第 {n+1} 輪：抓 {ok}/{total} 頁，已開完 {done}/7781，花 {time.time()-t0:.0f} 秒", flush=True)
        n += 1
        if args.once or total == 0 or time.time() + 60 > end or datetime.now(TW) > STOP_AFTER:
            return
        time.sleep(max(20, 60 - (time.time() - t0)))


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""2026 地方選舉開票資料抓取（GitHub Actions 版）

每分鐘從中選會 (vote.cec.gov.tw) 抓開票資料，寫成 data.json，
推到本儲存庫的 data 分支（每次只保留最新一份）。網頁從那裡讀資料。

用法：python3 scrape.py --minutes 345      # 連續跑 345 分鐘
      python3 scrape.py --once --no-push   # 只抓一次、寫在本機（測試用）
"""
import argparse
import html
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from pathlib import Path

BASE = "https://vote.cec.gov.tw/2026-local/zh-TW"
HERE = Path(__file__).resolve().parent
UA = "Mozilla/5.0 (election dashboard; github actions)"
TW = timezone(timedelta(hours=8))
STOP_AFTER = datetime(2026, 11, 29, 12, 0, tzinfo=TW)   # 過了這個時間就不再抓
WORKERS = 8                                             # 同時最多幾個請求

AREAS = json.loads((HERE / "areas.json").read_text(encoding="utf-8"))
def serial(c, y="00"):
    return f"{c}{y}0000000000"


def fetch(path):
    req = urllib.request.Request(f"{BASE}/{path}?_={int(time.time())}", headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.read().decode("utf-8", errors="replace")


def text(s):
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


def num(s):
    s = s.replace(",", "").strip()
    try:
        return float(s) if "." in s else int(s)
    except ValueError:
        return 0


def parse_header(raw):
    out = {}
    m = re.search(r'vote-table-header-title.*?<b>(.*?)</b>', raw, re.S)
    out["title"] = text(m.group(1)) if m else ""
    m = re.search(r"應選人數[:：]\s*(\d+)", raw)
    out["seats"] = int(m.group(1)) if m else 1
    m = re.search(r"婦女應當選名額[:：]\s*(\d+)", raw)
    out["womenSeats"] = int(m.group(1)) if m else 0
    m = re.search(r"已送投票所數/總投票所數[:：]\s*([\d,]+)\s*/\s*([\d,]+)", raw)
    out["reported"], out["stations"] = (num(m.group(1)), num(m.group(2))) if m else (0, 0)
    m = re.search(r"資料更新時間[:：]?\s*(?:&nbsp;)?\s*([\d/]+\s+[\d:]+)", raw)
    out["updated"] = m.group(1) if m else ""
    return out


def rows(raw):
    body = re.search(r"<tbody>(.*?)</tbody>", raw, re.S)
    if not body:
        return []
    result = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", body.group(1), re.S):
        tds = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)
        # 有些列最後一格少了 </td>，補抓
        tail = re.search(r"</td>\s*<td[^>]*>((?:(?!</td>).)*)$", tr, re.S)
        cells = [text(x) for x in tds]
        if tail and len(cells) < 6:
            cells.append(text(tail.group(1)))
        imgs = " ".join(re.findall(r'alt="([^"]*)"', tr))
        result.append((cells, text(tr) + " " + imgs))
    return result


def parse_candidates(raw):
    out = parse_header(raw)
    cands = []
    for cells, full in rows(raw):
        if len(cells) < 5:
            continue
        cands.append({
            "no": num(cells[0]),
            "name": cells[1],
            "gender": cells[2],
            "votes": num(cells[3]),
            "pct": num(cells[4]),
            "party": cells[5] if len(cells) > 5 else "",
            "elected": ("當選" in full) or ("◎" in full),
        })
    out["candidates"] = cands
    return out


def parse_party(raw):
    out = parse_header(raw)
    parties = []
    for cells, _ in rows(raw):
        if len(cells) >= 4:
            parties.append({"id": num(cells[0]), "party": cells[1], "votes": num(cells[2]), "pct": num(cells[3])})
    out["parties"] = parties
    return out


state = {"mayor": {}, "councilParty": {}, "council": {}, "nationalMayorParty": None,
         "nationalCouncilParty": None, "errors": [], "lastMainRound": None,
         "lastDistrictRound": None, "startedAt": time.time()}


def note_error(where, e):
    state["errors"] = ([{"at": time.time(), "where": where, "msg": str(e)[:200]}] + state["errors"])[:20]
    print(f"  ! {where}: {e}", file=sys.stderr)


def job(kind, key, path, label):
    try:
        raw = fetch(path)
        return kind, key, (parse_party(raw) if kind in ("councilParty", "national") else parse_candidates(raw)), None, label
    except Exception as e:  # noqa: BLE001
        return kind, key, None, e, label


def round_once(with_council):
    jobs = []
    for a in AREAS:
        jobs.append(("mayor", a["c"], f"TC/{serial(a['c'])}.html", f"{a['name']} 縣市長"))
        jobs.append(("councilParty", a["c"], f"PT/{serial(a['c'])}.html", f"{a['name']} 議員政黨票"))
    jobs.append(("national", "nationalMayorParty", f"PC/{serial('00000')}.html", "全國縣市長政黨票"))
    jobs.append(("national", "nationalCouncilParty", f"PT/{serial('00000')}.html", "全國議員政黨票"))
    if with_council:
        for a in AREAS:
            for d in a["districts"]:
                jobs.append(("council", (a["c"], d), f"{d['prefix']}/{serial(a['c'], d['y'])}.html",
                             f"{a['name']} 議員第{int(d['y'])}選區{d['label']}"))
    ok = 0
    with ThreadPoolExecutor(WORKERS) as ex:
        for kind, key, data, err, label in ex.map(lambda j: job(*j), jobs):
            if err:
                note_error(label, err)
                continue
            ok += 1
            if kind == "national":
                state[key] = data
            elif kind == "council":
                c, d = key
                data.update(c=c, y=d["y"], label=d["label"])
                state["council"][f"{c}-{d['y']}"] = data
            else:
                state[kind][key] = data
    state["lastMainRound"] = time.time()
    if with_council:
        state["lastDistrictRound"] = time.time()
    return ok, len(jobs)


def write(path):
    payload = dict(state, areas=AREAS, now=time.time())
    path.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def push(datafile):
    """把 data.json 以單一 commit 強制推到 data 分支（不累積歷史）。"""
    repo, token = os.environ["REPO"], os.environ["GITHUB_TOKEN"]
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "data.json").write_bytes(datafile.read_bytes())
        def git(*args):
            subprocess.run(["git", *args], cwd=tmp, check=True, capture_output=True)
        git("init", "-q", "-b", "data")
        git("config", "user.name", "github-actions[bot]")
        git("config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
        git("add", "data.json")
        git("commit", "-q", "-m", "更新開票資料")
        git("push", "-q", "-f", f"https://x-access-token:{token}@github.com/{repo}.git", "data")


_last_deploy = 0


def trigger_deploy():
    """叫「發布網頁」把最新 data.json 發布到網址上（最多約每 50 秒一次）。"""
    global _last_deploy
    if time.time() - _last_deploy < 50:
        return
    repo, token = os.environ["REPO"], os.environ["GITHUB_TOKEN"]
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/actions/workflows/deploy.yml/dispatches",
        data=b'{"ref":"main"}', method="POST",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                 "Content-Type": "application/json", "User-Agent": UA})
    urllib.request.urlopen(req, timeout=15).read()
    _last_deploy = time.time()


def all_done():
    ms = [state["mayor"].get(a["c"]) for a in AREAS]
    cs = [state["council"].get(f"{a['c']}-{d['y']}") for a in AREAS for d in a["districts"]]
    return all(x and x["stations"] and x["reported"] >= x["stations"] for x in ms + cs)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=345)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--no-push", action="store_true")
    args = ap.parse_args()
    if datetime.now(TW) > STOP_AFTER:
        print("已過開票時段，不再抓取。")
        return
    out = HERE / "data.json"
    end = time.time() + args.minutes * 60
    n, done_since = 0, None
    while True:
        t0 = time.time()
        ok, total = round_once(with_council=(n % 2 == 0))   # 議員選區每 2 分鐘一輪
        write(out)
        if not args.no_push:
            try:
                push(out)
            except subprocess.CalledProcessError as e:
                note_error("推送資料到 GitHub", (e.stderr or b"").decode()[-200:])
            try:
                trigger_deploy()
            except Exception as e:  # noqa: BLE001
                note_error("觸發發布網頁", e)
        print(f"{datetime.now(TW):%H:%M:%S} 第 {n+1} 輪：成功 {ok}/{total}，花 {time.time()-t0:.1f} 秒", flush=True)
        n += 1
        if args.once:
            return
        if all_done():
            done_since = done_since or time.time()
            if time.time() - done_since > 30 * 60:
                print("全部開票完成已超過 30 分鐘，停止。")
                return
        if time.time() + 60 > end or datetime.now(TW) > STOP_AFTER:
            return
        time.sleep(max(5, 60 - (time.time() - t0)))


if __name__ == "__main__":
    main()

"""AR 성장 점검 지표를 한 번에 짧게 모은다(issue #485 — 원본 이벤트를 받아 jq로 여러 번 파던 것을 대신한다).

사용: python3 tools/growth-summary.py <since ISO 시각> [출력 폴더]
- `tf observe --stats --usage`와 `tf observe --type run.`을 출력 폴더(기본 work/growth)에 저장하고,
  판단에 쓸 칸만 3천 자 안팎 JSON으로 찍는다. 더 볼 것이 있으면 저장된 파일을 jq로 한 칸씩 본다.
"""
import json, os, subprocess, sys
from collections import Counter


def tf(args, path):
    out = subprocess.run(["tf", *args], capture_output=True, text=True, timeout=300, check=True).stdout
    with open(path, "w") as f:
        f.write(out)
    return json.loads(out)


def main():
    since = sys.argv[1]
    d = sys.argv[2] if len(sys.argv) > 2 else "work/growth"
    os.makedirs(d, exist_ok=True)
    st = tf(["observe", "--stats", "--usage", "--since", since], f"{d}/stats.json")
    runs = tf(["observe", "--type", "run.", "--since", since, "--limit", "100000"], f"{d}/runs.json")

    groups = []
    for g in st.get("groups", []):
        u = g.get("usage") or {}
        groups.append({"to": g.get("to"), "kind": g.get("kind"), "n": g.get("received"), "open": g.get("open"),
                       "wait_p50": (g.get("wait_min") or {}).get("p50"), "runs": u.get("runs"),
                       "cost": round(u.get("cost_usd") or 0, 2)})
    by_cost = sorted(groups, key=lambda g: -g["cost"])
    cost_by_mod = Counter()
    for g in groups:
        cost_by_mod[g["to"]] += g["cost"]

    fails = Counter()
    for e in runs:
        if e.get("type") == "run.ended" and e.get("exit_code") not in (0, None):
            s = e.get("summary") or {}
            fails[f'{e.get("module")}:{e.get("failure") or s.get("failure") or e.get("exit_code")}'] += 1
    denied = Counter(e.get("module") for e in runs if e.get("type") == "run.permission_denied")

    print(json.dumps({
        "since": st.get("since"), "until": st.get("until"), "total": st.get("total"),
        "cost_by_module": {k: round(v, 2) for k, v in cost_by_mod.most_common()},
        "top_cost": by_cost[:8],
        "waiting": [g for g in groups if (g["wait_p50"] or 0) > 0 or (g["open"] or 0) > 0],
        "busiest": sorted(groups, key=lambda g: -(g["n"] or 0))[:5],
        "failures": dict(fails.most_common()),
        "permission_denied": dict(denied.most_common()),
        "files": [f"{d}/stats.json", f"{d}/runs.json"],
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()

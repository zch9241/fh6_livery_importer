
import os
import json
from pathlib import Path
from urllib.request import Request, urlopen

REPO = os.environ["GITHUB_REPOSITORY"]
TOKEN = os.environ["TRAFFIC_TOKEN"]
OUTPUT = Path("traffic.json")


def fetch(endpoint):
    """调用 GitHub Traffic API。"""
    url = f"https://api.github.com/repos/{REPO}/traffic/{endpoint}?per=day"

    request = Request(url, headers={
        "Authorization": f"Bearer {TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2026-03-10"
    })

    with urlopen(request, timeout=30) as response:
        return json.load(response)[endpoint]


# 读取已有历史数据
if OUTPUT.exists():
    history = json.loads(OUTPUT.read_text(encoding="utf-8"))
else:
    history = {}

# 获取最近 14 天的数据
for metric in ("clones", "views"):
    for item in fetch(metric):
        date = item["timestamp"][:10]

        # 按日期更新，而不是直接追加，避免重复统计
        history.setdefault(date, {})
        history[date][metric] = {
            "count": item["count"],
            "uniques": item["uniques"]
        }

# 按日期排序并保存
OUTPUT.write_text(
    json.dumps(history, indent=2, sort_keys=True) + "\n",
    encoding="utf-8"
)

# 计算累计克隆次数和访问次数
for metric in ("clones", "views"):
    total = sum(
        day.get(metric, {}).get("count", 0)
        for day in history.values()
    )
    print(f"Total {metric}: {total}")

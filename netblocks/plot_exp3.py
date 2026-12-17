"""
exp3（呼び出し回数 3〜9 回）の結果を折れ線グラフにする。

  横軸：呼び出し回数、縦軸：E2E の中央値（ms）。版ごとに1本の線。
  縦の幅は p10〜p90。破線は当てはめた直線で、凡例に傾き（1回あたりの増え方）を書く。

使い方（run_exp.sh で exp3 を each で測った結果のフォルダを渡す）:
  python3 netblocks/plot_exp3.py ../results/2026121204_10000 [日本語フォントのファイル]
  → 同じフォルダに exp3-calls.png と exp3-calls.pdf を書く

ラベルは日本語。フォントは、2つ目の引数で渡したファイルか、入っている日本語フォント
（例: sudo apt install fonts-noto-cjk）を使う。
"""
import csv
import sys

import matplotlib
matplotlib.use("Agg")              # 画面なしで描く
import matplotlib.pyplot as plt
from matplotlib import font_manager
import numpy as np

# 日本語フォント：引数で渡されたファイルを使う。なければ、入っているものから探す
if len(sys.argv) > 2:
    font_manager.fontManager.addfont(sys.argv[2])
    plt.rcParams["font.family"] = font_manager.FontProperties(fname=sys.argv[2]).get_name()
else:
    installed = {f.name for f in font_manager.fontManager.ttflist}
    for name in ("Noto Sans CJK JP", "Noto Sans JP", "IPAexGothic", "IPAGothic", "TakaoPGothic"):
        if name in installed:
            plt.rcParams["font.family"] = name
            break
plt.rcParams["pdf.fonttype"] = 42     # PDF にフォントを埋め込む（論文の投稿で求められることが多い）
plt.rcParams["font.size"] = 8          # 全体の基準の大きさ（pt）
plt.rcParams["axes.labelsize"] = 8     # 軸の名前（「呼び出し回数」など）
plt.rcParams["xtick.labelsize"] = 7    # 目盛りの数字
plt.rcParams["ytick.labelsize"] = 7
plt.rcParams["legend.fontsize"] = 7    # 凡例

# トレース → 呼び出し回数（netblocks/README.md の exp3 の表）
CALLS = {"00004": 3, "00007": 4, "00031": 5, "00008": 6, "00153": 7, "00001": 8, "00289": 9}

# 版の名前・色（dataviz の標準パレットの1〜3番）・印の形
MODES = [("nb", "提案手法", "#FF4B00", "o"),
         ("grpc", "gRPC", "#005AFF", "s"),
         ("rest", "REST", "#03AF7A", "^")]

folder = sys.argv[1]
fig, ax = plt.subplots(figsize=(5.5, 3.6))

for mode, label, color, marker in MODES:
    xs, p50, p10, p90 = [], [], [], []
    for trace, calls in sorted(CALLS.items(), key=lambda kv: kv[1]):
        with open(f"{folder}/exp3-{mode}-trace{trace}.csv") as f:
            ms = np.array([float(row["ms"]) for row in csv.DictReader(f)])
        xs.append(calls)
        p10.append(np.percentile(ms, 10))
        p50.append(np.percentile(ms, 50))
        p90.append(np.percentile(ms, 90))
    xs, p50 = np.array(xs), np.array(p50)

    slope, intercept = np.polyfit(xs, p50, 1)          # 直線を当てはめる（傾き = 1回あたりの増え方）
    ax.errorbar(xs, p50, yerr=[p50 - np.array(p10), np.array(p90) - p50],
                color=color, marker=marker, markersize=4, linewidth=2, capsize=3,
                label=f"{label}（{slope:.2f} ms/回）")
    ax.plot(xs, slope * xs + intercept, color=color, linewidth=1, linestyle="--")

ax.set_xlabel("1リクエストあたりのサービス間呼び出し回数")
ax.set_ylabel("エンドツーエンド遅延の中央値（ms）")
ax.set_xticks(list(CALLS.values()))
ax.set_ylim(bottom=0)
ax.grid(axis="y", color="#e0e0e0", linewidth=0.8)    # 目盛りの線は薄く
ax.set_axisbelow(True)
for side in ("top", "right"):
    ax.spines[side].set_visible(False)
ax.legend(frameon=False, loc="upper left")
fig.tight_layout()

for ext in ("png", "pdf"):
    fig.savefig(f"{folder}/exp3-calls.{ext}", dpi=200)
print(f"wrote {folder}/exp3-calls.png and .pdf")
